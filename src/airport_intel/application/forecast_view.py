"""The published passenger forecast of one airport (design 7.3/7.4). Reads a stored forecast; never fits a model.

Forecasts are produced offline by scripts/forecast.py, which backtests the candidate models, chooses a champion
and writes forecast.run/point/backtest. This view only formats the newest published run of the snapshot.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import UUID

from airport_intel.application.periods import month_label, month_name, percent, period_label
from airport_intel.application.ports import AnalyticsRepository
from airport_intel.application.results import dedupe, metric, name
from airport_intel.domain.answer import ChartSpec, Column, ScopeView, Section, Table, ToolResult
from airport_intel.domain.contracts import MetricValue
from airport_intel.domain.errors import PeriodNotCovered, UnknownAirport
from airport_intel.domain.metrics import count

MEASURE = "enplaned_passengers"
ACTIVITY = "enplaned"
BASELINE = "SN"
HISTORY_MONTHS = 24
MAX_HORIZON = 12
MODEL_NAMES = {
    "SN": "Seasonal naive (same month last year)",
    "SD": "Seasonal drift (last year x recent growth)",
    "SD_FIXED": "Seasonal drift, fixed taper",
    "RCSN": "Calendar-adjusted seasonal naive with damped growth",
    "STL_ETS": "Seasonal decomposition + damped trend (STL + ETS)",
    "MEDIAN": "Median of the models",
}
NO_FORECAST = ("No published passenger forecast exists for {code} in the current data snapshot. "
               "Forecasts are prepared offline, not while answering: run `uv run python scripts/forecast.py` "
               "to backtest the models and publish one.")
NO_HISTORY = ("A passenger forecast cannot be made for {name}. It needs several years of monthly passenger counts, "
              "and the loaded data has none for this airport; in this app only San Francisco (SFO) has them. Asking "
              "about passenger demand at {code} shows the FAA's yearly growth forecast where one is available.")
LIMITATIONS = [
    "This forecasts passengers who were actually served (enplaned) at the airport, not demand: trips that "
    "could not be made because of capacity, fares or schedules are not in the data.",
    "DataSF revises past months; the backtest was run on today's revised history, so its accuracy is "
    "retrospective, not what a forecaster would have achieved at the time.",
    "The champion was selected on the same past months that measure its accuracy, so the accuracy shown is "
    "likely somewhat optimistic for future months.",
    "Only passengers are forecast. Flights, seats, load factors and terminal or runway capacity are not.",
    "Events that are not in the history (new routes, strikes, economic shocks) are not anticipated.",
]


def _month(d: date | str) -> date:
    return d if isinstance(d, date) else date.fromisoformat(str(d)[:10])


def _add_months(d: date, n: int) -> date:
    i = d.year * 12 + d.month - 1 + n
    return date(i // 12, i % 12 + 1, 1)


def _dec(x: float | int | None, places: int = 6) -> Decimal | None:
    return None if x is None else Decimal(str(round(float(x), places)))


def _forecast_metric(metric_id: str, value: float | None, unit: str, caveats: list[str]) -> MetricValue:
    m = count(metric_id, None if value is None else round(value), unit, caveats=caveats)
    return m if value is None else m.model_copy(update={"state": "forecast"})


def _accuracy(metric_id: str, value: float | None, caveats: list[str]) -> MetricValue:
    m = count(metric_id, _dec(value), "fraction", caveats=caveats)
    return m if value is None else m.model_copy(update={"state": "estimated"})


def _pct(x: float | None) -> str:
    return "not available" if x is None else percent(Decimal(str(x)))


def forecast_view(repo: AnalyticsRepository, snapshot_id: UUID, airport_code: str,
                  horizon: int = MAX_HORIZON, period: tuple[date, date] | None = None) -> ToolResult:
    """The first `horizon` published months, or those inside `period` (start, exclusive end) when one was asked for."""
    code = airport_code.strip().upper()
    a = repo.get_airport(code)
    if a is None:
        raise UnknownAirport(f"Airport '{airport_code}' is not in the loaded data.")
    horizon = max(1, min(MAX_HORIZON, int(horizon)))
    history = [(_month(m), v) for m, v in repo.monthly_passengers(snapshot_id, a.code, ACTIVITY)]
    fc = repo.latest_forecast(snapshot_id, a.code, MEASURE)
    champion = fc and fc.get("champion_model_id")
    champ_points = (fc or {}).get("points", {}).get(champion or "", [])
    if not fc or not champion or not champ_points:
        return _missing(a, history, horizon)

    points, period_notes = _select(sorted(champ_points, key=lambda p: _month(p["month"])), horizon, period)
    baseline = {_month(p["month"]): p["value"] for p in fc["points"].get(BASELINE, [])}
    start, end = _month(points[0]["month"]), _add_months(_month(points[-1]["month"]), 1)
    by_month = dict(history)
    recent = [(m, v) for m, v in history if m < start][-HISTORY_MONTHS:]

    rows = [{"month": month_label(m), "actual": v, "forecast": None, "lower": None, "upper": None,
             "baseline": None} for m, v in recent]
    for p in points:
        m = _month(p["month"])
        rows.append({"month": month_label(m), "actual": by_month.get(m), "forecast": round(p["value"]),
                     "lower": None if p.get("lower") is None else round(p["lower"]),
                     "upper": None if p.get("upper") is None else round(p["upper"]),
                     "baseline": None if baseline.get(m) is None else round(baseline[m])})
    has_interval = any(p.get("lower") is not None for p in points)
    columns = [Column(key="month", label="Month", kind="text"),
               Column(key="actual", label="Actual enplaned passengers", kind="count"),
               Column(key="forecast", label=f"Forecast ({champion})", kind="count")]
    if has_interval:
        columns += [Column(key="lower", label="80% range, low", kind="count"),
                    Column(key="upper", label="80% range, high", kind="count")]
    else:
        for r in rows:
            r.pop("lower"), r.pop("upper")
    columns.append(Column(key="baseline", label="Seasonal naive baseline", kind="count"))

    total = sum(p["value"] for p in points)
    year_before = [by_month.get(_add_months(_month(p["month"]), -12)) for p in points]
    prior = sum(year_before) if all(v is not None for v in year_before) else None  # type: ignore[arg-type]
    bt = fc.get("backtest", {})
    cm, sn = bt.get(champion, {}), bt.get(BASELINE, {})
    retro = ["Measured by rolling-origin backtest on revised history; retrospective."]
    first = points[0]
    caveat_first = [f"{MODEL_NAMES.get(champion, champion)} forecast for {month_name(_month(first['month']))}."]
    if first.get("lower") is not None:
        caveat_first.append(f"80% range {round(first['lower']):,} to {round(first['upper']):,}.")
    metrics = [
        metric(_forecast_metric("forecast_next_month", first["value"], "passengers", caveat_first),
               f"Forecast enplaned passengers, {month_name(_month(first['month']))}"),
        metric(_forecast_metric("forecast_total", total, "passengers",
                                [f"Sum of {len(points)} monthly forecasts."]),
               f"Forecast enplaned passengers, {month_label(_month(points[0]['month']))} to "
               f"{month_label(_month(points[-1]['month']))}"),
    ]
    if prior:
        g = count("forecast_growth", _dec((total - prior) / prior), "fraction",
                  caveats=["Forecast total against the actual total of the same months one year earlier."])
        metrics.append(metric(g.model_copy(update={"state": "forecast"}),
                              "Forecast change against the same months a year earlier"))
    if recent:
        metrics.append(metric(count("last_actual", recent[-1][1], "passengers"),
                              f"Actual enplaned passengers, {month_name(recent[-1][0])}"))
    metrics += [
        metric(_accuracy("champion_wape_1", cm.get("wape_1"), retro),
               f"Backtest error one month ahead, {champion} (WAPE)"),
        metric(_accuracy("champion_wape_12", cm.get("wape_12"), retro),
               f"Backtest error 1 to 12 months ahead, {champion} (WAPE)"),
    ]
    if champion != BASELINE:
        metrics.append(metric(_accuracy("baseline_wape_12", sn.get("wape_12"), retro),
                              "Backtest error 1 to 12 months ahead, seasonal naive baseline (WAPE)"))

    config = fc.get("config") or {}
    sections = [_comparison(bt, champion), _choice(fc, config, champion)]
    evidence = repo.evidence(snapshot_id, "DATASF_PAX", a.state, _month(fc["train_start"]),
                             _add_months(_month(fc["train_end"]), 1))
    interval_note = ("The 80% range comes from the champion's backtest errors at each horizon."
                     if has_interval else
                     "No range is shown: there were too few backtest errors per horizon to calibrate one.")
    summary = (f"The published forecast for {name(a)} is {round(first['value']):,} enplaned passengers in "
               f"{month_name(_month(first['month']))} and {round(total):,} over {len(points)} month"
               f"{'s' if len(points) != 1 else ''} to {month_name(_month(points[-1]['month']))}")
    summary += (f", {_pct(abs(total - prior) / prior)} {'above' if total >= prior else 'below'} the same months a "
                "year earlier." if prior else ".")
    summary += (f" The model is {champion} ({MODEL_NAMES.get(champion, champion)}), chosen by backtest: "
                f"{_pct(cm.get('wape_12'))} average error 1 to 12 months ahead")
    summary += (f", against {_pct(sn.get('wape_12'))} for the seasonal naive baseline." if champion != BASELINE
                else ".")
    summary += " It forecasts served traffic, not demand."
    return ToolResult(
        tool="forecast", status="ok",
        title=f"Passenger forecast for {a.code}, {month_name(start)} to {month_name(_add_months(end, -1))}",
        summary=summary,
        scope=ScopeView(airports=[a.code], start=start, end_exclusive=end, direction="outbound",
                        service="Enplaned passengers, all airlines (DataSF)",
                        parameters={"horizon_months": len(points), "champion": champion,
                                    "train_start": str(fc["train_start"]), "train_end": str(fc["train_end"]),
                                    "published_at": str(fc.get("created_at")),
                                    "forecast_id": str(fc["forecast_id"])}),
        metrics=metrics,
        table=Table(columns=columns, rows=rows),
        chart=ChartSpec(type="line", title="Enplaned passengers: last 24 months and forecast", x="month",
                        y=["actual", "forecast"], kind="count"),
        sections=sections,
        assumptions=[
            *period_notes,
            "Enplaned passengers are passengers boarding flights at the airport, as reported to DataSF.",
            f"The forecast was fitted on {month_name(_month(fc['train_start']))} to "
            f"{month_name(_month(fc['train_end']))}, "
            "the same training window the backtest validated.",
            interval_note,
        ],
        limitations=LIMITATIONS, evidence=dedupe(evidence))


def _select(points: list[dict], horizon: int, period: tuple[date, date] | None) -> tuple[list[dict], list[str]]:
    """The published months to show, and a note when they are not the months that were asked for."""
    if period is None:
        return points[:horizon], []
    start, end = period
    first, last = _month(points[0]["month"]), _month(points[-1]["month"])
    published, asked = period_label(first, _add_months(last, 1)), period_label(start, end)
    if end <= first:  # often the period of an earlier question; the months ahead are still useful
        return points[:horizon], [f"The forecast covers months after the loaded data, not {asked}."]
    chosen = [p for p in points if start <= _month(p["month"]) < end]
    if not chosen:
        raise PeriodNotCovered(f"No forecast is published for {asked}. Available: {published}. Longer-term planning "
                               "should use the FAA Terminal Area Forecast.")
    whole = start >= first and end <= _add_months(last, 1)
    return chosen, [] if whole else [f"Only part of {asked} is covered: forecasts are published for {published}."]


def _comparison(bt: dict, champion: str) -> Section:
    def role(mid: str) -> str:
        return "Champion" if mid == champion else ("Baseline" if mid == BASELINE else "Candidate")

    order = sorted(bt, key=lambda m: (m != champion, m != BASELINE, m))
    rows = [{"model": f"{mid}: {MODEL_NAMES.get(mid, mid)}", "role": role(mid),
             "wape_1": bt[mid].get("wape_1"), "wape_12": bt[mid].get("wape_12"),
             "bias": bt[mid].get("bias"), "mase": bt[mid].get("mase"),
             "windows": bt[mid].get("windows_12"),
             "compared": {True: "Yes", False: "No, other months"}.get(bt[mid].get("eligible"), "Not recorded"),
             "folds": bt[mid].get("folds"), "rejected": bt[mid].get("rejected")} for mid in order]
    return Section(
        title="Backtest comparison of every model",
        note="Each model was refitted at every forecast origin on earlier months only. WAPE is the total "
             "absolute error divided by total passengers; bias is positive when a model forecast too many. "
             "The 1-12 month figures pool overlapping 12-month windows, so they are not independent tests. "
             "A model rejected too often is not compared: its 1-12 month figures cover its own months.",
        table=Table(columns=[
            Column(key="model", label="Model", kind="text"), Column(key="role", label="Role", kind="text"),
            Column(key="wape_1", label="Error 1 month ahead (WAPE)", kind="percent"),
            Column(key="wape_12", label="Error 1-12 months ahead (WAPE)", kind="percent"),
            Column(key="bias", label="Bias 1-12 months ahead", kind="percent"),
            Column(key="mase", label="Error vs seasonal naive (MASE)", kind="number"),
            Column(key="windows", label="12-month windows", kind="count"),
            Column(key="compared", label="Compared on the same months", kind="text"),
            Column(key="folds", label="Origins evaluated", kind="count"),
            Column(key="rejected", label="Origins rejected", kind="count")], rows=rows))


def _choice(fc: dict, config: dict, champion: str) -> Section:
    rows = [{"step": "Candidates", "detail": ", ".join(fc.get("backtest", {})) or "none"}]
    if config.get("first_origin"):
        rows.append({"step": "Forecast origins",
                     "detail": f"{config['first_origin']} to {config.get('last_origin')}, "
                               f"{config.get('origins', '?')} origins"})
    if config.get("window"):
        months = config.get("train_months")
        rows.append({"step": "Training window",
                     "detail": f"{config['window']}" + (f", last {months} months" if months else "")})
    if config.get("policy"):
        rows.append({"step": "Selection rule", "detail": str(config["policy"])})
    rows += [{"step": "Champion", "detail": f"{champion}: {MODEL_NAMES.get(champion, champion)}"},
             {"step": "Reason", "detail": fc.get("choice_reason") or ""},
             {"step": "Published", "detail": f"{str(fc.get('created_at'))[:19]}, code {fc.get('code_version')}"}]
    return Section(
        title="How the champion was chosen",
        note="Only past forecast origins were used; the months being forecast were never seen.",
        table=Table(columns=[Column(key="step", label="Step", kind="text"),
                             Column(key="detail", label="Detail", kind="text")], rows=rows))


def _missing(a, history: list[tuple[date, int]], horizon: int) -> ToolResult:
    """Without a monthly history no forecast can be published, so the reader is not told to publish one."""
    start = _add_months(history[-1][0], 1) if history else date.today().replace(day=1)
    return ToolResult(
        tool="forecast", status="insufficient_data", title=f"Passenger forecast for {a.code}",
        summary=(NO_FORECAST if history else NO_HISTORY).format(code=a.code, name=name(a)),
        scope=ScopeView(airports=[a.code], start=start, end_exclusive=_add_months(start, horizon),
                        direction="outbound", service="Enplaned passengers, all airlines",
                        parameters={"horizon_months": horizon}),
        metrics=[], table=Table(columns=[Column(key="month", label="Month", kind="text")], rows=[]),
        assumptions=[], limitations=LIMITATIONS if history else [], evidence=[])
