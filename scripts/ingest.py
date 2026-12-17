"""Download public data and publish a snapshot.

    uv run python -m scripts.ingest --year 2025
    uv run python -m scripts.ingest --import-file BTS_T100 AK-2025 ~/Downloads/T100.zip   # if BTS is down
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from airport_intel.config import Settings
from airport_intel.infrastructure.database.ingest import run
from airport_intel.infrastructure.providers import bts
from airport_intel.infrastructure.providers.http import RawStore, SourceError

IMPORTABLE = {"BTS_T100": bts.T100_URL, "BTS_ONTIME": "https://transtats.bts.gov/PREZIP/",
              "FAA_TAF": "https://taf.faa.gov/"}


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--year", type=int, default=2025)
    p.add_argument("--refresh", action="store_true", help="download again instead of using cached files")
    p.add_argument("--import-file", nargs=3, metavar=("SOURCE", "PARTITION", "ZIP"))
    a = p.parse_args()
    s = Settings()
    store = RawStore(s.raw_dir)
    if a.import_file:
        source, part, path = a.import_file
        if source not in IMPORTABLE:
            p.error(f"SOURCE must be one of {sorted(IMPORTABLE)}")
        art = store.save(source, part, IMPORTABLE[source], Path(path).expanduser().read_bytes(), "zip")
        print(f"imported {art.path.name}; run the ingest again to publish it")
        return 0
    t = time.time()
    try:
        sid, created, loads = run(s.database_url.replace("+psycopg", ""), store, list(bts.STATE_NAMES),
                                  a.year, range(1, 13), a.refresh)
    except SourceError as e:
        print(f"Ingest failed, previous snapshot kept: {e}", file=sys.stderr)
        return 1
    print(f"\nsnapshot {sid} ({'new' if created else 'unchanged'}) in {time.time() - t:.0f}s")
    by: dict[str, list] = {}
    for x in loads:
        by.setdefault(x.artifact.source_id, []).append(x)
    for src, xs in by.items():
        new = sum(x.rows_out for x in xs if not x.reused)
        first = min((x.first for x in xs if x.first), default="-")
        last = max((x.last for x in xs if x.last), default="-")
        print(f"  {src:<13} files={len(xs):<3} rows={sum(x.rows_out for x in xs):<9} new={new:<9} "
              f"rejected={sum(x.rows_rejected for x in xs):<4} "
              f"period={first}..{last}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
