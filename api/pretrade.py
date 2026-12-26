"""Pre-trade read for the Ticker page (Northstar §9): seven rows, risk flags, cross-reads.

Built last, over the blocks the page already carries, so a number here never differs from
the panel below it. Sentences are templates filled in Python; no model writes them. There
is no verdict, no score and no "good" state.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from typing import Any

from analytics.cross_reads import CrossInputs, CrossReads
from analytics.phrasing import bp, ordinal, pct, signed_pct, times, usd
from analytics.relations import (
    BetaSplit,
    CapitalReturn,
    DebtRoom,
    PriceAttribution,
    Statement,
    bounded,
    change,
    one_month_move,
    percentile_in,
    ratio,
)
from analytics.risk_flags import FlagInputs, RiskFlags
from analytics.scores import TTM_STALE_DAYS
from analytics.session import sessions_between
from api.ideas import RULES as DATA_RULES
from api.peers import PeerInput
from api.schemas import (
    SummaryCrossRead,
    SummaryFlag,
    SummaryMetric,
    SummaryRow,
    TickerResponse,
    TickerSummary,
)
from api.ticker import (
    BENCHMARK,
    STALE_AFTER_DAYS,
    Benchmarks,
    NameInputs,
    aligned_returns,
    split_basis_shares,
    year_ago,
)
from store.catalog import RiskFlagsFile, load_risk_flags, load_universes
from store.repos import macro_observations, score_exclusion_map

TREASURY = "DGS10"
# Above this, "EBITDA can fall 95% before..." says nothing.
ROOM_WORTH_SAYING = 0.8
MAX_GROWTH = 3.0  # 1y change past +300% is a base effect, as in the Ideas data rules
MAX_DROP_THROUGH = 2.0  # EBITDA per new $1 of revenue; past it, a one-off drives it
MAX_CAPEX_SHARE = 20.0  # capex / CFO; past it, CFO is near zero
MAX_YIELD = 0.5  # FCF above half the market cap points at a share count or a one-off
SOURCE = {"sec": "SEC TTM", "yahoo": "Yahoo TTM (vendor)"}


@dataclass(frozen=True)
class Context:
    """What the read needs beyond the page: the 10-year yield and the data-rule exclusions."""

    today: date
    rules: RiskFlagsFile
    treasury: float | None = None  # fraction
    treasury_as_of: date | None = None
    exclusions: tuple[str, ...] = field(default=())


def is_company(instrument: Any) -> bool:
    """Funds and indices get no company read. The catalog wins over the stored class: a fund
    added through the Watchlist can be stored as equity."""
    funds = {i.ticker for i in load_universes().tape.instruments if i.asset_class != "equity"}
    return instrument.asset_class == "equity" and instrument.ticker not in funds


def load_context(db: Any, item: NameInputs, *, today: date) -> Context:
    points = macro_observations(db, TREASURY, start=today - timedelta(days=45))
    row = score_exclusion_map(db).get(item.instrument.id)
    names = {rule.rule: rule.label for rule in DATA_RULES}
    return Context(
        today=today,
        rules=load_risk_flags(),
        treasury=float(points[-1][1]) / 100 if points else None,
        treasury_as_of=points[-1][0] if points else None,
        exclusions=tuple(names.get(r["rule"], r["rule"]) for r in row.reasons) if row else (),
    )


class PreTradeRead:
    def __init__(
        self,
        item: NameInputs,
        page: TickerResponse,
        *,
        sector: Sequence[PeerInput],
        context: Context,
        bench: Benchmarks,
    ) -> None:
        self.item = item
        self.page = page
        self.ctx = context
        self.bench = bench
        self.bank = item.bank
        self.statements = self._statements()
        self.now = self.statements[-1] if self.statements else None
        prior = year_ago(item.ttm)
        self.then = next((s for s in self.statements if prior and s.as_of == prior.as_of), None)
        self.medians = page.peers.medians if page.peers else None
        self.source = SOURCE.get(str(getattr(item.ttm[-1], "source", "sec"))) if item.ttm else None
        # The stored multiple can predate the newest quarter; growth is read from the quarters.
        self.growth = change(
            self.now.ebitda if self.now else None, self.then.ebitda if self.then else None
        )
        if self.growth is None and page.desk:
            self.growth = page.desk.ebitda_growth_1y
        self._place_in_sector(sector)

    def response(self) -> TickerSummary:
        flags = RiskFlags(
            self.ctx.rules.flags, ttm_stale_days=TTM_STALE_DAYS, price_stale_days=STALE_AFTER_DAYS
        ).evaluate(self._flag_inputs())
        reads = CrossReads(self.ctx.rules.cross_reads).evaluate(self._cross_inputs())
        return TickerSummary(
            rows=[
                self._bank_valuation() if self.bank else self._valuation(),
                self._bank_cash() if self.bank else self._cash(),
                self._bank_balance() if self.bank else self._balance(),
                self._trend(),
                self._expectations(),
                self._positioning(),
                self._event(),
            ],
            flags=[SummaryFlag(**asdict(flag)) for flag in flags],
            cross_reads=[SummaryCrossRead(**asdict(read)) for read in reads],
        )

    # Inputs -----------------------------------------------------------------

    def _statements(self) -> list[Statement]:
        shares = split_basis_shares(self.item)
        return [
            Statement(
                as_of=row.as_of,
                revenue=row.revenue,
                ebitda=row.ebitda,
                ebit=row.ebit,
                cfo=row.cfo,
                capex=row.capex,
                fcf=row.fcf,
                net_debt=row.net_debt,
                interest=row.interest_expense,
                net_income=row.net_income,
                equity=row.equity,
                shares=shares.get(row.as_of),
            )
            for row in self.page.ttm
        ]

    def _place_in_sector(self, sector: Sequence[PeerInput]) -> None:
        """This name's percentile among same-sector valuation members (itself included once)."""
        desk, ticker = self.page.desk, self.page.identity.ticker
        others = [item for item in sector if item.ticker != ticker]
        margin = ratio(self.now.ebitda, self.now.revenue) if self.now else None
        multiple = desk.ev_ebitda if desk else None
        growth = self.growth
        self.sector_multiple = percentile_in(
            [*(p.ev_ebitda for p in others if p.ev_ebitda and p.ev_ebitda > 0), multiple], multiple
        )
        self.sector_growth = percentile_in([*(p.ebitda_growth_1y for p in others), growth], growth)
        self.sector_margin = percentile_in([*(p.ebitda_margin for p in others), margin], margin)

    def _next_earnings(self) -> tuple[date | None, str | None, dict[str, Any]]:
        for row in self.item.events:
            if row.kind == "earnings" and row.date >= self.ctx.today:
                return row.date, "Finnhub", getattr(row, "extra", None) or {}
        options = self.page.options
        if options and options.earnings_date and options.earnings_date >= self.ctx.today:
            label = "Yahoo, estimated" if options.earnings_estimate else "Yahoo"
            return options.earnings_date, label, {}
        return None, None, {}

    def _flag_inputs(self) -> FlagInputs:
        desk, credit, street = self.page.desk, self.page.credit, self.page.street
        fiscal = self.page.fy[-1] if self.page.fy else None
        short = street.short if street else None
        day, _source, _extra = self._next_earnings()
        price = self.page.price
        shares = [s.shares if s else None for s in (self.now, self.then)]
        return FlagInputs(
            statement=self.now,
            interest_cover=desk.interest_coverage if desk else None,
            share_change=desk.share_change_1y if desk else change(*shares),
            financing_gap=desk.financing_gap if desk else None,
            last_leverage=self._last_leverage(),
            ttm_cfo=self.now.cfo if self.now else None,
            ttm_income=self.now.net_income if self.now else None,
            fiscal_cfo=fiscal.cfo if fiscal else None,
            fiscal_income=fiscal.net_income if fiscal else None,
            fiscal_as_of=fiscal.as_of if fiscal else None,
            implied_bucket=credit.bucket if credit else None,
            implied_as_of=credit.as_of if credit else None,
            implied_missing=credit.unavailable if credit else None,
            short_share=short.share_of_outstanding if short else None,
            short_as_of=short.settlement_date if short else None,
            earnings=day,
            earnings_sessions=sessions_between(self.ctx.today, day) if day else None,
            price_as_of=price.as_of if price else None,
            today=self.ctx.today,
            member="valuation" in self.item.universes,
            exclusions=self.ctx.exclusions,
            bank=self.bank,
        )

    def _cross_inputs(self) -> CrossInputs:
        desk, credit = self.page.desk, self.page.credit
        tech, revision = self.page.technicals, self._revision("+1y")
        agency = credit.agency if credit else None
        # A multiple from an older quarter must not be read against this quarter's growth.
        old = self._old_multiple() is not None
        return CrossInputs(
            # A bank's cash flow and net debt are its deposits and loans, not its operations.
            now=None if self.bank else self.now,
            then=None if self.bank else self.then,
            ebitda_growth=self.growth,
            own_pctile=desk.pctile_5y if desk and not old else None,
            ev_ebitda=desk.ev_ebitda if desk else None,
            sector_multiple_pctile=None if old else self.sector_multiple,
            sector_growth_pctile=self.sector_growth,
            ret_3m=tech.ret_3m if tech else None,
            eps_change_90d=revision.change_90d if revision else None,
            share_change=desk.share_change_1y if desk else None,
            implied_bucket=credit.bucket if credit else None,
            implied_position=credit.position if credit else None,
            agency_bucket=agency.bucket if agency else None,
            agency_rating=f"{agency.agency} {agency.rating}" if agency else None,
            agency_as_of=agency.as_of if agency else None,
        )

    def _last_leverage(self) -> tuple[float, date] | None:
        for row in reversed(self.statements[:-1]):
            value = ratio(row.net_debt, row.ebitda)
            if value is not None:
                return value, row.as_of
        return None

    def _revision(self, period: str) -> Any | None:
        street = self.page.street
        return next((r for r in street.revisions if r.period == period), None) if street else None

    # Rows -------------------------------------------------------------------

    def _valuation(self) -> SummaryRow:
        desk, price = self.page.desk, self.page.price
        row = _Row("valuation", "Valuation", price.as_of if price else None, None)
        med = self.medians
        row.source = f"close + {self.source}" if self.source else "stored close"
        row.metric(
            "EV/EBITDA",
            desk.ev_ebitda if desk else None,
            times,
            sector=med.ev_ebitda if med else None,
            note=f"at {desk.valuation_as_of}" if desk and desk.valuation_as_of else None,
            why=self._no_multiple(),
        )
        row.metric(
            "Own 5y percentile",
            desk.pctile_5y if desk else None,
            ordinal,
            note="0 = cheapest",
            why="own 5y percentile (needs ~3y in the valuation universe)",
        )
        self._pe_metrics(row)
        row.metric(
            "FCF / EV",
            desk.fcf_yield if desk else None,
            pct,
            sector=med.fcf_yield if med else None,
            why="FCF yield (FCF or EV missing)",
        )
        row.say(self._old_multiple())
        attribution = self._attribution()
        row.say(attribution)
        if attribution is None:
            row.unavailable.append(
                "1y price attribution (needs a year of closes, EBITDA above zero and net debt at"
                " both ends, and no base effect)"
            )
        row.say(self._sector_place())
        row.say(self._yield_gap())
        return row.done()

    def _old_multiple(self) -> str | None:
        """The stored multiple rests on an older quarter than the page shows: say which and why.

        `compute_valuation` needs EBITDA above zero, net debt and shares, and silently falls
        back to the last quarter that has all three.
        """
        desk, value, now, price = self.page.desk, self.item.valuation, self.now, self.page.price
        if desk is None or desk.ev_basis != "valuation_daily" or now is None or price is None:
            return None
        used = float(value.ebitda)
        if now.ebitda is not None and abs(now.ebitda - used) <= 0.005 * abs(used):
            return None
        source = next(
            (s for s in reversed(self.statements) if s.ebitda and abs(s.ebitda - used) < 1), None
        )
        gaps = [
            name
            for name, gone in (
                ("no EBITDA", now.ebitda is None),
                ("EBITDA at or below zero", now.ebitda is not None and now.ebitda <= 0),
                ("no net debt", now.net_debt is None),
                ("no share count", now.shares is None),
            )
            if gone
        ]
        quarter = f"the {source.as_of} quarter" if source else "an older quarter"
        text = f"EV/EBITDA, its percentile and FCF / EV rest on {quarter} (EBITDA {usd(used)})"
        if gaps:
            return f"{text}: the {now.as_of} quarter has {' and '.join(gaps)}."
        text += f", computed before the {now.as_of} quarter was stored"
        if desk.market_cap is not None and now.net_debt is not None and now.ebitda:
            fresh = (desk.market_cap + now.net_debt) / now.ebitda
            text += f"; with it the multiple is {times(fresh)}"
        return text + "."

    def _no_multiple(self) -> str:
        if self.now is None:
            return "EV/EBITDA (no TTM stored)"
        if self.now.net_debt is None:
            return "EV/EBITDA (net debt not stored for the latest quarter)"
        if self.now.ebitda is not None and self.now.ebitda <= 0:
            return "EV/EBITDA (EBITDA at or below zero)"
        return "EV/EBITDA (an input is missing)"

    def _pe_metrics(self, row: _Row) -> None:
        for item in self.page.pe:
            if item.period == "0y":
                continue  # the panel shows both fiscal years; the read keeps the next one
            label = "P/E TTM, GAAP" if item.basis == "ttm_gaap" else "P/E next FY, consensus"
            if item.status == "loss":
                row.metrics.append(SummaryMetric(label=label, value="n/m", compare="loss"))
                continue
            sector = self.medians.pe if self.medians and item.basis == "ttm_gaap" else None
            row.metric(label, item.value, times, sector=sector, why=f"{label} (earnings missing)")

    def _attribution(self) -> str | None:
        read = PriceAttribution.one_year(self.item.closes, self.statements)
        if read is None:
            return None
        return (
            f"Price {signed_pct(read.price)} since {read.start} = EBITDA {signed_pct(read.ebitda)}"
            f" x multiple {signed_pct(read.multiple)}"
            f" x equity share of EV {signed_pct(read.equity_share)}"
            f" x buyback or dilution effect {signed_pct(read.per_share)}. Dividends excluded."
        )

    def _sector_place(self) -> str | None:
        parts = [
            f"{name} {ordinal(value)}"
            for name, value in (
                ("multiple", self.sector_multiple),
                ("EBITDA growth", self.sector_growth),
                ("EBITDA margin", self.sector_margin),
            )
            if value is not None
        ]
        if len(parts) < 2:
            return None
        lead = "Sector percentiles"
        if self.sector_multiple is not None:
            lead += ", what you pay vs what you get"
        return f"{lead}: {', '.join(parts)}."

    def _yield_gap(self) -> str | None:
        desk, base = self.page.desk, self.ctx.treasury
        if desk is None or self.now is None or base is None:
            return None
        cash = ratio(self.now.fcf, desk.market_cap)
        if cash is None:
            return None
        if cash > MAX_YIELD:
            return f"FCF is {pct(cash, 0)} of market cap: check the share count and one-off cash."
        if cash < 0:
            return f"Free cash flow consumed {pct(-cash)} of market cap over the last year."
        text = (
            f"FCF / market cap {pct(cash)} vs 10y Treasury {pct(base)}"
            f" ({self.ctx.treasury_as_of}): {bp(cash - base)}."
        )
        if cash < base:
            text += " Growth has to cover the gap."
        return text

    def _bank_valuation(self) -> SummaryRow:
        bank, price = self.page.bank, self.page.price
        row = _Row("valuation", "Valuation", price.as_of if price else None, None)
        row.source = f"close + {self.source}" if self.source else "stored close"
        self._pe_metrics(row)
        row.metric("P/B", bank.pb if bank else None, times, why="P/B (equity missing)")
        row.metric(
            "ROE",
            bank.roe if bank else None,
            pct,
            note=f"on {bank.roe_basis} equity" if bank and bank.roe_basis else None,
            why="ROE (net income or equity missing)",
        )
        if bank and bank.pe and self.ctx.treasury is not None:
            row.say(
                f"Earnings yield {pct(1 / bank.pe)} vs 10y Treasury {pct(self.ctx.treasury)}"
                f" ({self.ctx.treasury_as_of}): {bp(1 / bank.pe - self.ctx.treasury)}."
            )
        if bank and bank.pb and bank.roe:
            row.say(
                f"The price pays {times(bank.pb)} book for a {pct(bank.roe)} ROE; at book value"
                f" the same profit would yield {pct(bank.roe)}, at this price"
                f" {pct(bank.roe / bank.pb)}."
            )
        return row.done()

    def _cash(self) -> SummaryRow:
        now, then = self.now, self.then
        row = _Row("cash", "Cash generation", now.as_of if now else None, self.source)
        if now is None:
            row.unavailable.append("no TTM stored")
            return row.done()
        for label, pick in (
            ("EBITDA margin", lambda s: ratio(s.ebitda, s.revenue)),
            ("FCF margin", lambda s: ratio(s.fcf, s.revenue)),
            ("Capex / CFO", lambda s: bounded(ratio(s.capex, s.cfo), MAX_CAPEX_SHARE)),
            ("FCF / net income", lambda s: bounded(ratio(s.fcf, s.net_income), MAX_GROWTH)),
        ):
            row.metric(label, pick(now), pct, was=pick(then) if then else None, why=label)
        capital = CapitalReturn.of(now, then)
        row.metric(
            "ROIC, after tax",
            capital.roic if capital else None,
            pct,
            was=capital.roic_prior if capital else None,
            why="ROIC (EBIT, equity or net debt missing, or capital at or below zero)",
        )
        row.say(self._cash_bridge())
        row.say(self._incremental(capital))
        row.say(self._fiscal_path())
        return row.done()

    def _cash_bridge(self) -> str | None:
        now, then = self.now, self.then
        if now is None or then is None:
            return None
        parts = [
            f"{name} {usd(b)} to {usd(a)}"
            for name, a, b in (
                ("CFO", now.cfo, then.cfo),
                ("capex", now.capex, then.capex),
                ("FCF", now.fcf, then.fcf),
            )
            if a is not None and b is not None
        ]
        return f"Over 1y: {', '.join(parts)}." if len(parts) == 3 else None

    def _incremental(self, capital: CapitalReturn | None) -> str | None:
        now, then = self.now, self.then
        parts = []
        if now and then and None not in (now.revenue, then.revenue, now.ebitda, then.ebitda):
            added = now.revenue - then.revenue
            share = (now.ebitda - then.ebitda) / added if added else 0.0
            if added >= 0.02 * then.revenue and abs(share) <= MAX_DROP_THROUGH:
                parts.append(
                    f"Each new $1 of revenue brought {share:.2f} of"
                    f" EBITDA, against {then.ebitda / then.revenue:.2f} on the base"
                )
        if capital and capital.incremental is not None and capital.roic_prior is not None:
            parts.append(
                f"{usd(capital.added_capital)} of added capital earned"
                f" {pct(capital.incremental)} after tax, against {pct(capital.roic_prior)} before"
            )
        return "; ".join(parts) + "." if parts else None

    def _fiscal_path(self) -> str | None:
        rows = [row for row in self.page.fy if row.revenue and row.revenue > 0]
        if len(rows) < 4:
            return None
        first, last = rows[0], rows[-1]
        years = last.fiscal_year - first.fiscal_year
        if years < 3:
            return None
        growth = (last.revenue / first.revenue) ** (1 / years) - 1
        if growth > MAX_GROWTH:
            return None
        text = f"FY{first.fiscal_year} to FY{last.fiscal_year}: revenue {signed_pct(growth)} a year"
        margins = ratio(first.ebit, first.revenue), ratio(last.ebit, last.revenue)
        if all(value is not None and abs(value) <= 1 for value in margins):
            text += f", EBIT margin {pct(margins[0])} to {pct(margins[1])}"
        return text + "."

    def _bank_cash(self) -> SummaryRow:
        now, then = self.now, self.then
        row = _Row("cash", "Earnings power", now.as_of if now else None, self.source)
        if now is not None:
            row.metric("Net income TTM", now.net_income, usd, why="net income")
            row.metric("Net margin", ratio(now.net_income, now.revenue), pct, why="net margin")
            if then is not None:
                row.metric(
                    "Net income 1y", change(now.net_income, then.net_income), signed_pct, why=None
                )
        row.unavailable.append("EBITDA, FCF and ROIC do not apply to a bank")
        row.unavailable.append("credit losses, net interest margin and capital ratios not stored")
        return row.done()

    def _balance(self) -> SummaryRow:
        now, then, desk, credit = self.now, self.then, self.page.desk, self.page.credit
        row = _Row("balance", "Balance sheet and credit", now.as_of if now else None, self.source)
        row.metric(
            "Net debt / EBITDA",
            desk.nd_ebitda if desk else None,
            times,
            sector=self.medians.nd_ebitda if self.medians else None,
            was=ratio(then.net_debt, then.ebitda) if then else None,
            why="net debt / EBITDA (net debt missing or EBITDA at or below zero)",
        )
        row.metric(
            "Interest cover",
            desk.interest_coverage if desk else None,
            times,
            was=ratio(then.ebit, then.interest) if then else None,
            why="interest cover (EBIT or interest expense missing)",
        )
        row.metric(
            "Shares 1y", desk.share_change_1y if desk else None, signed_pct, why="share change 1y"
        )
        if credit and credit.bucket:
            agency = credit.agency
            row.metrics.append(
                SummaryMetric(
                    label="Equity-implied rating",
                    value=credit.bucket,
                    compare=f"{agency.agency} {agency.rating}" if agency else "no agency on file",
                )
            )
        else:
            row.unavailable.append("equity-implied rating")
        row.say(self._debt_room())
        row.say(self._where_cash_went())
        return row.done()

    def _debt_room(self) -> str | None:
        if self.now is None:
            return None
        flags = self.ctx.rules.flags
        room = DebtRoom.of(
            self.now, max_leverage=flags.leverage.red, min_cover=flags.interest_cover.red
        )
        parts = []
        for fall, name, limit in (
            (room.ebitda_fall, "EBITDA", f"net debt reaches {times(flags.leverage.red)}"),
            (room.ebit_fall, "EBIT", f"cover drops to {times(flags.interest_cover.red)}"),
        ):
            if fall is None or fall > ROOM_WORTH_SAYING:
                continue
            if fall > 0:
                parts.append(f"{name} can fall {pct(fall, 0)} before {limit}")
            else:
                parts.append(f"{name} is already past the point where {limit}")
        return "; ".join(parts) + "." if parts else None

    def _where_cash_went(self) -> str | None:
        now, then = self.now, self.then
        if now is None or then is None or None in (now.fcf, now.net_debt, then.net_debt):
            return None
        moved = now.net_debt - then.net_debt
        out = now.fcf + moved
        side = "rose" if moved > 0 else "fell"
        text = f"FCF {usd(now.fcf)} and net debt {side} {usd(abs(moved))} over 1y"
        if out > 0:
            return (
                f"{text}: {usd(out)} went to buybacks, dividends, deals, securities purchases,"
                " leases and other uses."
            )
        return f"{text}: {usd(-out)} came from equity, disposals and other sources."

    def _bank_balance(self) -> SummaryRow:
        now = self.now
        row = _Row("balance", "Balance sheet and credit", now.as_of if now else None, self.source)
        if now is not None:
            row.metric("Equity", now.equity, usd, why="equity")
        row.unavailable.append("net debt, cover and implied rating do not apply to a bank")
        return row.done()

    def _trend(self) -> SummaryRow:
        tech, risk = self.page.technicals, self.page.risk
        etf = self.page.identity.sector_etf or "sector"
        row = _Row("trend", "Trend and risk", tech.as_of if tech else None, "stored closes")
        if tech is None:
            row.unavailable.append("no stored bars")
            return row.done()
        row.metric("vs 200d average", tech.vs_sma_200, signed_pct, why="200d average")
        row.metric("From 52w high", tech.vs_high_52w, signed_pct, why="52w high")
        for label, total, spy, sector in (
            ("3m", tech.ret_3m, tech.rel_spy_3m, tech.rel_sector_3m),
            ("1y", tech.ret_1y, tech.rel_spy_1y, tech.rel_sector_1y),
        ):
            against = [
                f"{signed_pct(value)} vs {name}"
                for value, name in ((spy, "SPY"), (sector, etf))
                if value is not None
            ]
            row.metric(
                f"Return {label}",
                total,
                signed_pct,
                note=", ".join(against) or None,
                why=f"{label} return",
            )
        row.metric(
            "Volatility 3m",
            risk.vol_3m if risk else None,
            lambda v: pct(v, 0),
            note=f"1y {pct(risk.vol_1y, 0)}" if risk and risk.vol_1y is not None else None,
            why="volatility",
        )
        beta = risk.beta_spy if risk else None
        bench_rows = self.bench.adj.get(BENCHMARK, [])
        own, spy = aligned_returns(self.item.adj_closes, bench_rows)
        split = BetaSplit.of(own.get("3m"), spy.get("3m"), beta)
        if split is not None:
            text = (
                f"3m: SPY {signed_pct(split.market)} x beta {beta:.2f} explains"
                f" {signed_pct(split.explained)} of {signed_pct(split.total)};"
                f" {signed_pct(split.residual)} is the name itself."
            )
            last = bench_rows[-1][0]
            if last < tech.as_of:
                text += f" Measured to {last}, the last stored SPY close."
            if risk.corr_spy is not None:
                text += f" The market explains {pct(risk.corr_spy**2, 0)} of its daily variance."
            row.say(text)
        if risk and risk.max_drawdown_1y is not None:
            text = f"Worst fall in the last year {pct(risk.max_drawdown_1y, 0)}"
            move = one_month_move(risk.vol_3m)
            if move is not None:
                text += f"; one standard deviation over a month at 3m volatility is {pct(move, 0)}"
            row.say(text + ".")
        return row.done()

    def _expectations(self) -> SummaryRow:
        street, tech = self.page.street, self.page.technicals
        row = _Row(
            "expectations",
            "Expectations",
            street.revisions_as_of if street else None,
            "Yahoo consensus (vendor)",
        )
        this, following = self._revision("0y"), self._revision("+1y")
        if this is None and following is None:
            row.source = None
            row.unavailable.append(
                (street.revisions_unavailable if street else None) or "no consensus stored"
            )
            return row.done()
        for label, read in (("EPS this FY", this), ("EPS next FY", following)):
            if read is None:
                continue
            note = f"90d {signed_pct(read.change_90d)}" if read.change_90d is not None else None
            row.metric(label, read.eps, lambda v: f"{v:.2f}", note=note, why=label)
        if following is not None and None not in (following.up_30d, following.down_30d):
            row.metrics.append(
                SummaryMetric(
                    label="Next FY revisions 30d",
                    value=f"{following.up_30d} up / {following.down_30d} down",
                )
            )
        growth = change(following.eps, this.eps) if this and following else None
        if growth is not None:
            text = f"Consensus has EPS {signed_pct(growth)} next fiscal year"
            earned = self._income_growth()
            if earned is not None:
                text += f"; TTM net income grew {signed_pct(earned)} over the last year"
            row.say(text + ".")
        if tech and tech.ret_3m is not None and following and following.change_90d is not None:
            # Price up faster than EPS = the forward multiple expanded by the difference.
            if following.change_90d > -1 and following.eps and following.eps > 0:
                rerate = (1 + tech.ret_3m) / (1 + following.change_90d) - 1
                row.say(
                    f"3m price {signed_pct(tech.ret_3m)} against next-year EPS"
                    f" {signed_pct(following.change_90d)}: the multiple on next-year EPS moved"
                    f" about {signed_pct(rerate)}."
                )
        return row.done()

    def _income_growth(self) -> float | None:
        if self.now is None or self.then is None:
            return None
        return bounded(change(self.now.net_income, self.then.net_income), MAX_GROWTH)

    def _positioning(self) -> SummaryRow:
        street, options = self.page.street, self.page.options
        short = street.short if street else None
        row = _Row("positioning", "Positioning", short.settlement_date if short else None, "FINRA")
        if short is None:
            row.source = None
            row.unavailable.append("short interest")
        else:
            row.metric(
                "Short interest",
                short.share_of_outstanding,
                pct,
                note=f"{signed_pct(short.change)} vs prior report"
                if short.change is not None
                else None,
                why="short interest share",
            )
            row.metric("Days to cover", short.days_to_cover, lambda v: f"{v:.1f}", why=None)
        if options is None or options.unavailable or options.as_of is None:
            row.unavailable.append(
                "options (outside the options scope: watchlist, Ideas top 25, index ETFs)"
            )
            return row.done()
        day = f"options {options.as_of}"
        row.metric(
            "Implied vol 30d",
            options.atm_iv_30d,
            lambda v: pct(v, 0),
            note=f"{times(options.iv_rv, 2)} of 1y realized, {day}"
            if options.iv_rv is not None
            else day,
            why="implied volatility",
        )
        row.metric(
            "Put / call, open interest", options.pc_oi, lambda v: f"{v:.2f}", note=day, why=None
        )
        move, realized = one_month_move(options.atm_iv_30d), self._vol_3m()
        if move is not None:
            text = f"Options priced a one-month move of ±{pct(move, 0)} on {options.as_of}"
            if realized is not None and options.atm_iv_30d:
                text += (
                    f"; 3m realized volatility is {times(realized / options.atm_iv_30d, 2)} that"
                )
            row.say(text + ".")
        row.say(self._spot_moved())
        return row.done()

    def _vol_3m(self) -> float | None:
        return self.page.risk.vol_3m if self.page.risk else None

    def _spot_moved(self) -> str | None:
        options, price = self.page.options, self.page.price
        if options is None or not options.spot or price is None or options.as_of is None:
            return None
        gap = (price.as_of - options.as_of).days
        moved = price.close / options.spot - 1
        if gap <= STALE_AFTER_DAYS:
            return None
        return (
            f"The option numbers are {gap} days older than the close and the price has moved"
            f" {signed_pct(moved)} since."
        )

    def _event(self) -> SummaryRow:
        day, source, extra = self._next_earnings()
        options = self.page.options
        dated = options.as_of if options and source and source.startswith("Yahoo") else None
        row = _Row("event", "Next event", dated, source)
        if day is None:
            row.unavailable.append(
                "no upcoming earnings date stored (dates cover the watchlist and options scope)"
            )
            return row.done()
        away = sessions_between(self.ctx.today, day)
        row.metrics.append(
            SummaryMetric(label="Earnings", value=day.isoformat(), compare=f"{away} sessions away")
        )
        move = options.expected_move if options else None
        if move is not None:
            row.metric(
                "Options move",
                move,
                lambda v: f"±{pct(v)}",
                note=f"whole span to {options.move_expiry}, priced {options.as_of}",
                why=None,
            )
        if away <= self.ctx.rules.flags.earnings_near.sessions:
            self._watch_list(row, extra)
        return row.done()

    def _watch_list(self, row: _Row, extra: dict[str, Any]) -> None:
        eps, revenue = extra.get("eps_estimate"), extra.get("revenue_estimate")
        row.metric(
            "Consensus EPS", eps, lambda v: f"{float(v):.2f}", note="Finnhub", why="consensus EPS"
        )
        row.metric(
            "Consensus revenue",
            revenue,
            lambda v: usd(float(v)),
            note="Finnhub",
            why="consensus revenue",
        )
        read = self._revision("0y")
        if read is not None and read.change_30d is not None:
            row.say(f"This-year consensus EPS moved {signed_pct(read.change_30d)} in 30d.")
        path = self.statements[-5:]
        sales = [change(b.revenue, a.revenue) for a, b in zip(path, path[1:], strict=False)]
        if len(path) == 5 and None not in sales:
            row.say(
                "TTM revenue change at each of the last four prints: "
                + ", ".join(signed_pct(value) for value in sales)
                + "."
            )
        margins = [ratio(s.ebitda, s.revenue) for s in path]
        if len(path) == 5 and None not in margins and not self.bank:
            row.say(
                "EBITDA margin over the last five TTM prints: "
                + ", ".join(pct(value) for value in margins)
                + "."
            )


