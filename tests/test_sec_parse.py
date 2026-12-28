from datetime import date
from decimal import Decimal

from ingest.sec.parse import (
    fresh_ttm,
    fy_history_from_facts,
    tickers_from_payload,
    ttm_from_facts,
    ttm_history_from_facts,
    usable_ttm,
    yahoo_symbol,
)


def test_yahoo_symbol_maps_share_classes() -> None:
    assert yahoo_symbol("BRK.B") == "BRK-B"
    assert yahoo_symbol("aapl") == "AAPL"


def test_tickers_exchange_filters_nyse_nasdaq() -> None:
    payload = {
        "fields": ["cik", "name", "ticker", "exchange"],
        "data": [
            [320193, "Apple Inc.", "AAPL", "Nasdaq"],
            [1046179, "Southwest Airlines", "LUV", "NYSE"],
            [1045810, "NVIDIA", "NVDA", "Nasdaq"],
            [1067983, "Berkshire Hathaway", "BRK-B", "NYSE"],
            [1067983, "Berkshire Hathaway", "BRK-A", "NYSE"],
            [123456, "Some ETF", "SPY", "NYSE ARCA"],
            [2, "Unit", "ABCD.U", "NYSE American"],
        ],
    }
    rows = tickers_from_payload(payload, exchanges=["NYSE", "Nasdaq", "NYSE American"])
    tickers = {item.ticker for item in rows}
    assert {"AAPL", "LUV", "NVDA", "BRK-B", "BRK-A"} <= tickers
    assert "SPY" not in tickers
    assert "ABCD.U" not in tickers
    by_ticker = {item.ticker: item for item in rows}
    assert by_ticker["AAPL"].cik == "0000320193"
    assert by_ticker["AAPL"].exchange == "Nasdaq"


def test_ttm_sums_last_four_quarters() -> None:
    payload = {
        "cik": 320193,
        "facts": {
            "us-gaap": {
                "RevenueFromContractWithCustomerExcludingAssessedTax": {
                    "units": {
                        "USD": [
                            _q("2025-04-01", "2025-06-30", 90_000_000_000, "10-Q"),
                            _q("2025-01-01", "2025-03-31", 80_000_000_000, "10-Q"),
                            _q("2024-10-01", "2024-12-31", 70_000_000_000, "10-K"),
                            _q("2024-07-01", "2024-09-30", 60_000_000_000, "10-Q"),
                            _q("2024-04-01", "2024-06-30", 10_000_000_000, "10-Q"),
                            {
                                "start": "2024-01-01",
                                "end": "2024-12-31",
                                "val": 999_000_000_000,
                                "form": "10-K",
                            },
                        ]
                    }
                },
                "OperatingIncomeLoss": {
                    "units": {
                        "USD": [
                            _q("2025-04-01", "2025-06-30", 10_000_000_000, "10-Q"),
                            _q("2025-01-01", "2025-03-31", 10_000_000_000, "10-Q"),
                            _q("2024-10-01", "2024-12-31", 10_000_000_000, "10-K"),
                            _q("2024-07-01", "2024-09-30", 10_000_000_000, "10-Q"),
                        ]
                    }
                },
                "DepreciationAndAmortization": {
                    "units": {
                        "USD": [
                            _q("2025-04-01", "2025-06-30", 1_000_000_000, "10-Q"),
                            _q("2025-01-01", "2025-03-31", 1_000_000_000, "10-Q"),
                            _q("2024-10-01", "2024-12-31", 1_000_000_000, "10-K"),
                            _q("2024-07-01", "2024-09-30", 1_000_000_000, "10-Q"),
                        ]
                    }
                },
            }
        },
    }
    metric = ttm_from_facts(payload)
    assert metric is not None
    assert metric.cik == "0000320193"
    assert metric.revenue == Decimal("300000000000")
    assert metric.as_of == date(2025, 6, 30)
    assert metric.ebitda == Decimal("44000000000")
    assert not usable_ttm(metric)


def test_ttm_falls_back_to_annual_and_rejects_sub_billion() -> None:
    small = {
        "cik": 1,
        "facts": {
            "us-gaap": {
                "Revenues": {
                    "units": {
                        "USD": [
                            {
                                "start": "2024-01-01",
                                "end": "2024-12-31",
                                "val": 400_000_000,
                                "form": "10-K",
                            }
                        ]
                    }
                }
            }
        },
    }
    metric = ttm_from_facts(small)
    assert metric is not None
    assert metric.revenue == Decimal("400000000")
    assert ttm_from_facts(small, require_quarters=True) is None
    empty = {"cik": 2, "facts": {"us-gaap": {}}}
    assert ttm_from_facts(empty) is None


def test_usable_ttm_requires_positive_ebitda_and_ev_inputs() -> None:
    metric = ttm_from_facts(_ev_payload())
    assert metric is not None
    assert usable_ttm(metric)
    assert metric.fcf is not None
    missing_shares = ttm_from_facts(_ev_payload(shares=None))
    assert missing_shares is not None
    assert not usable_ttm(missing_shares)
    loss = ttm_from_facts(_ev_payload(ebit=-2_000_000_000))
    assert loss is not None
    assert loss.ebitda is not None and loss.ebitda < 0
    assert not usable_ttm(loss)


