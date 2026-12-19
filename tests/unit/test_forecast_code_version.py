"""Forecast reuse must track both the algorithm package and CLI candidate/configuration choices."""
from scripts import forecast


def test_version_is_stable_for_unchanged_sources():
    assert forecast.code_version() == forecast.code_version()


def test_changing_cli_invalidates_the_forecast_version(monkeypatch, tmp_path):
    script = tmp_path / "forecast.py"
    monkeypatch.setattr(forecast, "__file__", str(script))
    script.write_text('MODELS = ["SN"]\n')
    previous = forecast.code_version()
    script.write_text('MODELS = ["SN", "SD"]\n')
    assert forecast.code_version() != previous