class _Row:
    """Collects one row; a missing number lands in `unavailable` instead of vanishing."""

    def __init__(self, key: str, title: str, as_of: date | None, source: str | None) -> None:
        self.key, self.title, self.as_of, self.source = key, title, as_of, source
        self.metrics: list[SummaryMetric] = []
        self.relations: list[str] = []
        self.unavailable: list[str] = []

    def metric(
        self,
        label: str,
        value: Any,
        fmt: Any,
        *,
        why: str | None,
        sector: float | None = None,
        was: float | None = None,
        note: str | None = None,
    ) -> None:
        if value is None:
            if why:
                self.unavailable.append(why)
            return
        compare = [
            text
            for text in (
                f"sector {fmt(sector)}" if sector is not None else None,
                f"1y ago {fmt(was)}" if was is not None else None,
                note,
            )
            if text
        ]
        self.metrics.append(
            SummaryMetric(label=label, value=fmt(value), compare=", ".join(compare) or None)
        )

    def say(self, text: str | None) -> None:
        if text:
            self.relations.append(text)

    def done(self) -> SummaryRow:
        return SummaryRow(
            key=self.key,
            title=self.title,
            as_of=self.as_of,
            source=self.source,
            metrics=self.metrics,
            relations=self.relations,
            unavailable=self.unavailable,
        )
