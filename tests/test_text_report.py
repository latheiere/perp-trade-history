import json
from decimal import Decimal

import pytest

from perp_trade_history.config import load_config
from perp_trade_history.models import row_for
from perp_trade_history.storage import DataStore
from perp_trade_history.sync import run_conversion_pass
from perp_trade_history.text_report import build_parser, main, render_text_report


def test_text_report_selects_views_independently_of_verbose_output() -> None:
    parser = build_parser()
    assert parser.parse_args([]).view == "symbol"
    for view in ("venue", "symbol", "contract"):
        assert parser.parse_args(["--view", view]).view == view
        args = parser.parse_args(["--view", view, "--verbose"])
        assert args.view == view
        assert args.verbose is True
    assert parser.parse_args(["--compact"]).view == "venue"
    assert parser.parse_args(["--verbose"]).view == "symbol"
    assert parser.parse_args([]).verbose is False
    assert "--verbose" in parser.format_help()
    assert not any(flag in parser.format_help() for flag in ("--compact", "--secrets"))


def test_extra_columns_can_override_the_wrapper_default() -> None:
    parser = build_parser()
    assert parser.parse_args([]).extra_columns is True
    assert parser.parse_args(["--no-extra-columns"]).extra_columns is False
    assert parser.parse_args(["--no-extra-columns", "--extra-columns"]).extra_columns is True


def test_text_report_sorts_detail_rows_by_total_descending() -> None:
    rows = [
        {
            "venue": "gate",
            "symbol": "ASSET_A_USDT",
            "event_type": "realized_pnl",
            "currency": "USDT",
            "amount": "1",
            "events": 1,
            "coverage_status": "complete",
        },
        {
            "venue": "mexc",
            "symbol": "ASSET_B_USDT",
            "event_type": "realized_pnl",
            "currency": "USDT",
            "amount": "3.456",
            "events": 1,
            "coverage_status": "complete",
        },
    ]

    report = render_text_report(rows, venues={"gate", "mexc"}, period="none")

    assert report.index("ASSET_B") < report.index("ASSET_A")
    assert "ASSET_B_USDT" not in report
    assert "CURRENCY" not in report
    assert "3.46" in report
    assert "0.00" not in report


def test_venue_view_groups_contract_quotes_by_base_symbol_within_each_venue() -> None:
    rows = [
        {
            "venue": "binance",
            "symbol": "ASSETUSDT",
            "event_type": "realized_pnl",
            "currency": "USDT",
            "amount": "2",
            "events": 1,
            "coverage_status": "complete",
        },
        {
            "venue": "binance",
            "symbol": "ASSETBUSD",
            "event_type": "commission",
            "currency": "USDT",
            "amount": "-0.5",
            "events": 1,
            "coverage_status": "complete",
        },
    ]

    report = render_text_report(rows, venues={"binance"}, period="none", view="venue")

    assert report.count("ASSET") == 1
    assert "TOTAL (USDT)" in report
    assert "1.50" in report


def test_contract_view_preserves_contract_symbols_and_currency_column() -> None:
    rows = [
        {
            "venue": "binance",
            "symbol": "ASSETUSDT",
            "event_type": "realized_pnl",
            "currency": "USDT",
            "amount": "2",
            "events": 1,
            "coverage_status": "complete",
        },
        {
            "venue": "binance",
            "symbol": "ASSETBUSD",
            "event_type": "commission",
            "currency": "USDT",
            "amount": "-0.5",
            "events": 1,
            "coverage_status": "complete",
        },
    ]

    report = render_text_report(
        rows,
        venues={"binance"},
        period="none",
        view="contract",
    )

    assert "CURRENCY" in report
    assert "ASSETUSDT" in report
    assert "ASSETBUSD" in report


def test_text_report_prints_other_breakdown_by_subtype() -> None:
    rows = [
        {
            "venue": "binance",
            "symbol": "(account)",
            "event_type": "other",
            "currency": "USDC",
            "amount": "78.64169571",
            "events": 168,
            "coverage_status": "complete",
            "other_event_breakdown": (
                '[{"event_subtype":"BFUSD_REWARD","events":168,"amount":"78.64169571"}]'
            ),
        }
    ]
    report = render_text_report(rows, venues={"binance"}, period="none")
    assert "OTHER breakdown by original subtype" in report
    assert "BFUSD_REWARD" in report
    assert "78.64" in report


