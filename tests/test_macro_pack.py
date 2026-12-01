from datetime import date, timedelta
from decimal import Decimal

from analytics.macro_pack import count_changes, named_facts, series_row, yoy_mom_pct
from analytics.outlook_judgment import build_judgment
from store.catalog import FredSeriesItem


def test_yoy_mom_from_index() -> None:
    points = [
        (date(2025, 7, 1), Decimal("300")),
        (date(2025, 8, 1), Decimal("301")),
        (date(2026, 7, 1), Decimal("309")),
        (date(2026, 8, 1), Decimal("312")),
    ]
    yoy, mom = yoy_mom_pct(points)
    assert yoy == 3.65  # 312/301 - 1
    assert mom == 0.97  # 312/309 - 1


def test_yoy_none_when_prior_year_month_missing() -> None:
    # FRED has no October 2025 CPI (shutdown): Oct-26 vs Sep-25 is 13 months, not YoY.
    points = [
        (date(2025, 9, 1), Decimal("324.245")),
        (date(2025, 11, 1), Decimal("325.063")),
        (date(2026, 9, 1), Decimal("336.298")),
        (date(2026, 10, 1), Decimal("337.476")),
    ]
    yoy, mom = yoy_mom_pct(points)
    assert yoy is None
    assert mom == 0.35


def test_mom_none_when_prior_month_missing() -> None:
    points = [
        (date(2024, 11, 1), Decimal("300")),
        (date(2025, 9, 1), Decimal("310")),
        (date(2025, 11, 1), Decimal("312")),
    ]
    yoy, mom = yoy_mom_pct(points)
    assert yoy == 4.0
    assert mom is None


def test_count_changes_payrolls() -> None:
    points = [
        (date(2026, 5, 1), Decimal("159000")),
        (date(2026, 6, 1), Decimal("159120")),
        (date(2026, 7, 1), Decimal("159200")),
        (date(2026, 8, 1), Decimal("159340")),
    ]
    level, mom, avg = count_changes(points)
    assert level == 159340.0
    assert mom == 140.0
    assert avg == 113.3


def test_count_diff_weekly_sets_change_label() -> None:
    meta = FredSeriesItem(
        id="ICSA",
        name="Initial claims",
        unit="thousands",
        pack_view="count_diff",
        frequency="weekly",
        scale=0.001,
        spine=True,
    )
    points = [
        (date(2026, 8, 8), Decimal("220000")),
        (date(2026, 8, 15), Decimal("216000")),
    ]
    row = series_row(meta, points, as_of=date(2026, 8, 27))
    assert row["change_label"] == "weekly"
    assert row["print_change"] == -4.0
    assert row["value"] == 216.0
    assert row["spine"] is True


def test_series_row_index_yoy_uses_yoy_as_value() -> None:
    meta = FredSeriesItem(
        id="CPIAUCSL",
        name="CPI all items",
        unit="index",
        pack_view="index_yoy",
        frequency="monthly",
    )
    points = [
        (date(2025, 7, 1), Decimal("100")),
        (date(2026, 7, 1), Decimal("103")),
    ]
    row = series_row(meta, points, as_of=date(2026, 8, 27))
    assert row["value"] == 3.0
    assert row["yoy_pct"] == 3.0
    assert row["value_index"] == 103.0
    assert row["lag_days"] == 57
    assert row["stale"] is False
    stale = series_row(meta, points, as_of=date(2026, 10, 1))
    assert stale["lag_days"] == 92
    assert stale["stale"] is True


def test_named_facts_fed_vs_2y_and_curve_bp() -> None:
    facts = named_facts(
        [
            {"series_id": "DGS2", "value": 4.1},
            {"series_id": "DFF", "value": 4.33},
            {"series_id": "T10Y2Y", "value": 0.25, "w1_bp": 8.0},
            {"series_id": "DGS10", "value": 4.35, "w1_bp": 6.0},
            {"series_id": "DFII10", "value": 1.9},
            {"series_id": "T10YIE", "value": 2.45},
        ]
    )
    assert facts["fed_vs_2y_bp"] == -23.0
    assert facts["curve_2s10s_bp"] == 25.0
    assert facts["curve_2s10s_w1_bp"] == 8.0
    assert facts["dgs10_w1_bp"] == 6.0


def test_named_facts_front_end_and_long_end_d1() -> None:
    facts = named_facts(
        [
            {"series_id": "DGS2", "value": 4.31, "d1_bp": 7.0, "w1_bp": 5.0},
            {"series_id": "DGS30", "value": 5.18, "d1_bp": -8.0, "w1_bp": -12.0},
            {"series_id": "DGS10", "value": 4.68, "w1_bp": 1.0},
        ]
    )
    assert facts["dgs2_d1_bp"] == 7.0
    assert facts["dgs30_d1_bp"] == -8.0
    assert facts["dgs30_w1_bp"] == -12.0


