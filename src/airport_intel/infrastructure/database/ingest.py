"""Load raw artifacts and publish them as one snapshot, in a single transaction."""
from __future__ import annotations

import hashlib
import io
import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from string import capwords
from uuid import UUID, uuid4

import polars as pl
import psycopg
from psycopg import sql

from airport_intel.domain.contracts import FactRecord
from airport_intel.infrastructure.providers import bts, faa, noaa, socrata
from airport_intel.infrastructure.providers.http import Artifact, RawStore, SourceError

# Bump when parsing rules change so that cached files are loaded again.
PARSER_VERSION = "p2"


@dataclass
class Loaded:
    ingest_id: UUID
    artifact: Artifact
    rows_out: int
    rows_rejected: int
    first: date | None
    last: date | None
    reused: bool
    scope: str = ""  # what the rows were filtered to, e.g. "CA+VT"; "" = everything in the file


def _copy(cur: psycopg.Cursor, table: str, df: pl.DataFrame) -> None:
    schema, name = table.split(".")
    buf = io.BytesIO()
    df.write_csv(buf, include_header=False)
    q = sql.SQL("COPY {}.{} ({}) FROM STDIN (FORMAT csv)").format(
        sql.Identifier(schema), sql.Identifier(name), sql.SQL(",").join(map(sql.Identifier, df.columns)))
    with cur.copy(q) as c:
        c.write(buf.getvalue())


def load(cur: psycopg.Cursor, art: Artifact, table: str, period: str | None,
         parse: Callable[[bytes], tuple[pl.DataFrame, pl.DataFrame | None, int]], *, scope: str = "") -> Loaded:
    # The same file filtered to other states is another set of rows, so the filter is part of the identity.
    # Queries read the part before the first '@'.
    partition = f"{art.partition}@{PARSER_VERSION}" + (f"@{scope}" if scope else "")
    cur.execute("""SELECT ingest_id, rows_out, rows_rejected, first_period, last_period FROM raw.ingest_run
                   WHERE source_id=%s AND partition_key=%s AND sha256=%s""",
                (art.source_id, partition, art.sha256))
    if hit := cur.fetchone():
        return Loaded(hit[0], art, *hit[1:], reused=True, scope=scope)
    df, rejected, rows_in = parse(art.read())
    if df.is_empty():
        raise SourceError(f"{art.source_id} {art.partition}: no valid rows")
    first, last = (df[period].min(), df[period].max()) if period else (None, None)
    iid, n_rej = uuid4(), 0 if rejected is None else rejected.height
    cur.execute("INSERT INTO raw.ingest_run VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (iid, art.source_id, partition, art.url, art.sha256, str(art.path), art.retrieved_at,
                 rows_in, df.height, n_rej, first, last))
    _copy(cur, table, df.with_columns(pl.lit(str(iid)).alias("ingest_id")))
    if n_rej:
        cur.executemany("INSERT INTO raw.quarantine (ingest_id, reason, row_data) VALUES (%s,%s,%s)",
                        [(iid, "invalid or duplicate row", json.dumps(r, default=str))
                         for r in rejected.iter_rows(named=True)])
    return Loaded(iid, art, df.height, n_rej, first, last, reused=False, scope=scope)


def _upsert_airports(cur, t100: Iterable[tuple[Artifact, str, int]], names: dict, geo: dict) -> None:
    seen: dict[int, tuple] = {}
    for art, state, year in t100:
        df, _, _ = bts.parse_t100(art.read(), state, year)
        for r in df.select("origin_id", "origin", "origin_city", "origin_state").unique().iter_rows():
            seen[r[0]] = r
    for aid, code, city, state in seen.values():
        city = city.split(",")[0]
        name = names.get((code, state), city)
        name = capwords(name) if name.isupper() else name
        g = geo.get(code, {})
        cur.execute("""INSERT INTO core.airport VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT (airport_id) DO UPDATE SET code=excluded.code, name=excluded.name, city=excluded.city,
              state=excluded.state, icao=excluded.icao, latitude=excluded.latitude,
              longitude=excluded.longitude""",
                    (aid, code, name, city, state, g.get("icao"), g.get("lat"),
                     g.get("lon")))