def _report_table(report):
    header, rows = _report_table_rows(report)
    return header, rows[0]


def _report_table_rows(report):
    lines = report.splitlines()
    header_index = next(i for i, line in enumerate(lines) if line.startswith("PERIOD"))
    data_start = header_index + 2
    data_end = lines.index("", data_start) if "" in lines[data_start:] else len(lines)
    return lines[header_index].split(), [line.split() for line in lines[data_start:data_end]]


def test_symbol_view_combines_same_base_names_across_venues_within_each_period():
    first, second = "2026-01-01T00:00:00Z", "2026-02-01T00:00:00Z"
    rows = [
        {"period_start": bucket, "venue": venue, "symbol": symbol, "event_type": event_type,
         "amount": amount, "events": events, "coverage_status": coverage}
        for bucket, venue, symbol, event_type, amount, events, coverage in (
            (first, "venue_a", "ASSET_A_USDT", "realized_pnl", "9", 2, "complete"),
            (first, "venue_b", "ASSET_AUSDC", "commission", "-1", 1, "incomplete"),
            (first, "venue_b", "1000ASSET_A_USDT", "funding", "2", 1, "complete"),
            (second, "venue_b", "ASSET_AUSDC", "funding", "3", 1, "complete"),
        )
    ]
    report = render_text_report(
        rows, venues={"venue_a", "venue_b", "venue_c"}, period="month", view="symbol",
        trade_counts={
            (first, "venue_a", "ASSET_A_USDT"): 2,
            (first, "venue_b", "ASSET_AUSDC"): 3,
            (first, "venue_a", "1000ASSET_A_USDT"): 1,
        },
        extra_columns=False, verbose=True,
    )
    header, table_rows = _report_table_rows(report)
    assert "VENUE" not in header
    assert all(venue not in report for venue in ("venue_a", "venue_b", "venue_c"))
    assert "1 of 3 selected venues" in report
    assert "Total (USDT): 13.00" in report
    by_key = {(row[0], row[1]): dict(zip(header, row, strict=True)) for row in table_rows}
    assert set(by_key) == {(first, "ASSET_A"), (first, "1000ASSET_A"), (second, "ASSET_A")}
    combined = by_key[first, "ASSET_A"]
    assert combined["REALIZED"] == "9.00"
    assert combined["COMMISSION"] == "-1.00"
    assert combined["TOTAL"] == "8.00"
    assert combined["TRADES"] == "5"
    assert combined["EVENTS"] == "3"
    assert combined["COVERAGE"] == "incomplete"
    assert by_key[first, "1000ASSET_A"]["COVERAGE"] == "unknown"
    assert by_key[second, "ASSET_A"]["COVERAGE"] == "complete"


def test_symbol_view_keeps_unattributed_cashflows_separate_from_contracts():
    rows = [
        {"venue": venue, "symbol": symbol, "event_type": "funding", "amount": "1", "events": 1}
        for venue, symbol in (("venue_a", ""), ("venue_b", "(account)"), ("venue_b", "ASSET_USDT"))
    ]
    report = render_text_report(rows, venues={"venue_a", "venue_b"}, period="none", view="symbol")
    header, table_rows = _report_table_rows(report)
    assert {row[header.index("SYMBOL")]: row[header.index("TOTAL")] for row in table_rows} == {
        "(account)": "2.00",
        "ASSET": "1.00",
    }


def test_trade_count_sits_between_total_and_events_and_is_not_repeated_per_component():
    rows = [
        {"venue": "binance", "symbol": symbol, "currency": "USDT",
         "event_type": component, "amount": "1", "events": 1}
        for symbol in ("ASSETUSDT", "ASSETBUSD")
        for component in ("realized_pnl", "funding", "commission")
    ]
    report = render_text_report(
        rows, venues={"binance"}, period="none",
        trade_counts={("all", "binance", "ASSETUSDT"): 2, ("all", "binance", "ASSETBUSD"): 3},
    )
    header, row = _report_table(report)
    assert header[header.index("TOTAL") + 1:header.index("EVENTS") + 1] == ["TRADES", "EVENTS"]
    assert row[header.index("TRADES")] == "5"
    assert row[header.index("EVENTS")] == "6"
    assert row[header.index("TOTAL")] == "6.00"