def test_judgment_names_be_vs_cpi_and_watch_print() -> None:
    judgment = build_judgment(
        facts={"breakeven_10y": 2.32, "dgs10": 4.64, "curve_2s10s": 0.47},
        macro=[
            {"series_id": "CPIAUCSL", "yoy_pct": 3.3},
            {"series_id": "PAYEMS", "print_change": -23.0},
        ],
        odds=[
            {
                "label": "Sep FOMC",
                "top_outcome": "Hold",
                "top_implied_yes": 0.715,
            }
        ],
        events=[{"date": "2026-09-04", "title": "Employment Situation (August)", "kind": "nfp"}],
        risk_on={"score": 0.6},
    )
    assert judgment["regime"]["inflation"] == "market_below_trailing"
    assert judgment["regime"]["policy"] == "hold_base"
    assert any("3.3" in item for item in judgment["takeaways"])
    assert judgment["watch"][0]["last_print"] == "PAYEMS print_change -23.0"


def test_judgment_policy_follows_front_meeting_not_later_hold() -> None:
    judgment = build_judgment(
        facts={},
        macro=[],
        odds=[
            {
                "slot": "next_fomc",
                "label": "Fed path",
                "top_outcome": "Hold",
                "top_implied_yes": 0.695,
            },
            {
                "slot": "front_fomc",
                "label": "Next FOMC",
                "top_outcome": "Hike 25bp",
                "top_implied_yes": 0.735,
            },
        ],
        events=[],
        risk_on=None,
    )
    assert judgment["regime"]["policy"] == "hike_base"


def test_judgment_policy_unset_when_front_outcome_is_unclassified() -> None:
    judgment = build_judgment(
        facts={},
        macro=[],
        odds=[
            {
                "slot": "next_fomc",
                "label": "Fed path",
                "top_outcome": "Hold",
                "top_implied_yes": 0.97,
            },
            {
                "slot": "front_fomc",
                "label": "Next FOMC",
                "top_outcome": "3.75-4.00%",
                "top_implied_yes": 0.6,
            },
        ],
        events=[],
        risk_on=None,
    )
    assert judgment["regime"]["policy"] is None


def test_judgment_policy_reads_negated_move_as_hold() -> None:
    judgment = build_judgment(
        facts={},
        macro=[],
        odds=[{"slot": "front_fomc", "top_outcome": "No hike", "top_implied_yes": 0.8}],
        events=[],
        risk_on=None,
    )
    assert judgment["regime"]["policy"] == "hold_base"


def test_judgment_ranks_fomc_above_ism_and_speech_attaches_dgs2() -> None:
    judgment = build_judgment(
        facts={"dgs2": 4.31},
        macro=[{"series_id": "DGS2", "value": 4.31}],
        odds=[],
        events=[
            {"date": "2026-09-01", "title": "ISM Manufacturing (August)", "kind": "ism"},
            {"date": "2026-09-16", "title": "FOMC decision + SEP", "kind": "fomc"},
            {
                "date": "2026-08-28",
                "title": "Jackson Hole Chair keynote",
                "kind": "speech",
            },
        ],
        risk_on=None,
        as_of=date(2026, 8, 29),
    )
    kinds = [item["kind"] for item in judgment["watch"]]
    assert kinds[:3] == ["speech", "fomc", "ism"]
    speech = next(item for item in judgment["watch"] if item["kind"] == "speech")
    assert speech["last_print"] == "DGS2 value 4.31"


def test_judgment_policy_comms_front_vs_long() -> None:
    judgment = build_judgment(
        facts={"dgs2": 4.31, "dgs2_d1_bp": 7.0, "dgs30_d1_bp": -8.0},
        macro=[],
        odds=[
            {
                "label": "Sep FOMC",
                "top_outcome": "Hike",
                "top_implied_yes": 0.574,
            }
        ],
        events=[],
        risk_on=None,
        policy_items=[
            {
                "kind": "speech",
                "speaker": "Chairman Warsh",
                "title": "Keynote remarks by Chairman Warsh at Jackson Hole",
                "published_at": "2026-08-28T14:00:00+00:00",
                "excerpt": "The 2 percent PCE target is firm, fixed. We have work to do.",
            }
        ],
    )
    comms = judgment["policy_comms"]
    assert comms["kind"] == "speech"
    assert comms["stance"] == "hawkish"
    notes = {item["note"] for item in comms["tensions"]}
    assert "front_vs_long" in notes
    assert "odds_vs_front_end" in notes
    assert "Jackson Hole" in judgment["takeaways"][0]
    assert "unavailable" not in judgment["takeaways"][0]
    assert judgment["tensions"][0]["note"] == "front_vs_long"