def publish(cur: psycopg.Cursor, loads: list[Loaded], gaps: list[str]) -> tuple[UUID, bool]:
    """Make this set of ingests the current snapshot. An identical set is reused, not duplicated."""
    manifest = json.dumps(sorted(f"{x.artifact.source_id}:{x.artifact.partition}:{x.artifact.sha256}:{x.scope}"
                                 for x in loads) + [PARSER_VERSION])
    digest = hashlib.sha256(manifest.encode()).hexdigest()
    cur.execute("SELECT snapshot_id FROM analytics.snapshot WHERE manifest_hash=%s", (digest,))
    hit = cur.fetchone()
    sid = hit[0] if hit else uuid4()
    cur.execute("UPDATE analytics.snapshot SET is_current=false WHERE is_current")
    if hit:
        cur.execute("UPDATE analytics.snapshot SET is_current=true WHERE snapshot_id=%s", (sid,))
        return sid, False
    coverage: dict = {"sources": {}, "gaps": gaps}
    for x in loads:
        s = coverage["sources"].setdefault(x.artifact.source_id, {"rows": 0, "rejected": 0, "partitions": []})
        s["rows"] += x.rows_out
        s["rejected"] += x.rows_rejected
        s["partitions"].append({"key": x.artifact.partition, "scope": x.scope, "rows": x.rows_out,
                                "first": str(x.first) if x.first else None,
                                "last": str(x.last) if x.last else None,
                                "retrieved_at": x.artifact.retrieved_at.isoformat()})
    cur.execute("""INSERT INTO analytics.snapshot (snapshot_id, manifest_hash, coverage, is_current)
                   VALUES (%s,%s,%s,true)""", (sid, digest, json.dumps(coverage)))
    cur.executemany("INSERT INTO analytics.snapshot_ingest VALUES (%s,%s)",
                    [(sid, x.ingest_id) for x in loads])
    return sid, True


def run(dsn: str, store: RawStore, states: list[str], year: int, months: range, refresh: bool,
        log: Callable[[str], None] = print) -> tuple[UUID, bool, list[Loaded]]:
    # Download everything first; the database is untouched if a required source fails.
    t100 = [(bts.fetch_t100(store, s, y, refresh), s, y) for s in states for y in (year - 1, year)]
    ontime = [(bts.fetch_ontime(store, year, m, refresh), m) for m in months]
    taf, sfo = faa.fetch_taf(store, refresh), socrata.fetch_sfo(store, refresh)
    log(f"sources ready: {len(t100) + len(ontime) + 2} files")

    codes = set()
    for art, s, y in t100:
        df, _, _ = bts.parse_t100(art.read(), s, y)
        big = df.group_by("origin").agg(pl.col("passengers").sum()).filter(pl.col("passengers") >= 10_000)
        codes |= {i for c in big["origin"] if (i := noaa.icao_guess(c, s))}
        complete = df["month"].n_unique() == 12
        if not complete:
            raise SourceError(f"T-100 {s} {y} does not cover 12 months")
    gaps, geo = [], {}
    try:
        geo = noaa.parse_airports(noaa.fetch_airports(store, sorted(codes), refresh).read())
    except SourceError as e:
        gaps.append(f"NOAA airport metadata unavailable: {e}")
    taf_df, names, taf_rows = faa.parse_taf(taf.read(), set(states))

    scope = "+".join(sorted(states))
    loads: list[Loaded] = []
    with psycopg.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(712001)")  # one ingest at a time
        for art, s, y in t100:
            loads.append(load(cur, art, "core.flight_segment_month", "month",
                              lambda b, s=s, y=y: _drop_city(bts.parse_t100(b, s, y))))
        for art, m in ontime:
            loads.append(load(cur, art, "core.flight_ontime", "flight_date",
                              lambda b, m=m: _drop_states(bts.parse_ontime(b, set(states), year, m)), scope=scope))
            if not loads[-1].reused:
                log(f"on-time {art.partition}: {loads[-1].rows_out} rows")
        loads.append(load(cur, sfo, "core.airport_passenger_month", "month",
                          lambda b: ((p := socrata.parse_sfo(b))[0], None, p[1])))
        loads.append(load(cur, taf, "core.airport_forecast_annual", None, lambda b: (taf_df, None, taf_rows),
                          scope=scope))
        _upsert_airports(cur, t100, names, geo)
        load_facts(cur)
        sid, created = publish(cur, loads, gaps)
    return sid, created, loads


def _drop_city(p):
    return p[0].drop("origin_city"), p[1], p[2]


def _drop_states(p):
    return p[0].drop("origin_state", "dest_state"), p[1], p[2]


FACTS = Path(__file__).resolve().parents[4] / "data" / "facts" / "verified_facts.json"


def load_facts(cur: psycopg.Cursor, path: Path = FACTS) -> int:
    """Hand-checked facts with quote and source. Validated as FactRecord; replaces the previous set."""
    facts = json.loads(path.read_text())
    for f in facts:
        FactRecord.model_validate({k: v for k, v in f.items() if k != "fact_id"})
    cur.execute("DELETE FROM knowledge.fact")
    cur.executemany("INSERT INTO knowledge.fact VALUES (%s,%s,%s,%s)",
                    [(f["fact_id"], json.dumps({k: v for k, v in f.items() if k != "fact_id"}), f["status"],
                      f["extraction_version"].removeprefix("manual-")) for f in facts])
    return len(facts)
