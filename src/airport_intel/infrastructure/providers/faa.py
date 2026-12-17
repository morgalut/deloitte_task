"""FAA Terminal Area Forecast: official annual enplanements by US fiscal year (October-September)."""
from __future__ import annotations

import io

import polars as pl

from .http import Artifact, RawStore, SourceError, client, fetch, unzip_member

TAF_URL = "https://taf.faa.gov/Downloads/APO100_TAF_Final_2025.zip"
TAF_RELEASE = "2025"
# The glossary does not define `scenario`. In this release 0 covers years to FY2024 and 1 covers FY2025
# onwards with no overlap, so it separates history from the single published forecast.
SCENARIOS = {0: "historical", 1: "forecast"}
PARTS = ("aac", "aat", "commuter", "us_flag", "frgn_flag")


def fetch_taf(store: RawStore, refresh: bool = False) -> Artifact:
    if not refresh and (hit := store.latest("FAA_TAF", TAF_RELEASE)):
        return hit
    with client() as http:
        body = fetch(http, "GET", TAF_URL)
    unzip_member(body, lambda n: n == "Enplanements.xlsx")
    return store.save("FAA_TAF", TAF_RELEASE, TAF_URL, body, "zip")


def _sheet(body: bytes, name: str, columns: set[str]) -> pl.DataFrame:
    df = pl.read_excel(io.BytesIO(unzip_member(body, lambda n: n == name)), engine="calamine",
                       infer_schema_length=0)
    if missing := columns - set(df.columns):
        raise SourceError(f"TAF {name} schema changed: missing {sorted(missing)}")
    return df.select(sorted(columns)).with_columns(pl.all().cast(pl.String).str.strip_chars())


def parse_taf(body: bytes, states: set[str], first_year: int = 2015) -> tuple[pl.DataFrame, dict, int]:
    """Return (annual enplanements, {(code, state): airport name}, rows read)."""
    airports = _sheet(body, "Airports.xlsx", {"LOCID", "APORT_NAME", "STATE"}).filter(
        pl.col("STATE").is_in(list(states)))
    names = {(r["LOCID"], r["STATE"]): r["APORT_NAME"] for r in airports.iter_rows(named=True)}
    raw = _sheet(body, "Enplanements.xlsx", {"locid", "scenario", "ayear", *PARTS})
    df = raw.with_columns(pl.exclude("locid").cast(pl.Int64, strict=False)).filter(
        pl.col("locid").is_in(airports["LOCID"].to_list()), pl.col("ayear") >= first_year)
    if bad := set(df["scenario"].unique()) - set(SCENARIOS):
        raise SourceError(f"Unknown TAF scenario codes: {bad}")
    out = df.select(
        pl.col("locid").alias("airport_code"), pl.col("ayear").alias("fiscal_year"),
        pl.col("scenario").replace_strict(SCENARIOS, return_dtype=pl.String).alias("scenario"),
        pl.lit("enplanements").alias("metric"),
        # Plain addition keeps null when any part is missing.
        sum((pl.col(c) for c in PARTS[1:]), pl.col(PARTS[0])).alias("value"),
    ).drop_nulls("value")
    return out, names, raw.height