def test_judgment_skips_same_way_1bp_as_front_long() -> None:
    judgment = build_judgment(
        facts={"dgs2": 4.2, "dgs2_d1_bp": 1.0, "dgs30_d1_bp": 1.0},
        macro=[],
        odds=[],
        events=[],
        risk_on=None,
        policy_items=[
            {
                "kind": "speech",
                "title": "Warsh, In Our Time",
                "published_at": "2026-08-28T14:00:00+00:00",
                "excerpt": "Speech At Jackson Hole, Wyoming",
            }
        ],
        as_of=date(2026, 8, 30),
    )
    comms = judgment["policy_comms"]
    assert comms["speaker"] == "Warsh"
    assert comms["event"] == "Warsh: In Our Time"
    assert comms["stance"] is None
    assert all(item["note"] != "front_vs_long" for item in comms["tensions"])
    assert "stance" not in judgment["takeaways"][0]


def test_judgment_maps_boj_to_yen_and_ecb_to_deposit() -> None:
    judgment = build_judgment(
        facts={},
        macro=[
            {"series_id": "DEXJPUS", "value": 148.2},
            {"series_id": "ECBDFR", "value": 2.0},
        ],
        odds=[],
        events=[
            {"date": "2026-09-18", "title": "BoJ decision", "kind": "central_bank"},
            {"date": "2026-09-10", "title": "ECB decision", "kind": "central_bank"},
        ],
        risk_on=None,
        co_moves=[
            {
                "ids": ["DEXJPUS", "SMH"],
                "window": "1d",
                "changes": {"DEXJPUS": -1.2, "SMH": -2.1},
                "hint": "fx_jpy",
            }
        ],
    )
    by_title = {item["title"]: item for item in judgment["watch"]}
    assert by_title["BoJ decision"]["last_print"] == "DEXJPUS value 148.2"
    assert by_title["ECB decision"]["last_print"] == "ECBDFR value 2.0"
    assert judgment["co_moves"][0]["hint"] == "fx_jpy"


def _cpi_meta() -> FredSeriesItem:
    return FredSeriesItem(
        id="CPIAUCSL",
        name="CPI",
        unit="index",
        category="inflation",
        frequency="monthly",
        pack_view="index_yoy",
    )


def test_series_row_notes_source_gap_across_january() -> None:
    # Jan-27 YoY needs Jan-26; it is missing although the window starts earlier.
    points = [
        (date(2025, 12, 1), Decimal("300")),
        (date(2026, 2, 1), Decimal("301")),
        (date(2026, 12, 1), Decimal("309")),
        (date(2027, 1, 1), Decimal("310")),
    ]
    row = series_row(_cpi_meta(), points, as_of=date(2027, 2, 12))
    assert row["yoy_pct"] is None
    assert row["mom_pct"] == 0.32
    assert row["yoy_note"] == "no 2026-01 print in source; YoY unavailable"


def test_series_row_notes_window_not_source() -> None:
    points = [(date(2026, 3, 1), Decimal("300")), (date(2026, 4, 1), Decimal("301"))]
    row = series_row(_cpi_meta(), points, as_of=date(2026, 5, 12))
    assert row["yoy_note"] == "2025-04 print is outside the loaded window; YoY unavailable"


def test_series_row_has_no_note_when_yoy_present() -> None:
    points = [(date(2025, 4, 1), Decimal("300")), (date(2026, 4, 1), Decimal("309"))]
    row = series_row(_cpi_meta(), points, as_of=date(2026, 5, 12))
    assert row["yoy_pct"] == 3.0
    assert "yoy_note" not in row


def test_judgment_falls_back_to_cpi_mom_and_pce_anchor() -> None:
    macro = [
        {"series_id": "CPIAUCSL", "yoy_pct": None, "mom_pct": 0.35},
        {"series_id": "PCEPILFE", "yoy_pct": 3.12, "mom_pct": 0.32},
    ]
    judgment = build_judgment(
        facts={"breakeven_10y": 2.22},
        macro=macro,
        odds=[],
        events=[{"date": "2026-12-10", "kind": "cpi", "title": "CPI (November)"}],
        as_of=date(2026, 11, 10),
        risk_on=None,
    )
    assert judgment["regime"]["inflation"] == "market_below_trailing"
    assert any("CPIAUCSL mom_pct 0.35" in item for item in judgment["takeaways"])
    assert judgment["invalidation"] == "CPIAUCSL mom_pct above 0.35."
    assert judgment["watch"][0]["last_print"] == "CPIAUCSL mom_pct 0.35"
    assert any(t["right"] == "PCEPILFE yoy_pct 3.12" for t in judgment["tensions"])


def test_pack_macro_window_reaches_the_month_before_a_year_old_print() -> None:
    from agent.pack import MACRO_HISTORY_DAYS

    as_of = date(2026, 12, 1)
    # A monthly print dated 2025-09-01 must load, so a missing 2025-10 reads as a source gap.
    assert as_of - timedelta(days=MACRO_HISTORY_DAYS) <= date(2025, 9, 1)
    points = [
        (date(2025, 9, 1), Decimal("300")),
        (date(2025, 11, 1), Decimal("301")),
        (date(2026, 10, 1), Decimal("309")),
    ]
    row = series_row(_cpi_meta(), points, as_of=as_of)
    assert row["yoy_note"] == "no 2025-10 print in source; YoY unavailable"
