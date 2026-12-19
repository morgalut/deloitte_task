"""Startup policy: reuse offline data, stop on failures, and prepare the correct forecast."""
import subprocess
from unittest.mock import MagicMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy.exc import ArgumentError, OperationalError

from scripts import setup


@pytest.fixture
def startup(monkeypatch):
    engine = MagicMock()
    lock = engine.connect.return_value.execution_options.return_value.__enter__.return_value
    repo = Mock()
    repo.current_snapshot_id.return_value = uuid4()
    repo.latest_forecast.return_value = {"code_version": "models-current"}
    run = Mock()
    monkeypatch.setattr(setup, "PostgresAnalyticsRepository", Mock(return_value=repo))
    monkeypatch.setattr(setup, "stage", run)
    monkeypatch.setattr(setup, "code_version", lambda: "models-current")
    return engine, lock, repo, run


def commands(run):
    return [call.args[1] for call in run.call_args_list]


def test_existing_data_starts_without_downloading_or_refitting(startup):
    engine, _, _, run = startup
    setup.prepare(engine)
    assert commands(run) == [["-m", "alembic", "upgrade", "head"]]


def test_empty_database_ingests_before_forecasting(startup):
    engine, _, repo, run = startup
    snapshot = uuid4()
    repo.current_snapshot_id.side_effect = [None, snapshot]
    repo.latest_forecast.side_effect = [None, {"code_version": "models-current"}]
    setup.prepare(engine, year=2024)
    assert commands(run) == [
        ["-m", "alembic", "upgrade", "head"],
        ["-m", "scripts.ingest", "--year", "2024"],
        ["-m", "scripts.forecast"],
    ]
    assert all(call.args[0] == snapshot for call in repo.latest_forecast.call_args_list)


def test_refresh_checks_forecast_for_the_new_snapshot(startup):
    engine, _, repo, run = startup
    old, new = uuid4(), uuid4()
    repo.current_snapshot_id.side_effect = [old, new]
    repo.latest_forecast.side_effect = [None, {"code_version": "models-current"}]
    setup.prepare(engine, refresh=True)
    assert commands(run)[1] == ["-m", "scripts.ingest", "--year", "2025", "--refresh"]
    assert all(call.args[0] == new for call in repo.latest_forecast.call_args_list)


def test_ingest_flag_reprocesses_without_forcing_downloads(startup):
    engine, _, _, run = startup
    setup.prepare(engine, ingest=True)
    assert commands(run)[1] == ["-m", "scripts.ingest", "--year", "2025"]


def test_model_code_change_rebuilds_forecast_without_downloading(startup):
    engine, _, repo, run = startup
    repo.latest_forecast.side_effect = [{"code_version": "models-old"}, {"code_version": "models-current"}]
    setup.prepare(engine)
    assert commands(run) == [["-m", "alembic", "upgrade", "head"], ["-m", "scripts.forecast"]]


@pytest.mark.parametrize("failure_stage", ["alembic", "scripts.ingest", "scripts.forecast"])
def test_stage_failure_stops_setup_and_releases_lock(startup, failure_stage):
    engine, lock, repo, run = startup
    repo.current_snapshot_id.side_effect = [None, uuid4()]
    repo.latest_forecast.return_value = None

    def fail(label, args):
        if args[1] == failure_stage:
            raise subprocess.CalledProcessError(1, args)

    run.side_effect = fail
    with pytest.raises(subprocess.CalledProcessError):
        setup.prepare(engine)
    assert commands(run)[-1][1] == failure_stage
    assert "pg_advisory_unlock" in str(lock.execute.call_args.args[0])


def test_missing_snapshot_after_ingest_blocks_startup(startup):
    engine, _, repo, run = startup
    repo.current_snapshot_id.return_value = None
    with pytest.raises(RuntimeError, match="without publishing a current snapshot"):
        setup.prepare(engine)
    assert len(commands(run)) == 2
    repo.latest_forecast.assert_not_called()


@pytest.mark.parametrize("published", [None, {"code_version": "models-old"}])
def test_unsuccessful_forecast_publication_blocks_startup(startup, published):
    engine, _, repo, _ = startup
    repo.latest_forecast.side_effect = [None, published]
    with pytest.raises(RuntimeError, match="without publishing a forecast"):
        setup.prepare(engine)


def test_statistics_only_setup_does_not_require_forecast(startup):
    engine, _, repo, run = startup
    setup.prepare(engine, skip_forecast=True)
    repo.latest_forecast.assert_not_called()
    assert commands(run) == [["-m", "alembic", "upgrade", "head"]]


def test_database_connection_error_returns_failure_and_disposes_engine(monkeypatch, capsys):
    engine = Mock()
    monkeypatch.setattr(setup.sys, "argv", ["setup"])
    monkeypatch.setattr(setup, "create_engine", Mock(return_value=engine))
    monkeypatch.setattr(setup, "prepare", Mock(side_effect=OperationalError("connect", None, Exception("offline"))))
    assert setup.main() == 1
    engine.dispose.assert_called_once()
    error = capsys.readouterr().err
    assert "database preparation is incomplete" in error
    assert "Traceback" not in error


def test_invalid_database_url_returns_failure_before_engine_exists(monkeypatch, capsys):
    monkeypatch.setattr(setup.sys, "argv", ["setup"])
    monkeypatch.setattr(setup, "create_engine", Mock(side_effect=ArgumentError("Invalid database URL")))
    assert setup.main() == 1
    assert "Invalid database URL" in capsys.readouterr().err


def test_setup_and_forecast_publishing_use_different_locks():
    """Setup holds its lock while the forecast script publishes, so sharing one would never finish."""
    from airport_intel.infrastructure.database.forecast_store import PUBLISH_LOCK

    assert PUBLISH_LOCK not in (setup.SETUP_LOCK, 712001)