def test_hiding_extra_columns_keeps_total_and_event_count():
    rows = [
        {"venue": "venue", "symbol": "ASSET_USDT", "currency": "USDT",
         "event_type": component, "amount": "1", "events": 1}
        for component in ("realized_pnl", "reward", "settlement", "rebate", "bonus",
                          "premium", "insurance", "other")
    ]
    for view in ("venue", "symbol", "contract"):
        report = render_text_report(
            rows, venues={"venue"}, period="none", extra_columns=False, view=view,
            trade_counts={("all", "venue", "ASSET_USDT"): 2},
        )
        header, row = _report_table(report)
        assert not set(header) & {"REWARD", "SETTLEMENT", "REBATE", "BONUS", "PREMIUM",
                                  "INSURANCE", "OTHER"}
        assert row[header.index("TOTAL")] == "8.00"
        assert row[header.index("EVENTS")] == "8"
        assert row[header.index("TRADES")] == "2"
    header, _ = _report_table(render_text_report(rows, venues={"venue"}, period="none"))
    assert header[header.index("REWARD"):header.index("OTHER") + 1] == [
        "REWARD", "SETTLEMENT", "REBATE", "BONUS", "PREMIUM", "INSURANCE", "OTHER",
    ]


def test_trade_without_cashflow_still_appears_in_report():
    report = render_text_report(
        [], venues={"venue"}, period="none",
        trade_counts={("all", "venue", "ASSET_USDT"): 1},
    )
    header, row = _report_table(report)
    assert row[header.index("TOTAL")] == "0"
    assert row[header.index("EVENTS")] == "0"
    assert row[header.index("TRADES")] == "1"


@pytest.mark.parametrize("option", ["top", "gains", "losses"])
def test_ranking_options_require_positive_integer_limits_and_are_exclusive(option):
    parser = build_parser()
    assert getattr(parser.parse_args([f"--{option}", "3"]), option) == 3
    for invalid in ("0", "-1", "1.5", "many"):
        with pytest.raises(SystemExit) as error:
            parser.parse_args([f"--{option}", invalid])
        assert error.value.code == 2
    for other in {"top", "gains", "losses"} - {option}:
        with pytest.raises(SystemExit) as error:
            parser.parse_args([f"--{option}", "3", f"--{other}", "2"])
        assert error.value.code == 2


def _ranked_cashflows():
    return [
        {"venue": "venue", "symbol": symbol, "event_type": "realized_pnl",
         "amount": amount, "events": 1}
        for symbol, amount in (
            ("ASSET_A_USDT", "10"), ("ASSET_B_USDT", "-30"),
            ("ASSET_C_USDT", "20"), ("ASSET_D_USDT", "-5"),
            ("ASSET_E_USDT", "0"),
        )
    ]


def test_default_view_ranks_combined_base_symbols_across_selected_venues():
    rows = [
        {"venue": venue, "symbol": symbol, "event_type": "realized_pnl",
         "amount": amount, "events": 1}
        for venue, symbol, amount in (
            ("venue_a", "ASSET_A_USDT", "4"), ("venue_b", "ASSET_A_USDC", "5"),
            ("venue_a", "ASSET_B_USDT", "8"),
        )
    ]
    report = render_text_report(rows, venues={"venue_a", "venue_b"}, period="none", top=1)
    header, row = _report_table(report)
    assert "VENUE" not in header
    assert row[header.index("SYMBOL")] == "ASSET_A"
    assert row[header.index("TOTAL")] == "9.00"
    assert "Total (USDT): 9.00" in report


@pytest.mark.parametrize("view", ["venue", "symbol", "contract"])
@pytest.mark.parametrize(("option", "expected", "total"), [
    ("top", ["ASSET_C", "ASSET_B"], "-10.00"),
    ("gains", ["ASSET_C", "ASSET_A"], "30.00"),
    ("losses", ["ASSET_D", "ASSET_B"], "-35.00"),
])
def test_ranking_selects_grouped_rows_and_totals_only_displayed_rows(view, option, expected, total):
    report = render_text_report(
        _ranked_cashflows(), venues={"venue"}, period="none", view=view, **{option: 2},
    )
    header, rows = _report_table_rows(report)
    suffix = "_USDT" if view == "contract" else ""
    assert [row[header.index("SYMBOL")] for row in rows] == [x + suffix for x in expected]
    summary = report.split("\n\n")[-1]
    assert total in summary
    assert "No matching cashflows or trades" not in report


