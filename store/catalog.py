import re
from datetime import date
from decimal import Decimal
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator
from yaml import safe_load

from store.settings import CONFIG_DIR


class CatalogInstrument(BaseModel):
    ticker: str
    yahoo: str
    name: str
    asset_class: str = "equity"
    role: str | None = None
    sector: str | None = None
    industry: str | None = None
    exchange: str | None = None
    cik: str | None = None
    # Only for curated foreign listings; None = US listing in dollars.
    currency: str | None = None


class UniverseCatalog(BaseModel):
    description: str | None = None
    instruments: list[CatalogInstrument] = Field(default_factory=list)


class LiveHeaderItem(BaseModel):
    ticker: str
    label: str | None = None


class LiveTapeConfig(BaseModel):
    header: list[LiveHeaderItem] = Field(default_factory=list)
    mover_roles: list[str] = Field(default_factory=lambda: ["sector", "group"])
    intl_section: list[LiveHeaderItem] = Field(default_factory=list)
    yields_section: list[LiveHeaderItem] = Field(default_factory=list)


class ForeignFiler(BaseModel):
    """A curated US-listed ADR of a 20-F / 6-K filer (Phase 1.15). Never auto-detected."""

    model_config = ConfigDict(frozen=True)

    ticker: str
    name: str
    yahoo: str | None = None
    # Ordinary shares per ADR. Yahoo statements count ordinary shares; market cap uses ADRs.
    adr_ratio: Decimal = Field(default=Decimal(1), gt=0)
    # Banks get P/E, P/B, ROE; no EV/EBITDA, rank or Merton bucket.
    bank: bool = False

    @property
    def yahoo_symbol(self) -> str:
        return self.yahoo or self.ticker


class ValuationConfig(BaseModel):
    description: str | None = None
    min_revenue_usd: int = 1_000_000_000
    exchanges: list[str] = Field(default_factory=lambda: ["NYSE", "Nasdaq", "NYSE American"])
    rebuild: str = "monthly"
    foreign_filers: list[ForeignFiler] = Field(default_factory=list)

    def foreign_filer(self, ticker: str) -> ForeignFiler | None:
        wanted = ticker.upper()
        return next((item for item in self.foreign_filers if item.ticker.upper() == wanted), None)

    @property
    def bank_tickers(self) -> frozenset[str]:
        return frozenset(item.ticker.upper() for item in self.foreign_filers if item.bank)


class SmallCapConfig(BaseModel):
    """Universe D. The floors are starting values, not validated ones (Northstar §7)."""

    model_config = ConfigDict(extra="forbid")

    description: str | None = None
    exchanges: list[str] = Field(default_factory=lambda: ["NYSE", "Nasdaq"])
    min_revenue_usd: int = 50_000_000
    max_revenue_usd: int = 1_000_000_000
    min_market_cap_usd: int = 100_000_000
    max_market_cap_usd: int = 5_000_000_000
    min_traded_value_usd: int = 1_000_000
    min_quarters: int = 5


