from datetime import UTC, datetime
from pathlib import Path

from perp_trade_history import cli
from perp_trade_history.config import load_config
from perp_trade_history.storage import DataStore


def _config(tmp_path: Path) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(
        'schema_version = 1\n[storage]\ndata_dir = "history"\n'
        '[venues.gate]\nenabled = true\nsettlements = ["usdt"]\n',
        encoding="utf-8",
    )
    return path


def test_each_collection_invocation_refreshes_history_despite_prior_schedule_state(
    tmp_path, monkeypatch, capsys,
) -> None:
    config_path = _config(tmp_path)
    monkeypatch.setenv("PERP_TRADE_HISTORY_GATE_API_KEY", "read-key")
    monkeypatch.setenv("PERP_TRADE_HISTORY_GATE_API_SECRET", "read-secret")
    store = DataStore(tmp_path / "history")
    legacy = store.root / "state/weekly-rest-ingestion.json"
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_text('{"schema_version": 1, "last_success_due_at": "2099-01-01T00:00:00Z"}')
    calls = []

    class _Result:
        errors = []

        @staticmethod
        def to_dict():
            return {"ok": True, "sources": []}

    class _SyncEngine:
        def __init__(self, config, store):
            pass

        @staticmethod
        def collect(**options):
            calls.append(options)
            return _Result()

    class _UnexpectedArchiveCoordinator:
        def __init__(self, *args, **kwargs):
            raise AssertionError("ordinary refresh must not enter archive ingestion")

    monkeypatch.setattr(cli, "SyncEngine", _SyncEngine)
    monkeypatch.setattr(cli, "BinanceArchiveCoordinator", _UnexpectedArchiveCoordinator)
    for hour in (8, 9):
        end = datetime(2026, 8, 17, hour, tzinfo=UTC)
        assert cli.run([
            "--config", str(config_path), "collect", "--end", end.isoformat(), "--json",
        ]) == 0
    assert [call["end_ms"] for call in calls] == [
        int(datetime(2026, 8, 17, hour, tzinfo=UTC).timestamp() * 1000) for hour in (8, 9)
    ]
    assert all(call["full"] is False for call in calls)
    assert '"ok": true' in capsys.readouterr().out


def test_doctor_reports_active_source_failures_without_a_global_schedule_gate(tmp_path):
    config = load_config(_config(tmp_path), require_credentials=False)
    store = DataStore(config.data_dir)
    for venue, source in [
        ("gate", "usdt_trades"), ("gate", "btc_trades"), ("mexc", "executions"),
    ]:
        store.state.record_failure(venue=venue, source=source, error="request rejected")
    legacy = store.root / "state/weekly-rest-ingestion.json"
    legacy.write_text('{"schema_version": 1, "last_success_at": "2099-01-01T00:00:00Z"}')

    payload = cli._doctor(config)

    assert payload["ok"] is False
    assert [(row["venue"], row["source"]) for row in payload["source_failures"]] == [
        ("gate", "usdt_trades"),
    ]
    assert payload["inactive_source_failure_count"] == 2
    assert "weekly_schedule" not in payload


def test_doctor_uses_retained_source_success_for_freshness(tmp_path, capsys):
    config = load_config(_config(tmp_path), require_credentials=False)
    store = DataStore(config.data_dir)
    store.state.record_success(
        venue="gate", source="usdt_trades", requested_start_ms=1, covered_through_ms=2,
        oldest_ms=1, newest_ms=2, records=2, backfill_complete=True,
    )

    payload = cli._doctor(config)
    cli._emit(payload, as_json=False)

    assert payload["ok"] is True
    assert payload["latest_source_success_at"]
    output = capsys.readouterr().out
    assert "schedule managed by installation" in output
    assert payload["latest_source_success_at"] in output