def test_ranking_uses_combined_unrounded_totals_including_hidden_components():
    rows = [
        {"venue": venue, "symbol": symbol, "event_type": component,
         "amount": amount, "events": 1}
        for venue, symbol, component, amount in (
            ("venue_a", "ASSET_A_USDT", "realized_pnl", "100"),
            ("venue_b", "ASSET_A_USDC", "commission", "-99"),
            ("venue_a", "ASSET_B_USDT", "realized_pnl", "2"),
            ("venue_a", "ASSET_C_USDT", "realized_pnl", "1"),
            ("venue_a", "ASSET_C_USDT", "reward", "1.001"),
        )
    ]
    report = render_text_report(
        rows, venues={"venue_a", "venue_b"}, period="none", view="symbol",
        extra_columns=False, top=1,
        trade_counts={("all", "venue_b", "ASSET_C_USDC"): 2},
    )
    header, row = _report_table(report)
    assert row[header.index("SYMBOL")] == "ASSET_C"
    assert row[header.index("TOTAL")] == "2.00"
    assert row[header.index("TRADES")] == "2"
    assert "Total (USDT): 2.00" in report
    assert "REWARD" not in header


def test_ranked_rows_use_one_limit_across_periods_and_deterministic_ties():
    first, second = "2026-01-01T00:00:00Z", "2026-02-01T00:00:00Z"
    rows = [
        {"period_start": bucket, "venue": "venue", "symbol": symbol,
         "event_type": "realized_pnl", "amount": amount, "events": 1}
        for bucket, symbol, amount in (
            (second, "ASSET_B_USDT", "-10"), (first, "ASSET_B_USDT", "10"),
            (first, "ASSET_A_USDT", "-10"), (second, "ASSET_A_USDT", "5"),
        )
    ]
    forward = render_text_report(rows, venues={"venue"}, period="month", top=2)
    backward = render_text_report(rows[::-1], venues={"venue"}, period="month", top=2)
    assert forward == backward
    header, selected = _report_table_rows(forward)
    assert [(r[0], r[header.index("SYMBOL")]) for r in selected] == [
        (first, "ASSET_B"), (first, "ASSET_A"),
    ]


@pytest.mark.parametrize("view", ["venue", "symbol", "contract"])
@pytest.mark.parametrize(("options", "expected"), [
    ({}, ["12", "9", "0", "-5", "-20", "-40", "-60"]),
    ({"top": 4}, ["12", "-20", "-40", "-60"]),
    ({"gains": 4}, ["12", "9"]),
    ({"losses": 3}, ["-20", "-40", "-60"]),
])
def test_every_view_and_filter_displays_signed_totals_in_descending_order(view, options, expected):
    rows = [
        {"venue": "venue", "symbol": f"ASSET_{index}_USDT", "event_type": "realized_pnl",
         "amount": amount, "events": 1}
        for index, amount in enumerate(("9", "-60", "12", "-40", "-20", "-5", "0"))
    ]
    report = render_text_report(rows, venues={"venue"}, period="none", view=view, **options)
    header, selected = _report_table_rows(report)
    assert [Decimal(row[header.index("TOTAL")]) for row in selected] == list(map(Decimal, expected))


@pytest.mark.parametrize(("option", "expected_count"), [("top", 6), ("gains", 2), ("losses", 2)])
def test_large_limits_return_available_rows_and_sign_filters_exclude_zero(option, expected_count):
    report = render_text_report(
        _ranked_cashflows(), venues={"venue"}, period="none", **{option: 100},
        trade_counts={("all", "venue", "ASSET_F_USDT"): 1},
    )
    _, rows = _report_table_rows(report)
    assert len(rows) == expected_count