def test_flow_ttm_prefers_current_quarters_over_stale_annual() -> None:
    payload = {
        "cik": 1,
        "facts": {
            "us-gaap": {
                "RevenueFromContractWithCustomerExcludingAssessedTax": {
                    "units": {
                        "USD": [
                            {
                                "start": "2014-01-01",
                                "end": "2014-12-31",
                                "val": 50_000_000_000,
                                "form": "10-K",
                            }
                        ]
                    }
                },
                "Revenues": {
                    "units": {
                        "USD": [
                            _q("2025-04-01", "2025-06-30", 10_000_000_000, "10-Q"),
                            _q("2025-01-01", "2025-03-31", 10_000_000_000, "10-Q"),
                            _q("2024-10-01", "2024-12-31", 10_000_000_000, "10-K"),
                            _q("2024-07-01", "2024-09-30", 10_000_000_000, "10-Q"),
                        ]
                    }
                },
            }
        },
    }
    metric = ttm_from_facts(payload, require_quarters=True)
    assert metric is not None
    assert metric.revenue == Decimal("40000000000")
    assert metric.as_of == date(2025, 6, 30)
    assert not fresh_ttm(metric, today=date(2026, 8, 18), max_age_days=30)
    assert fresh_ttm(metric, today=date(2026, 8, 18))


def test_ebitda_sums_split_depreciation_and_amortization() -> None:
    quarters = [
        _q("2025-04-01", "2025-06-30", 8_000_000_000, "10-Q"),
        _q("2025-01-01", "2025-03-31", 8_000_000_000, "10-Q"),
        _q("2024-10-01", "2024-12-31", 8_000_000_000, "10-K"),
        _q("2024-07-01", "2024-09-30", 8_000_000_000, "10-Q"),
    ]
    payload = {
        "cik": 789019,
        "facts": {
            "us-gaap": {
                "Revenues": {
                    "units": {
                        "USD": [
                            _q("2025-04-01", "2025-06-30", 70_000_000_000, "10-Q"),
                            _q("2025-01-01", "2025-03-31", 70_000_000_000, "10-Q"),
                            _q("2024-10-01", "2024-12-31", 70_000_000_000, "10-K"),
                            _q("2024-07-01", "2024-09-30", 70_000_000_000, "10-Q"),
                        ]
                    }
                },
                "OperatingIncomeLoss": {"units": {"USD": quarters}},
                "Depreciation": {
                    "units": {
                        "USD": [
                            _q(q["start"], q["end"], 2_000_000_000, q["form"]) for q in quarters
                        ]
                    }
                },
                "AmortizationOfIntangibleAssets": {
                    "units": {
                        "USD": [
                            _q(q["start"], q["end"], 1_000_000_000, q["form"]) for q in quarters
                        ]
                    }
                },
                "NetCashProvidedByUsedInOperatingActivities": {
                    "units": {
                        "USD": [
                            _q(q["start"], q["end"], 12_000_000_000, q["form"]) for q in quarters
                        ]
                    }
                },
                "PaymentsToAcquirePropertyPlantAndEquipment": {
                    "units": {
                        "USD": [
                            _q(q["start"], q["end"], 3_000_000_000, q["form"]) for q in quarters
                        ]
                    }
                },
                "LongTermDebt": {"units": {"USD": [_instant("2025-06-30", 5_000_000_000)]}},
                "CashAndCashEquivalentsAtCarryingValue": {
                    "units": {"USD": [_instant("2025-06-30", 1_000_000_000)]}
                },
            },
            "dei": {
                "EntityCommonStockSharesOutstanding": {
                    "units": {"shares": [_instant("2025-06-30", 7_000_000_000)]}
                }
            },
        },
    }
    metric = ttm_from_facts(payload, require_quarters=True)
    assert metric is not None
    assert metric.ebitda == Decimal("44000000000")
    assert usable_ttm(metric)


def test_shares_fall_back_to_weighted_average() -> None:
    payload = _ev_payload(shares=None)
    payload["facts"]["us-gaap"]["WeightedAverageNumberOfSharesOutstandingBasic"] = {
        "units": {
            "shares": [
                {
                    "start": "2025-04-01",
                    "end": "2025-06-30",
                    "val": 2_500_000_000,
                    "form": "10-Q",
                },
                {
                    "start": "2025-01-01",
                    "end": "2025-06-30",
                    "val": 2_400_000_000,
                    "form": "10-Q",
                },
            ]
        }
    }
    metric = ttm_from_facts(payload, require_quarters=True)
    assert metric is not None
    assert metric.shares == Decimal("2500000000")
    assert usable_ttm(metric)


def test_ttm_history_keeps_complete_windows_only() -> None:
    payload = _ev_payload()
    rows = ttm_history_from_facts(payload, today=date(2026, 8, 18), years=5)
    assert [item.as_of for item in rows] == [date(2025, 6, 30)]
    assert ttm_from_facts(payload, require_quarters=True, through=date(2025, 3, 31)) is None


