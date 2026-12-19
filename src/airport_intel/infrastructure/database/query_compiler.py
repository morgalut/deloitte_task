"""QuerySpec -> one parameterized SELECT over an approved view.

Identifiers come only from the registry in application/query.py; every value is a bind parameter. The database
enforces the same limits on its own: the airport_query role (migration 0007) can read these views and nothing else.
"""
from __future__ import annotations

from typing import Any
from uuid import UUID

from airport_intel.application.query import QuerySpec


def compile_query(spec: QuerySpec, snapshot_id: UUID) -> tuple[str, dict[str, Any]]:
    """Selects one row more than the limit, so the caller can tell that rows were cut off."""
    subject, choice = spec.subject, spec.choice
    if not choice.dimensions:
        raise ValueError("at least one dimension is required")
    if choice.limit < 1:
        raise ValueError("limit must be at least 1")

    dimensions = [f"{subject.dimensions[d]} AS {d}" for d in choice.dimensions]
    metrics = []
    for name in spec.columns:
        m = subject.metrics[name]
        value = f"sum({m.numerator})"
        if m.denominator:
            value = f"{value}::numeric / nullif(sum({m.denominator}), 0)"
        metrics.append(f"{value} AS {name}")

    allowed_sort = {m: m for m in spec.columns}
    if "month" in choice.dimensions:
        allowed_sort["month"] = "month"
    sort_expr = allowed_sort[spec.sort]

    where = ["snapshot_id = :snapshot_id", "month >= :start", "month < :end", "state = ANY(:states)"]
    params: dict[str, Any] = {
        "snapshot_id": snapshot_id,
        "start": spec.start,
        "end": spec.end_exclusive,
        "states": list(spec.states),
        "limit": choice.limit + 1,
    }
    if spec.airports:
        where.append("airport_code = ANY(:airports)")
        params["airports"] = list(spec.airports)
    if choice.subject == "delays":
        where.append("movement = :movement")
        params["movement"] = choice.movement
    else:
        where.append("service_scope = :service")
        params["service"] = choice.service

    positions = ", ".join(str(i + 1) for i in range(len(dimensions)))
    tie_breakers = [str(i + 1) for i, d in enumerate(choice.dimensions) if d != spec.sort]
    order = ", ".join([f"{sort_expr} {'DESC' if spec.descending else 'ASC'} NULLS LAST", *tie_breakers])
    sql = (
        f"SELECT {', '.join(dimensions + metrics)} "
        f"FROM {subject.view} "
        f"WHERE {' AND '.join(where)} "
        f"GROUP BY {positions} "
        f"ORDER BY {order} "
        f"LIMIT :limit"
    )
    return sql, params
