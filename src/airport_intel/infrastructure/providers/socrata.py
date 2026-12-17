"""DataSF (Socrata REST): monthly passengers at SFO."""
from __future__ import annotations

import json

import polars as pl

from .http import Artifact, RawStore, SourceError, client, fetch

URL = "https://data.sf.gov/resource/rkru-6vcg.json"
LIMIT = 5000


def fetch_sfo(store: RawStore, refresh: bool = False) -> Artifact:
    if not refresh and (hit := store.latest("DATASF_PAX", "SFO")):
        return hit
    params = {"$select": "activity_period,activity_type_code,sum(passenger_count) as passengers",
              "$where": "activity_period >= '201801'", "$group": "activity_period,activity_type_code",
              "$order": "activity_period,activity_type_code", "$limit": str(LIMIT)}
    with client() as http:
        body = fetch(http, "GET", URL, params=params)
    parse_sfo(body)
    return store.save("DATASF_PAX", "SFO", URL, body, "json")


def parse_sfo(body: bytes) -> tuple[pl.DataFrame, int]:
    rows = json.loads(body)
    if not isinstance(rows, list) or not rows:
        raise SourceError("DataSF returned no rows")
    if len(rows) >= LIMIT:
        raise SourceError("DataSF result hit the row limit; it may be truncated")
    try:
        df = pl.DataFrame([{"airport_code": "SFO", "month": f"{r['activity_period']}01",
                            "activity": r["activity_type_code"].lower(),
                            "passenger_count": int(float(r["passengers"]))} for r in rows])
    except (KeyError, ValueError) as e:
        raise SourceError(f"DataSF schema changed: {e!r}") from e
    return df.with_columns(pl.col("month").str.to_date("%Y%m%d")), len(rows)