def test_fy_history_reads_annuals_and_cogs_gross_profit() -> None:
    payload = _fy_payload()
    rows = fy_history_from_facts(payload, today=date(2026, 9, 14), years=6)
    assert [item.as_of for item in rows] == [
        date(2023, 9, 30),
        date(2024, 9, 28),
        date(2025, 9, 27),
    ]
    latest = rows[-1]
    assert latest.fiscal_year == 2025
    assert latest.revenue == Decimal("150000000000")
    assert latest.net_income == Decimal("30000000000")
    assert latest.cfo == Decimal("40000000000")
    assert latest.gross_profit == Decimal("70000000000")
    assert latest.total_assets == Decimal("350000000000")
    assert latest.long_term_debt == Decimal("80000000000")
    assert latest.shares == Decimal("15000000000")


def test_fy_prefers_noncurrent_long_term_debt() -> None:
    payload = _fy_payload()
    payload["facts"]["us-gaap"]["LongTermDebt"] = {
        "units": {"USD": [_instant("2025-09-27", 99_000_000_000, "10-K")]}
    }
    rows = fy_history_from_facts(payload, today=date(2026, 9, 14))
    assert rows[-1].long_term_debt == Decimal("80000000000")


def _q(start: str, end: str, val: int, form: str) -> dict[str, object]:
    return {"start": start, "end": end, "val": val, "form": form}


def _instant(end: str, val: int, form: str = "10-Q") -> dict[str, object]:
    return {"end": end, "val": val, "form": form}


def _ev_payload(*, shares: int | None = 1_000_000_000, ebit: int = 10_000_000_000) -> dict:
    quarters = [
        _q("2025-04-01", "2025-06-30", ebit, "10-Q"),
        _q("2025-01-01", "2025-03-31", ebit, "10-Q"),
        _q("2024-10-01", "2024-12-31", ebit, "10-K"),
        _q("2024-07-01", "2024-09-30", ebit, "10-Q"),
    ]
    da = [_q(item["start"], item["end"], 1_000_000_000, item["form"]) for item in quarters]
    facts: dict = {
        "us-gaap": {
            "Revenues": {"units": {"USD": [
                _q("2025-04-01", "2025-06-30", 20_000_000_000, "10-Q"),
                _q("2025-01-01", "2025-03-31", 20_000_000_000, "10-Q"),
                _q("2024-10-01", "2024-12-31", 20_000_000_000, "10-K"),
                _q("2024-07-01", "2024-09-30", 20_000_000_000, "10-Q"),
            ]}},
            "OperatingIncomeLoss": {"units": {"USD": quarters}},
            "DepreciationAndAmortization": {"units": {"USD": da}},
            "NetCashProvidedByUsedInOperatingActivities": {"units": {"USD": da}},
            "PaymentsToAcquirePropertyPlantAndEquipment": {
                "units": {
                    "USD": [_q(q["start"], q["end"], 200_000_000, q["form"]) for q in quarters]
                }
            },
            "LongTermDebt": {"units": {"USD": [_instant("2025-06-30", 5_000_000_000)]}},
            "CashAndCashEquivalentsAtCarryingValue": {
                "units": {"USD": [_instant("2025-06-30", 1_000_000_000)]}
            },
        }
    }
    if shares is not None:
        facts["dei"] = {
            "EntityCommonStockSharesOutstanding": {
                "units": {"shares": [_instant("2025-06-30", shares)]}
            }
        }
    return {"cik": 320193, "facts": facts}


def _annual(start: str, end: str, val: int) -> dict[str, object]:
    return {"start": start, "end": end, "val": val, "form": "10-K"}


def _fy_payload() -> dict:
    years = [
        ("2022-10-01", "2023-09-30", 100_000_000_000, 20_000_000_000, 25_000_000_000),
        ("2023-10-01", "2024-09-28", 120_000_000_000, 24_000_000_000, 32_000_000_000),
        ("2024-10-01", "2025-09-27", 150_000_000_000, 30_000_000_000, 40_000_000_000),
    ]
    revenue = [_annual(start, end, rev) for start, end, rev, _ni, _cfo in years]
    ni = [_annual(start, end, ni) for start, end, _rev, ni, _cfo in years]
    cfo = [_annual(start, end, cfo) for start, end, _rev, _ni, cfo in years]
    cogs = [_annual(start, end, 80_000_000_000) for start, end, _rev, _ni, _cfo in years]
    ebit = [_annual(start, end, 35_000_000_000) for start, end, _rev, _ni, _cfo in years]
    instants = [
        _instant("2023-09-30", 250_000_000_000, "10-K"),
        _instant("2024-09-28", 300_000_000_000, "10-K"),
        _instant("2025-09-27", 350_000_000_000, "10-K"),
    ]
    current = [
        _instant("2023-09-30", 100_000_000_000, "10-K"),
        _instant("2024-09-28", 120_000_000_000, "10-K"),
        _instant("2025-09-27", 140_000_000_000, "10-K"),
    ]
    cl = [
        _instant("2023-09-30", 50_000_000_000, "10-K"),
        _instant("2024-09-28", 55_000_000_000, "10-K"),
        _instant("2025-09-27", 60_000_000_000, "10-K"),
    ]
    ltd = [
        _instant("2023-09-30", 90_000_000_000, "10-K"),
        _instant("2024-09-28", 85_000_000_000, "10-K"),
        _instant("2025-09-27", 80_000_000_000, "10-K"),
    ]
    liab = [
        _instant("2023-09-30", 140_000_000_000, "10-K"),
        _instant("2024-09-28", 140_000_000_000, "10-K"),
        _instant("2025-09-27", 140_000_000_000, "10-K"),
    ]
    equity = [
        _instant("2023-09-30", 110_000_000_000, "10-K"),
        _instant("2024-09-28", 160_000_000_000, "10-K"),
        _instant("2025-09-27", 210_000_000_000, "10-K"),
    ]
    re = [
        _instant("2023-09-30", 80_000_000_000, "10-K"),
        _instant("2024-09-28", 100_000_000_000, "10-K"),
        _instant("2025-09-27", 130_000_000_000, "10-K"),
    ]
    shares = [
        _instant("2023-09-30", 15_000_000_000, "10-K"),
        _instant("2024-09-28", 15_000_000_000, "10-K"),
        _instant("2025-09-27", 15_000_000_000, "10-K"),
    ]
    return {
        "cik": 320193,
        "facts": {
            "us-gaap": {
                "Revenues": {"units": {"USD": revenue}},
                "NetIncomeLoss": {"units": {"USD": ni}},
                "NetCashProvidedByUsedInOperatingActivities": {"units": {"USD": cfo}},
                "CostOfGoodsSold": {"units": {"USD": cogs}},
                "OperatingIncomeLoss": {"units": {"USD": ebit}},
                "Assets": {"units": {"USD": instants}},
                "AssetsCurrent": {"units": {"USD": current}},
                "LiabilitiesCurrent": {"units": {"USD": cl}},
                "LongTermDebtNoncurrent": {"units": {"USD": ltd}},
                "Liabilities": {"units": {"USD": liab}},
                "StockholdersEquity": {"units": {"USD": equity}},
                "RetainedEarningsAccumulatedDeficit": {"units": {"USD": re}},
            },
            "dei": {
                "EntityCommonStockSharesOutstanding": {"units": {"shares": shares}},
            },
        },
    }