@pytest.mark.parametrize("option", ["gains", "losses"])
def test_sign_filters_explain_empty_rankings_without_claiming_history_is_absent(option):
    rows = [{"venue": "venue", "symbol": "ASSET_USDT", "event_type": "funding",
             "amount": "0", "events": 1}]
    report = render_text_report(rows, venues={"venue"}, period="none", verbose=True, **{option: 3})
    assert "No grouped rows match the requested ranking." in report
    assert "No matching cashflows or trades are stored." not in report


def test_ranked_other_breakdown_excludes_omitted_grouped_rows():
    rows = [
        {"venue": "venue", "symbol": f"ASSET_{suffix}_USDT", "event_type": "other",
         "amount": amount, "events": 1,
         "other_event_breakdown": json.dumps([
             {"event_subtype": f"subtype_{suffix}", "amount": amount, "events": 1},
         ])}
        for suffix, amount in (("A", "10"), ("B", "2"))
    ]
    report = render_text_report(rows, venues={"venue"}, period="none", top=1)
    assert "subtype_A" in report
    assert "subtype_B" not in report


@pytest.mark.parametrize("verbose", [False, True])
@pytest.mark.parametrize("option", ["top", "gains", "losses"])
def test_report_command_applies_row_limit_to_retained_cashflows(
    tmp_path, monkeypatch, capsys, option, verbose,
):
    monkeypatch.delenv("PERP_TRADE_HISTORY_DATA_DIR", raising=False)
    config = tmp_path / "config.toml"
    config.write_text('schema_version = 1\n[storage]\ndata_dir = "history"\n'
                      '[venues.gate]\nenabled = true\nsettlements = ["usdt"]\n')
    store = DataStore(tmp_path / "history")
    store.upsert("cashflows", [
        row_for(
            "cashflows", record_id=f"flow-{index}", venue="gate", account_id="primary",
            market_type="perpetual", symbol=row["symbol"], event_type=row["event_type"],
            amount=row["amount"], currency="USDT", reporting_role="primary",
            event_time_ms="1767312000000", event_time="2026-01-02T00:00:00.000Z",
        )
        for index, row in enumerate(_ranked_cashflows())
    ])
    run_conversion_pass(load_config(config, require_credentials=False), store)
    main(["--config", str(config), f"--{option}", "2", *(["--verbose"] if verbose else [])])
    output = capsys.readouterr().out
    assert output.startswith("Report settings\n" if verbose else "PERIOD")
    header, rows = _report_table_rows(output)
    assert "VENUE" not in header
    assert len(rows) == 2
    expected = {
        "top": ["ASSET_C", "ASSET_B"],
        "gains": ["ASSET_C", "ASSET_A"],
        "losses": ["ASSET_D", "ASSET_B"],
    }
    assert [row[header.index("SYMBOL")] for row in rows] == expected[option]


@pytest.mark.parametrize("view", ["venue", "symbol", "contract"])
@pytest.mark.parametrize("options", [{}, {"top": 2}, {"gains": 2}, {"losses": 2}])
def test_explanations_are_opt_in_and_separate_from_data_for_every_view_and_filter(view, options):
    settings = dict(venues={"venue", "missing"}, period="none", view=view, extra_columns=False)
    plain = render_text_report(_ranked_cashflows(), **settings, **options)
    verbose = render_text_report(_ranked_cashflows(), **settings, **options, verbose=True)

    assert plain.startswith("PERIOD")
    for text in ("Report settings", "Notes", "TRADES counts", "COVERAGE describes",
                 "TOTAL includes", "No matching cashflows", "displayed rows only"):
        assert text not in plain
    assert verbose.startswith("Report settings\nSETTING")
    assert "Currency" in verbose and "Conversion" in verbose
    assert "\n\nNotes\n- " in verbose
    assert "TOTAL includes hidden amount columns." in verbose
    assert "No matching cashflows or trades:" in verbose
    assert _report_table_rows(plain) == _report_table_rows(verbose)
    assert verbose.index("Notes") > verbose.index("TOTAL (USDT)" if view != "symbol"
                                                   else "Total (USDT)")
    if options:
        assert "include displayed rows only" in verbose


@pytest.mark.parametrize("options", [{}, {"gains": 2}, {"losses": 2}])
def test_empty_reports_use_one_concise_status_without_explanations(options):
    assert render_text_report([], venues={"venue"}, period="none", **options) == "No matching rows."
