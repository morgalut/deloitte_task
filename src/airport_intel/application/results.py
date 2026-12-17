"""Small builders shared by the analyses."""
from __future__ import annotations

from airport_intel.domain.airport import Airport
from airport_intel.domain.answer import Column, ResultMetric, Section, Table
from airport_intel.domain.contracts import Evidence, FactRecord, MetricValue


def metric(m: MetricValue, label: str, metric_id: str | None = None) -> ResultMetric:
    data = m.model_dump()
    if metric_id:
        data["metric_id"] = metric_id
    return ResultMetric(label=label, **data)


def name(a: Airport) -> str:
    return f"{a.name} ({a.code})"


def facts_section(facts: list[FactRecord]) -> tuple[Section | None, list[Evidence]]:
    """Verified legal or operating limits, each with its quote and conditions."""
    if not facts:
        return None, []
    rows = [{"airport": f.airport_code, "limit": f.metric_id.replace("_", " "),
             "value": None if f.value is None else float(f.value), "unit": f.unit,
             "applies": f"{f.valid_from or 'until'} to {f.valid_to or 'open'}".replace("until to", "until"),
             "condition": "; ".join(f"{k.replace('_', ' ')}: {v}" for k, v in f.condition.items()),
             "quote": f.excerpt} for f in facts]
    evidence = {f.source_url: Evidence(
        id=f"FACT:{f.source_id}", source_id=f.source_id, title=f"{f.airport_code} official limits",
        source_url=f.source_url, dataset_version=f.extraction_version, retrieved_at=f.extraction_version[-10:],
        locator=f.locator) for f in facts}
    return Section(
        title="Legal and operating limits",
        note="Quoted from the official source and checked by hand. Conditional limits apply only when their "
             "condition holds.",
        table=Table(columns=[Column(key=k, label=lbl, kind=kind) for k, lbl, kind in (
            ("airport", "Airport", "text"), ("limit", "Limit", "text"), ("value", "Value", "number"),
            ("unit", "Unit", "text"), ("applies", "Applies", "text"), ("condition", "Condition", "text"),
            ("quote", "Source text", "text"))], rows=rows)), list(evidence.values())


def dedupe(evidence: list[Evidence]) -> list[Evidence]:
    return list({e.id: e for e in evidence}.values())