def test_ttm_derives_q4_and_ytd_cash_flow_quarters() -> None:
    metric = ttm_from_facts(_ytd_payload(), require_quarters=True)
    assert metric is not None
    assert metric.as_of == date(2026, 6, 30)
    # Q2'26 70 + Q1'26 60 + Q4'25 (FY 140 − 9M 90 = 50) + Q3'25 40, not Q2'25 in Q4's place.
    assert metric.revenue == Decimal("220")
    assert metric.ebitda == Decimal("44")
    # CFO YTD 6M'26 20 − 3M 9 = 11, + 9, + (30 − 20), + (20 − 12).
    assert metric.cfo == Decimal("38")
    assert metric.capex == Decimal("6")
    assert metric.fcf == Decimal("32")


def test_ttm_history_includes_december_window() -> None:
    rows = ttm_history_from_facts(_ytd_payload(), today=date(2026, 10, 31), years=5)
    by_end = {item.as_of: item for item in rows}
    assert date(2025, 12, 31) in by_end
    assert by_end[date(2025, 12, 31)].revenue == Decimal("140")
    assert by_end[date(2025, 12, 31)].fcf == Decimal("26")
    assert by_end[date(2026, 3, 31)].fcf != by_end[date(2026, 6, 30)].fcf


def test_ttm_refuses_window_with_missing_quarter() -> None:
    payload = _ytd_payload()
    rows = payload["facts"]["us-gaap"]["Revenues"]["units"]["USD"]
    payload["facts"]["us-gaap"]["Revenues"]["units"]["USD"] = [
        item for item in rows if item["end"] not in ("2025-09-30", "2025-12-31")
    ]
    assert ttm_from_facts(payload, require_quarters=True) is None


def test_component_from_an_older_period_is_dropped() -> None:
    payload = _ytd_payload()
    cfo = payload["facts"]["us-gaap"]["NetCashProvidedByUsedInOperatingActivities"]
    cfo["units"]["USD"] = [item for item in cfo["units"]["USD"] if item["end"] != "2026-06-30"]
    metric = ttm_from_facts(payload, require_quarters=True)
    assert metric is not None
    assert metric.cfo is None
    assert metric.fcf is None
    assert not usable_ttm(metric)


def _drop_revenue(payload: dict, *spans: tuple[str, str]) -> None:
    usd = payload["facts"]["us-gaap"]["Revenues"]["units"]["USD"]
    usd[:] = [item for item in usd if (item["start"], item["end"]) not in spans]


def test_ttm_bridges_missing_quarter_with_ytd() -> None:
    payload = _ytd_payload()
    # SEC companyfacts can skip a 10-Q: Q1'26 is gone, the Q2 10-Q's 6M YTD remains.
    _drop_revenue(payload, ("2026-01-01", "2026-03-31"))
    metric = ttm_from_facts(payload, require_quarters=True)
    assert metric is not None
    assert metric.as_of == date(2026, 6, 30)
    # FY'25 140 + 6M'26 130 − 6M'25 50, same as the full quarter chain.
    assert metric.revenue == Decimal("220")


def test_ytd_needs_prior_year_ytd() -> None:
    payload = _ytd_payload()
    _drop_revenue(payload, ("2026-01-01", "2026-03-31"), ("2025-01-01", "2025-06-30"))
    metric = ttm_from_facts(payload, require_quarters=True)
    assert metric is not None
    assert metric.as_of == date(2025, 12, 31)


