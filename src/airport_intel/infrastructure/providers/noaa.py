"""NOAA Aviation Weather Center REST API: airport identifiers and coordinates."""
from __future__ import annotations

import hashlib
import json

from .http import Artifact, RawStore, SourceError, client, fetch

URL = "https://aviationweather.gov/api/data/airport"
ALASKA = {"ANC": "PANC", "FAI": "PAFA", "JNU": "PAJN"}


def icao_guess(code: str, state: str) -> str | None:
    """Only used to ask the question; the reply must confirm the IATA code before it is stored."""
    return ALASKA.get(code) if state == "AK" else f"K{code}"


def fetch_airports(store: RawStore, icao_ids: list[str], refresh: bool = False) -> Artifact:
    ids = ",".join(sorted(icao_ids))
    # The cache key names the airports asked for, so another list is never answered with this one.
    partition = f"airports-{hashlib.sha256(ids.encode()).hexdigest()[:12]}"
    if not refresh and (hit := store.latest("NOAA_AIRPORT", partition)):
        return hit
    with client() as http:
        body = fetch(http, "GET", URL, params={"ids": ids, "format": "json"})
    parse_airports(body)
    return store.save("NOAA_AIRPORT", partition, URL, body, "json")


def parse_airports(body: bytes) -> dict[str, dict]:
    try:
        rows = json.loads(body)
        return {r["iataId"]: {"icao": r["icaoId"], "lat": float(r["lat"]), "lon": float(r["lon"])}
                for r in rows if r.get("iataId") and r["iataId"] != "-"}
    except (KeyError, TypeError, ValueError) as e:
        raise SourceError(f"NOAA schema changed: {e!r}") from e