class ForeignListing(BaseModel):
    """Universe E: a curated non-US listing. Not a `ForeignFiler` (a US-listed ADR)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # Yahoo symbol with its market suffix: the dot keeps it out of the US-only paths.
    ticker: str = Field(pattern=r"^[A-Z0-9-]+\.[A-Z]+$")
    name: str
    exchange: str
    currency: str = Field(pattern=r"^[A-Z]{3}$")


class ForeignConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str | None = None
    listings: list[ForeignListing] = Field(default_factory=list)


class GemsConfig(BaseModel):
    description: str | None = None
    min_market_cap_usd: int = 300_000_000
    max_market_cap_usd: int = 2_000_000_000
    min_revenue_usd: int = 50_000_000
    min_revenue_growth_yoy: float = 0.15
    min_fcf_yield: float = 0.04
    max_debt_to_equity: float = 0.5


class UniversesFile(BaseModel):
    model_config = ConfigDict(extra="ignore")

    tape: UniverseCatalog
    watchlist: UniverseCatalog
    live: LiveTapeConfig = Field(default_factory=LiveTapeConfig)
    valuation: ValuationConfig = Field(default_factory=ValuationConfig)
    small_cap: SmallCapConfig = Field(default_factory=SmallCapConfig)
    foreign: ForeignConfig = Field(default_factory=ForeignConfig)
    gems: GemsConfig = Field(default_factory=GemsConfig)


def load_universes() -> UniversesFile:
    path = CONFIG_DIR / "universes.yaml"
    with path.open(encoding="utf-8") as handle:
        raw = safe_load(handle)
    return UniversesFile.model_validate(raw)


def tape_with_roles(catalog: UniversesFile, roles: list[str]) -> list[CatalogInstrument]:
    wanted = set(roles)
    return [item for item in catalog.tape.instruments if item.role in wanted]


class FredSeriesItem(BaseModel):
    id: str
    name: str
    unit: str
    category: str | None = None
    insight: str | None = None
    watch: list[str] = Field(default_factory=list)
    frequency: str = "daily"
    region: str = "us"
    pack_view: str = "level"
    show_on_live: bool = True
    # False keeps reference-only series (rating curve buckets) out of the writer pack.
    in_pack: bool = True
    spine: bool = False
    scale: float = 1.0


class FredSeriesFile(BaseModel):
    series: list[FredSeriesItem] = Field(default_factory=list)


def load_fred_series() -> FredSeriesFile:
    path = CONFIG_DIR / "fred_series.yaml"
    with path.open(encoding="utf-8") as handle:
        raw = safe_load(handle)
    return FredSeriesFile.model_validate(raw)


PolymarketPick = Literal["soonest_end", "second_soonest_end", "first_open"]


class PolymarketEvent(BaseModel):
    slot: str
    label: str
    category: str
    show_on_live: bool = True
    notes: str | None = None
    short_label: str | None = None
    slug: str | None = None
    query: str | None = None
    slug_prefix: str | None = None
    pick: PolymarketPick = "soonest_end"
    # Rank the open set from search on every run instead of trusting an open stored slug
    # or a month-name guess. Needed when contracts sharing the prefix carry unguessable
    # suffixes (FOMC): a guess can skip the real soonest meeting.
    rank_by_search: bool = False


class PolymarketFile(BaseModel):
    events: list[PolymarketEvent] = Field(default_factory=list)
    search_hints: dict[str, list[str]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def unique_slots(self) -> Self:
        slots = [item.slot for item in self.events]
        if len(slots) != len(set(slots)):
            raise ValueError("duplicate Polymarket slot")
        return self


def load_polymarket() -> PolymarketFile:
    path = CONFIG_DIR / "polymarket_slugs.yaml"
    with path.open(encoding="utf-8") as handle:
        raw = safe_load(handle)
    return PolymarketFile.model_validate(raw)


class NewsBucket(BaseModel):
    category: str
    queries: list[str] = Field(default_factory=list)


class NewsQueriesFile(BaseModel):
    freshness_days: int = Field(default=2, ge=1, le=30)
    buckets: list[NewsBucket] = Field(default_factory=list)


def load_news_queries() -> NewsQueriesFile:
    path = CONFIG_DIR / "news_queries.yaml"
    with path.open(encoding="utf-8") as handle:
        raw = safe_load(handle)
    return NewsQueriesFile.model_validate(raw)


def publisher_key(name: str) -> str:
    """Normalized publisher identity shared by the catalog and stored rows."""
    text = name.strip().lower()
    text = text.removeprefix("www.").removesuffix(".com")
    return re.sub(r"[^a-z0-9]", "", text)


class NewsSourcesFile(BaseModel):
    """Read-time headline rules (`config/news_sources.yaml`)."""

    model_config = ConfigDict(frozen=True)

    tiers: dict[int, list[str]] = Field(default_factory=dict)
    blocked: list[str] = Field(default_factory=list)
    reject_title_patterns: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check(self) -> Self:
        seen: dict[str, str] = {}
        for label, names in [
            *((f"tier {k}", v) for k, v in self.tiers.items()),
            ("blocked", self.blocked),
        ]:
            for name in names:
                key = publisher_key(name)
                if not key:
                    raise ValueError(f"{label}: empty publisher name {name!r}")
                if key in seen and seen[key] != label:
                    raise ValueError(f"{name!r} listed in both {seen[key]} and {label}")
                seen[key] = label
        for pattern in self.reject_title_patterns:
            try:
                re.compile(pattern, re.IGNORECASE)
            except re.error as exc:
                raise ValueError(f"bad reject_title_patterns entry {pattern!r}: {exc}") from exc
        return self

    def tier_of(self) -> dict[str, int]:
        return {publisher_key(name): tier for tier, names in self.tiers.items() for name in names}

    def blocked_keys(self) -> frozenset[str]:
        return frozenset(publisher_key(name) for name in self.blocked)

    def title_patterns(self) -> list[re.Pattern[str]]:
        return [re.compile(pattern, re.IGNORECASE) for pattern in self.reject_title_patterns]


def load_news_sources() -> NewsSourcesFile:
    path = CONFIG_DIR / "news_sources.yaml"
    with path.open(encoding="utf-8") as handle:
        raw = safe_load(handle)
    return NewsSourcesFile.model_validate(raw or {})


class CatalystItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date: date
    title: str
    sep: bool = False
    type: str | None = None
    time: str | None = None


class CatalystsFile(BaseModel):
    # A mistyped section must fail: ingest_calendar deletes events that left the file.
    model_config = ConfigDict(extra="forbid")

    timezone: str = "America/New_York"
    default_times: dict[str, str] = Field(default_factory=dict)
    fomc: list[CatalystItem] = Field(default_factory=list)
    cpi: list[CatalystItem] = Field(default_factory=list)
    pce: list[CatalystItem] = Field(default_factory=list)
    nfp: list[CatalystItem] = Field(default_factory=list)
    gdp: list[CatalystItem] = Field(default_factory=list)
    jolts: list[CatalystItem] = Field(default_factory=list)
    speech: list[CatalystItem] = Field(default_factory=list)
    minutes: list[CatalystItem] = Field(default_factory=list)
    beige_book: list[CatalystItem] = Field(default_factory=list)
    ism: list[CatalystItem] = Field(default_factory=list)
    treasury: list[CatalystItem] = Field(default_factory=list)
    other: list[CatalystItem] = Field(default_factory=list)


def load_catalysts() -> CatalystsFile:
    path = CONFIG_DIR / "catalysts.yaml"
    with path.open(encoding="utf-8") as handle:
        raw = safe_load(handle)
    return CatalystsFile.model_validate(raw)


class CreditCalibrationName(BaseModel):
    ticker: str
    bucket: Literal["AAA", "AA", "A", "BBB", "BB", "B", "CCC"]
    rating: str
    agency: str
    as_of: str | None = None
    source: str | None = None
    confidence: Literal["high", "medium", "low"]
    fit: bool = True
    holdout: bool = False
    note: str | None = None

    @property
    def fitted(self) -> bool:
        return self.fit and not self.holdout and self.confidence != "low"


class CreditCalibrationFile(BaseModel):
    version: str
    exclude_sectors: list[str] = Field(default_factory=list)
    exclude_tickers: list[str] = Field(default_factory=list)
    names: list[CreditCalibrationName] = Field(default_factory=list)

    def by_ticker(self) -> dict[str, CreditCalibrationName]:
        return {item.ticker: item for item in self.names}


def load_credit_calibration() -> CreditCalibrationFile:
    path = CONFIG_DIR / "credit_calibration.yaml"
    with path.open(encoding="utf-8") as handle:
        raw = safe_load(handle)
    return CreditCalibrationFile.model_validate(raw)


KalshiKind = Literal["range", "outcomes", "binary"]


class KalshiSeries(BaseModel):
    slot: str
    series: str
    kind: KalshiKind
    label: str
    pairs_with: str | None = None
    outcomes: dict[str, str] = Field(default_factory=dict)

    def outcome_key(self, market_ticker: str) -> str | None:
        """Outcome key for a market ticker such as `KXFEDDECISION-26DEC-H25`."""
        return self.outcomes.get(market_ticker.rsplit("-", 1)[-1])


class KalshiFile(BaseModel):
    series: list[KalshiSeries] = Field(default_factory=list)

    @model_validator(mode="after")
    def unique_slots(self) -> Self:
        slots = [item.slot for item in self.series]
        if len(slots) != len(set(slots)):
            raise ValueError("kalshi_series.yaml has duplicate slots")
        return self

    def by_kind(self, kind: KalshiKind) -> list[KalshiSeries]:
        return [item for item in self.series if item.kind == kind]

    def paired(self) -> dict[str, KalshiSeries]:
        """Polymarket slot -> the Kalshi series shown on the same Live row."""
        return {item.pairs_with: item for item in self.series if item.pairs_with}


def load_kalshi() -> KalshiFile:
    with (CONFIG_DIR / "kalshi_series.yaml").open(encoding="utf-8") as handle:
        return KalshiFile.model_validate(safe_load(handle))


class CftcContract(BaseModel):
    key: str
    label: str
    code: str


class CftcFile(BaseModel):
    contracts: list[CftcContract] = Field(default_factory=list)

    def codes(self) -> list[str]:
        return [item.code for item in self.contracts]


def load_cftc() -> CftcFile:
    with (CONFIG_DIR / "cftc_contracts.yaml").open(encoding="utf-8") as handle:
        return CftcFile.model_validate(safe_load(handle))


class Levels(BaseModel):
    amber: float
    red: float


class CashBurnRule(BaseModel):
    red_financing_gap: float


class BucketRule(BaseModel):
    amber: Literal["AAA", "AA", "A", "BBB", "BB", "B", "CCC"]
    red: Literal["AAA", "AA", "A", "BBB", "BB", "B", "CCC"]


class EarningsNearRule(BaseModel):
    sessions: int = Field(ge=1)


class FlagRules(BaseModel):
    leverage: Levels
    interest_cover: Levels  # lower is worse
    dilution: Levels
    cash_burn: CashBurnRule
    implied_credit: BucketRule
    short_interest: Levels
    earnings_near: EarningsNearRule


class CrossReadRules(BaseModel):
    growth_min: float
    fcf_drop: float
    own_cheap_pctile: float
    own_rich_pctile: float
    sector_gap_points: float
    price_move_3m: float
    revision_90d: float
    cash_conversion_min: float
    buyback_min: float
    leverage_rise: float
    rating_gap_buckets: int


class RiskFlagsFile(BaseModel):
    flags: FlagRules
    cross_reads: CrossReadRules


def load_risk_flags() -> RiskFlagsFile:
    with (CONFIG_DIR / "risk_flags.yaml").open(encoding="utf-8") as handle:
        return RiskFlagsFile.model_validate(safe_load(handle))