def test_fiscal_year_is_the_ttm_when_its_last_10q_is_missing() -> None:
    payload = _ytd_payload()
    _drop_revenue(payload, ("2025-07-01", "2025-09-30"), ("2025-01-01", "2025-09-30"))
    metric = ttm_from_facts(payload, require_quarters=True, through=date(2025, 12, 31))
    assert metric is not None
    assert metric.as_of == date(2025, 12, 31)
    assert metric.revenue == Decimal("140")


def test_ytd_tolerates_52_53_week_drift() -> None:
    revenue = [
        _q("2024-09-29", "2025-09-27", 400, "10-K"),
        _q("2024-09-29", "2025-03-29", 190, "10-Q"),
        _q("2025-09-28", "2026-03-28", 210, "10-Q"),
        _q("2025-12-28", "2026-03-28", 100, "10-Q"),
    ]
    payload = {"cik": 1, "facts": {"us-gaap": {"Revenues": {"units": {"USD": revenue}}}}}
    metric = ttm_from_facts(payload, require_quarters=True)
    assert metric is not None
    assert metric.as_of == date(2026, 3, 28)
    assert metric.revenue == Decimal("420")


def test_revenue_reads_regulated_and_unregulated_total() -> None:
    payload = _ytd_payload()
    gaap = payload["facts"]["us-gaap"]
    gaap["RegulatedAndUnregulatedOperatingRevenue"] = gaap.pop("Revenues")
    metric = ttm_from_facts(payload, require_quarters=True)
    assert metric is not None
    assert metric.revenue == Decimal("220")


def test_revenue_prefers_total_over_contract_part() -> None:
    payload = _ytd_payload()
    gaap = payload["facts"]["us-gaap"]
    # URI-style: contract revenue (priority tag) is a slice of the `Revenues` total.
    part = [{**item, "val": item["val"] // 10} for item in gaap["Revenues"]["units"]["USD"]]
    gaap["RevenueFromContractWithCustomerExcludingAssessedTax"] = {"units": {"USD": part}}
    # Only the total tags a 3M Q4, so the merged chain borrows that one quarter.
    gaap["Revenues"]["units"]["USD"].append(_q("2025-10-01", "2025-12-31", 50, "10-K"))
    metric = ttm_from_facts(payload, require_quarters=True)
    assert metric is not None
    assert metric.revenue == Decimal("220")
    # URI: SEC dropped the same 10-Q for both tags, so both bridge by YTD.
    _drop_revenue(payload, ("2026-01-01", "2026-03-31"))
    contract = gaap["RevenueFromContractWithCustomerExcludingAssessedTax"]["units"]["USD"]
    contract[:] = [
        item for item in contract if (item["start"], item["end"]) != ("2026-01-01", "2026-03-31")
    ]
    bridged = ttm_from_facts(payload, require_quarters=True)
    assert bridged is not None
    assert bridged.revenue == Decimal("220")


def test_restatement_inflated_quarter_does_not_win_by_size() -> None:
    payload = _ytd_payload()
    gaap = payload["facts"]["us-gaap"]
    same = [dict(item) for item in gaap["Revenues"]["units"]["USD"]]
    gaap["RevenueFromContractWithCustomerExcludingAssessedTax"] = {"units": {"USD": same}}
    # APTV: FY from the pre-spin 10-K minus a restated 9M inflates the derived Q4.
    for item in gaap["Revenues"]["units"]["USD"]:
        if (item["start"], item["end"]) == ("2025-01-01", "2025-12-31"):
            item["val"] = 200
    metric = ttm_from_facts(payload, require_quarters=True)
    assert metric is not None
    assert metric.revenue == Decimal("220")


def test_revenue_gross_of_excise_tax_never_wins_by_size() -> None:
    payload = _ytd_payload()
    gaap = payload["facts"]["us-gaap"]
    gross = [{**item, "val": item["val"] * 2} for item in gaap["Revenues"]["units"]["USD"]]
    gaap["RevenueFromContractWithCustomerIncludingAssessedTax"] = {"units": {"USD": gross}}
    metric = ttm_from_facts(payload, require_quarters=True)
    assert metric is not None
    assert metric.revenue == Decimal("220")


def test_total_bridged_by_ytd_beats_a_full_chain_of_the_part() -> None:
    payload = _ytd_payload()
    gaap = payload["facts"]["us-gaap"]
    part = [{**item, "val": item["val"] // 10} for item in gaap["Revenues"]["units"]["USD"]]
    gaap["RevenueFromContractWithCustomerExcludingAssessedTax"] = {"units": {"USD": part}}
    # Only the total lost its Q1'26 10-Q; the part still has four quarters.
    _drop_revenue(payload, ("2026-01-01", "2026-03-31"))
    metric = ttm_from_facts(payload, require_quarters=True)
    assert metric is not None
    assert metric.as_of == date(2026, 6, 30)
    assert metric.revenue == Decimal("220")


def test_ytd_never_mixes_synonyms() -> None:
    revenue = [
        _q("2025-01-01", "2025-06-30", 50, "10-Q"),
        _q("2026-01-01", "2026-06-30", 60, "10-Q"),
        _q("2026-04-01", "2026-06-30", 30, "10-Q"),
    ]
    # The 10-K switched to the contract tag: FY 14 is a different line than the YTDs.
    contract = [_q("2025-01-01", "2025-12-31", 14, "10-K")]
    payload = {
        "cik": 1,
        "facts": {
            "us-gaap": {
                "Revenues": {"units": {"USD": revenue}},
                "RevenueFromContractWithCustomerExcludingAssessedTax": {"units": {"USD": contract}},
            }
        },
    }
    # Not 14 + 60 − 50 = 24, and not the FY 14 alone: that tag has no quarter.
    assert ttm_from_facts(payload, require_quarters=True) is None


def test_subtracted_prior_ytd_is_not_a_vote_for_size() -> None:
    def _tag(fy: int, prior: int) -> dict:
        return {
            "units": {
                "USD": [
                    _q("2025-01-01", "2025-12-31", fy, "10-K"),
                    _q("2025-01-01", "2025-06-30", prior, "10-Q"),
                    _q("2026-01-01", "2026-06-30", 130, "10-Q"),
                    _q("2026-04-01", "2026-06-30", 70, "10-Q"),
                ]
            }
        }

    payload = {
        "cik": 1,
        "facts": {
            "us-gaap": {
                "RevenueFromContractWithCustomerExcludingAssessedTax": _tag(140, 50),
                # Larger FY and prior YTD, smaller TTM (150 + 130 − 70 = 210).
                "Revenues": _tag(150, 70),
            }
        },
    }
    metric = ttm_from_facts(payload, require_quarters=True)
    assert metric is not None
    assert metric.revenue == Decimal("220")


def test_newer_annual_is_not_replaced_by_a_stale_quarter_chain() -> None:
    revenue = [
        _q("2017-01-01", "2017-03-31", 10, "10-Q"),
        _q("2017-04-01", "2017-06-30", 10, "10-Q"),
        _q("2017-07-01", "2017-09-30", 10, "10-Q"),
        _q("2017-10-01", "2017-12-31", 10, "10-K"),
        _q("2025-01-01", "2025-12-31", 90, "10-K"),
    ]
    payload = {"cik": 1, "facts": {"us-gaap": {"Revenues": {"units": {"USD": revenue}}}}}
    assert ttm_from_facts(payload, require_quarters=True) is None
    annual = ttm_from_facts(payload)
    assert annual is not None
    assert annual.as_of == date(2025, 12, 31)


def test_restated_period_uses_latest_filing() -> None:
    payload = _ytd_payload()
    payload["facts"]["us-gaap"]["Revenues"]["units"]["USD"].append(
        {**_q("2026-04-01", "2026-06-30", 75, "10-Q/A"), "filed": "2026-09-01"}
    )
    metric = ttm_from_facts(payload, require_quarters=True)
    assert metric is not None
    assert metric.revenue == Decimal("225")


def test_debt_does_not_double_count_total_and_parts() -> None:
    payload = _ytd_payload()
    gaap = payload["facts"]["us-gaap"]
    gaap["LongTermDebt"] = {"units": {"USD": [_instant("2026-06-30", 25)]}}
    gaap["LongTermDebtNoncurrent"] = {"units": {"USD": [_instant("2026-06-30", 17)]}}
    gaap["LongTermDebtCurrent"] = {"units": {"USD": [_instant("2026-06-30", 8)]}}
    gaap["ShortTermBorrowings"] = {"units": {"USD": [_instant("2026-06-30", 2)]}}
    metric = ttm_from_facts(payload, require_quarters=True)
    assert metric is not None
    assert metric.net_debt == Decimal("22")  # 25 + 2 − cash 5
    del gaap["LongTermDebt"]
    parts = ttm_from_facts(payload, require_quarters=True)
    assert parts is not None
    assert parts.net_debt == Decimal("22")  # 17 + 8 + 2 − 5


def test_debt_ignores_stale_balance_sheet() -> None:
    payload = _ytd_payload()
    payload["facts"]["us-gaap"]["LongTermDebt"] = {
        "units": {"USD": [_instant("2026-03-31", 25)]}
    }
    metric = ttm_from_facts(payload, require_quarters=True)
    assert metric is not None
    assert metric.net_debt is None


def _ytd(start: str, ends: list[tuple[str, int]], form: str = "10-Q") -> list[dict]:
    rows = []
    for end, val in ends:
        rows.append(_q(start, end, val, "10-K" if end.endswith("12-31") else form))
    return rows


def _ytd_payload() -> dict:
    """Calendar-year filer as EDGAR tags it: 3M + YTD flows, FY in the 10-K, no Q4 span."""
    revenue = [
        _q("2025-01-01", "2025-03-31", 20, "10-Q"),
        _q("2025-04-01", "2025-06-30", 30, "10-Q"),
        _q("2025-07-01", "2025-09-30", 40, "10-Q"),
        *_ytd("2025-01-01", [("2025-06-30", 50), ("2025-09-30", 90), ("2025-12-31", 140)]),
        _q("2026-01-01", "2026-03-31", 60, "10-Q"),
        _q("2026-04-01", "2026-06-30", 70, "10-Q"),
        *_ytd("2026-01-01", [("2026-06-30", 130)]),
    ]
    ebit = [
        _q("2025-01-01", "2025-03-31", 10, "10-Q"),
        _q("2025-04-01", "2025-06-30", 10, "10-Q"),
        _q("2025-07-01", "2025-09-30", 10, "10-Q"),
        *_ytd("2025-01-01", [("2025-09-30", 30), ("2025-12-31", 40)]),
        _q("2026-01-01", "2026-03-31", 10, "10-Q"),
        _q("2026-04-01", "2026-06-30", 10, "10-Q"),
    ]
    da = [
        *_ytd("2025-01-01", [("2025-03-31", 1), ("2025-06-30", 2), ("2025-09-30", 3),
                             ("2025-12-31", 4)]),
        *_ytd("2026-01-01", [("2026-03-31", 1), ("2026-06-30", 2)]),
    ]
    cfo = [
        *_ytd("2025-01-01", [("2025-03-31", 5), ("2025-06-30", 12), ("2025-09-30", 20),
                             ("2025-12-31", 30)]),
        *_ytd("2026-01-01", [("2026-03-31", 9), ("2026-06-30", 20)]),
    ]
    capex = [
        *_ytd("2025-01-01", [("2025-03-31", 1), ("2025-06-30", 2), ("2025-09-30", 3),
                             ("2025-12-31", 4)]),
        *_ytd("2026-01-01", [("2026-03-31", 2), ("2026-06-30", 4)]),
    ]
    instants = ["2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31", "2026-03-31",
                "2026-06-30"]
    return {
        "cik": 1769628,
        "facts": {
            "us-gaap": {
                "Revenues": {"units": {"USD": revenue}},
                "OperatingIncomeLoss": {"units": {"USD": ebit}},
                "DepreciationAndAmortization": {"units": {"USD": da}},
                "NetCashProvidedByUsedInOperatingActivities": {"units": {"USD": cfo}},
                "PaymentsToAcquirePropertyPlantAndEquipment": {"units": {"USD": capex}},
                "CashAndCashEquivalentsAtCarryingValue": {
                    "units": {"USD": [_instant(end, 5) for end in instants]}
                },
            },
            "dei": {
                "EntityCommonStockSharesOutstanding": {
                    "units": {"shares": [_instant(end, 100) for end in instants]}
                }
            },
        },
    }


def test_debt_reads_lease_inclusive_tags() -> None:
    payload = _ytd_payload()
    gaap = payload["facts"]["us-gaap"]
    gaap["LongTermDebtAndCapitalLeaseObligations"] = {
        "units": {"USD": [_instant("2026-06-30", 17)]}
    }
    gaap["LongTermDebtAndCapitalLeaseObligationsCurrent"] = {
        "units": {"USD": [_instant("2026-06-30", 3)]}
    }
    metric = ttm_from_facts(payload, require_quarters=True)
    assert metric is not None
    assert metric.net_debt == Decimal("15")


def test_balance_sheet_without_debt_lines_is_debt_free() -> None:
    payload = _ytd_payload()
    payload["facts"]["us-gaap"]["Liabilities"] = {"units": {"USD": [_instant("2026-06-30", 40)]}}
    metric = ttm_from_facts(payload, require_quarters=True)
    assert metric is not None
    assert metric.net_debt == Decimal("-5")


def test_capex_survives_a_tag_switch_in_the_10k() -> None:
    payload = _ytd_payload()
    gaap = payload["facts"]["us-gaap"]
    rows = gaap["PaymentsToAcquirePropertyPlantAndEquipment"]["units"]["USD"]
    fy = [item for item in rows if item["end"] == "2025-12-31"]
    gaap["PaymentsToAcquirePropertyPlantAndEquipment"]["units"]["USD"] = [
        item for item in rows if item["end"] != "2025-12-31"
    ]
    gaap["PaymentsToAcquireProductiveAssets"] = {"units": {"USD": fy}}
    metric = ttm_from_facts(payload, require_quarters=True)
    assert metric is not None
    assert metric.capex == Decimal("6")


def test_stale_combined_da_falls_back_to_depreciation() -> None:
    payload = _ytd_payload()
    gaap = payload["facts"]["us-gaap"]
    gaap["Depreciation"] = gaap.pop("DepreciationAndAmortization")
    gaap["DepreciationDepletionAndAmortization"] = {
        "units": {"USD": [_q("2019-01-01", "2019-12-31", 99, "10-K")]}
    }
    metric = ttm_from_facts(payload, require_quarters=True)
    assert metric is not None
    assert metric.ebitda == Decimal("44")


def test_debt_that_moved_to_custom_tags_stays_unknown() -> None:
    payload = _ytd_payload()
    gaap = payload["facts"]["us-gaap"]
    gaap["Liabilities"] = {"units": {"USD": [_instant("2026-06-30", 40)]}}
    gaap["LongTermDebt"] = {"units": {"USD": [_instant("2026-03-31", 25)]}}
    metric = ttm_from_facts(payload, require_quarters=True)
    assert metric is not None
    assert metric.net_debt is None


def test_ttm_stores_ebit_and_interest_expense() -> None:
    payload = _ytd_payload()
    payload["facts"]["us-gaap"]["InterestExpense"] = {
        "units": {
            "USD": [
                *_ytd("2025-01-01", [("2025-03-31", 2), ("2025-06-30", 4), ("2025-09-30", 6),
                                     ("2025-12-31", 9)]),
                *_ytd("2026-01-01", [("2026-03-31", 4), ("2026-06-30", 9)]),
            ]
        }
    }
    metric = ttm_from_facts(payload, require_quarters=True)
    assert metric is not None
    assert metric.ebit == Decimal("40")
    assert metric.interest_expense == Decimal("14")  # 5 + 4 + 3 + 2


def test_profile_from_submissions_reads_sic() -> None:
    from ingest.sec.parse import profile_from_submissions

    profile = profile_from_submissions(
        {"cik": "0001769628", "sic": "7372", "sicDescription": "Services-Prepackaged Software"}
    )
    assert profile.cik == "0001769628"
    assert profile.sic == 7372
    assert profile.sic_description == "Services-Prepackaged Software"
    blank = profile_from_submissions({"cik": 1, "sic": "", "sicDescription": ""})
    assert blank.sic is None and blank.sic_description is None


def _with_balances(rows: dict[str, list[dict[str, object]]]) -> dict[str, object]:
    payload = _ytd_payload()
    gaap = payload["facts"]["us-gaap"]
    gaap["Liabilities"] = {"units": {"USD": [_instant("2026-06-30", 400)]}}
    for concept, items in rows.items():
        gaap[concept] = {"units": {"USD": items}}
    return payload


def _net_debt(rows: dict[str, list[dict[str, object]]]) -> Decimal | None:
    metric = ttm_from_facts(_with_balances(rows), require_quarters=True)
    assert metric is not None
    return metric.net_debt


def test_debt_reads_notes_and_loans_and_all_current_debt() -> None:
    day = "2026-06-30"
    # ORCL: notes and loans plus current notes, cash 5.
    notes = {
        "LongTermNotesAndLoans": [_instant(day, 124)],
        "NotesPayableCurrent": [_instant(day, 9)],
    }
    assert _net_debt(notes) == Decimal("128")
    # DebtCurrent already holds the short-term borrowings and the current portion.
    parts = {
        "LongTermDebtNoncurrent": [_instant(day, 100)],
        "LongTermDebtCurrent": [_instant(day, 4)],
        "ShortTermBorrowings": [_instant(day, 3)],
        "DebtCurrent": [_instant(day, 7)],
    }
    assert _net_debt(parts) == Decimal("102")
    # SR: the same notes under two tags count once.
    twice = {
        "LongTermDebtNoncurrent": [_instant(day, 57)],
        "NotesPayableCurrent": [_instant(day, 19)],
        "ShortTermBorrowings": [_instant(day, 19)],
    }
    assert _net_debt(twice) == Decimal("71")


def test_debt_closed_by_an_explicit_zero_is_debt_free_until_new_debt() -> None:
    closed = {"LongTermDebt": [_instant("2025-12-31", 25), _instant("2026-03-31", 0)]}
    assert _net_debt(closed) == Decimal("-5")
    issued = {**closed, "ProceedsFromIssuanceOfDebt": [_q("2026-04-01", "2026-06-30", 30, "10-Q")]}
    assert _net_debt(issued) is None
    # Another line that was never closed keeps the total unknown.
    open_line = {**closed, "ShortTermBorrowings": [_instant("2025-12-31", 8)]}
    assert _net_debt(open_line) is None


def test_other_debt_tags_count_only_when_unambiguous() -> None:
    day = "2026-06-30"
    assert _net_debt({"UnsecuredLongTermDebt": [_instant(day, 34)]}) == Decimal("29")  # CME
    convertible = {
        "ConvertibleDebtNoncurrent": [_instant(day, 30)],
        "ConvertibleDebtCurrent": [_instant(day, 10)],
    }
    assert _net_debt(convertible) == Decimal("35")
    two = {"SecuredDebt": [_instant(day, 37)], "LineOfCredit": [_instant(day, 4)]}
    assert _net_debt(two) is None  # COLD
    total = {**two, "DebtLongtermAndShorttermCombinedAmount": [_instant(day, 45)]}
    assert _net_debt(total) == Decimal("40")  # RH tags its own total


def test_a_filer_that_pays_interest_is_not_debt_free() -> None:
    million = 1_000_000
    quarters = [("2025-03-31", 3), ("2025-06-30", 6), ("2025-09-30", 9), ("2025-12-31", 12)]
    rows = _ytd("2025-01-01", [(end, value * million) for end, value in quarters]) + _ytd(
        "2026-01-01", [("2026-03-31", 3 * million), ("2026-06-30", 6 * million)]
    )
    assert _net_debt({"InterestExpense": rows}) is None
    # RH: 12M of interest cannot come from 15M of debt, but it can from 200M.
    small = {"SecuredDebt": [_instant("2026-06-30", 15 * million)]}
    large = {"SecuredDebt": [_instant("2026-06-30", 200 * million)]}
    assert _net_debt({"InterestExpense": rows, **small}) is None
    assert _net_debt({"InterestExpense": rows, **large}) == Decimal(200 * million - 5)
    # An explicit zero wins: the interest is from debt repaid within the year.
    repaid = {"LongTermDebt": [_instant("2025-12-31", 25), _instant("2026-03-31", 0)]}
    assert _net_debt({"InterestExpense": rows, **repaid}) == Decimal("-5")
