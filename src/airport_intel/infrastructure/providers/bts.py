"""BTS TranStats: T-100 segments (web form export) and On-Time performance (prepared monthly ZIPs)."""
from __future__ import annotations

import io
import re
from html import unescape

import polars as pl

from airport_intel.domain.airport import STATE_NAMES

from .http import Artifact, RawStore, SourceError, client, fetch, unzip_member

T100_URL = "https://www.transtats.bts.gov/DL_SelectFields.aspx?QO_fu146_anzr=Nv4+Pn44vr45&gnoyr_VQ=FMG"
ONTIME_URL = ("https://transtats.bts.gov/PREZIP/"
              "On_Time_Reporting_Carrier_On_Time_Performance_1987_present_{year}_{month}.zip")

T100_FIELDS = """DEPARTURES_SCHEDULED DEPARTURES_PERFORMED SEATS PASSENGERS DISTANCE UNIQUE_CARRIER
UNIQUE_CARRIER_NAME UNIQUE_CARRIER_ENTITY REGION ORIGIN_AIRPORT_ID ORIGIN ORIGIN_CITY_NAME ORIGIN_STATE_ABR
DEST_AIRPORT_ID DEST DEST_STATE_ABR DEST_COUNTRY AIRCRAFT_TYPE AIRCRAFT_CONFIG YEAR MONTH CLASS
DATA_SOURCE""".split()

ONTIME_COLUMNS = {
    "FlightDate": "flight_date", "Reporting_Airline": "carrier",
    "Flight_Number_Reporting_Airline": "flight_number",
    "OriginAirportID": "origin_id", "Origin": "origin", "OriginState": "origin_state",
    "DestAirportID": "dest_id", "Dest": "dest", "DestState": "dest_state", "CRSDepTime": "crs_dep_time",
    "DepDelay": "dep_delay", "DepDel15": "dep_del15", "ArrDelay": "arr_delay", "ArrDel15": "arr_del15",
    "Cancelled": "cancelled", "CancellationCode": "cancellation_code", "Diverted": "diverted",
    "CarrierDelay": "carrier_delay", "WeatherDelay": "weather_delay", "NASDelay": "nas_delay",
    "SecurityDelay": "security_delay", "LateAircraftDelay": "late_aircraft_delay",
}


def build_form(page: str, state: str, year: int) -> dict[str, str]:
    """Fill the live form. Hidden tokens and option values are read from the page, never hardcoded."""
    def option(select: str, label: str) -> str:
        block = re.search(rf'(?s)<select[^>]*name="{select}".*?</select>', page)
        hit = block and re.search(rf'value="([^"]*)"[^>]*>\s*{re.escape(label)}\s*<', block[0])
        if not hit:
            raise SourceError(f"BTS form changed: no '{label}' option in {select}")
        return unescape(hit[1])

    form = {}
    for tag in re.findall(r'<input[^>]*type="hidden"[^>]*>', page):
        name, value = re.search(r'name="([^"]+)"', tag), re.search(r'value="([^"]*)"', tag)
        if name:
            form[name[1]] = unescape(value[1]) if value else ""
    if not form.get("__VIEWSTATE"):
        raise SourceError("BTS form changed: no __VIEWSTATE")
    missing = [f for f in T100_FIELDS if f'name="{f}"' not in page]
    if missing:
        raise SourceError(f"BTS form changed: missing fields {missing}")
    form |= {"cboGeography": option("cboGeography", STATE_NAMES[state]),
             "cboYear": option("cboYear", str(year)),
             "cboPeriod": option("cboPeriod", "All Months"),
             "chkDownloadZip": "on", "btnDownload": "Download"}
    return form | dict.fromkeys(T100_FIELDS, "on")


def fetch_t100(store: RawStore, state: str, year: int, refresh: bool = False) -> Artifact:
    part = f"{state}-{year}"
    if not refresh and (hit := store.latest("BTS_T100", part)):
        return hit
    with client() as http:  # one session: the form requires its own cookie
        page = fetch(http, "GET", T100_URL).decode("utf-8", "replace")
        body = fetch(http, "POST", T100_URL, data=build_form(page, state, year))
    t100_csv(body)  # validate before caching
    return store.save("BTS_T100", part, T100_URL, body, "zip")


def t100_csv(body: bytes) -> bytes:
    # The ZIP also holds Documentation.csv.
    return unzip_member(body, lambda n: n.startswith("T_T100") and n.endswith(".csv"))


def _whole(c: str) -> pl.Expr:
    """'9.00' is 9. A fraction such as '1.6' is not a count: it becomes null, never rounded."""
    number = pl.col(c).cast(pl.Float64, strict=False)
    return pl.when(number == number.round(0)).then(number).cast(pl.Int64, strict=False)


def _flag(c: str) -> pl.Expr:
    """Only 0 and 1 are flags; anything else becomes null."""
    number = pl.col(c).cast(pl.Float64, strict=False)
    return pl.when(number.is_in([0.0, 1.0])).then(number).cast(pl.Int8, strict=False)


def _blank(c: str) -> pl.Expr:
    return pl.col(c).is_null() | (pl.col(c).str.strip_chars() == "")


def parse_t100(body: bytes, state: str, year: int) -> tuple[pl.DataFrame, pl.DataFrame, int]:
    """Return (valid outbound rows, rejected rows, rows read).

    A route between two states is in both states' files, so only rows that depart from this file's
    own state are kept; otherwise interstate traffic would be counted twice.
    """
    raw = pl.read_csv(io.BytesIO(t100_csv(body)), infer_schema=False)
    if missing := set(T100_FIELDS) - set(raw.columns):
        raise SourceError(f"T-100 schema changed: missing {sorted(missing)}")
    own = raw.filter(pl.col("ORIGIN_STATE_ABR") == state)
    whole = _whole

    df = own.select(
        # Parsing text turns an impossible month into null, which is then quarantined.
        pl.format("{}-{}-01", pl.col("YEAR"), pl.col("MONTH").str.zfill(2)).str.to_date(
            "%Y-%m-%d", strict=False).alias("month"),
        whole("ORIGIN_AIRPORT_ID").alias("origin_id"), pl.col("ORIGIN").alias("origin"),
        pl.col("ORIGIN_CITY_NAME").alias("origin_city"), pl.col("ORIGIN_STATE_ABR").alias("origin_state"),
        whole("DEST_AIRPORT_ID").alias("dest_id"), pl.col("DEST").alias("dest"),
        pl.col("DEST_STATE_ABR").alias("dest_state"), pl.col("DEST_COUNTRY").alias("dest_country"),
        pl.col("UNIQUE_CARRIER").alias("carrier"), pl.col("UNIQUE_CARRIER_NAME").alias("carrier_name"),
        pl.col("UNIQUE_CARRIER_ENTITY").alias("carrier_entity"), pl.col("REGION").alias("region"),
        whole("AIRCRAFT_TYPE").alias("aircraft_type"), whole("AIRCRAFT_CONFIG").alias("aircraft_config"),
        pl.col("CLASS").alias("class"), pl.col("DATA_SOURCE").alias("data_source"),
        whole("DEPARTURES_SCHEDULED").alias("departures_scheduled"),
        whole("DEPARTURES_PERFORMED").alias("departures_performed"),
        whole("SEATS").alias("seats"), whole("PASSENGERS").alias("passengers"),
        whole("DISTANCE").alias("distance_miles"),
        # A distance may be absent, but one that is present must be readable.
        (_blank("DISTANCE") | whole("DISTANCE").is_not_null()).alias("distance_ok"),
    )
    optional = {"dest_state", "dest_country", "carrier_name", "distance_miles"}
    need = [c for c in df.columns if c not in optional]
    ok = pl.all_horizontal(
        *[pl.col(c).is_not_null() for c in need], pl.col("distance_ok"),
        pl.col("distance_miles").is_null() | (pl.col("distance_miles") >= 0), pl.col("month").dt.year() == year,
        *[pl.col(c) >= 0 for c in ("departures_scheduled", "departures_performed", "seats", "passengers")],
    ).fill_null(False)
    return df.filter(ok).drop("distance_ok"), df.filter(~ok).drop("distance_ok"), raw.height


def fetch_ontime(store: RawStore, year: int, month: int, refresh: bool = False) -> Artifact:
    part = f"{year}-{month:02d}"
    if not refresh and (hit := store.latest("BTS_ONTIME", part)):
        return hit
    url = ONTIME_URL.format(year=year, month=month)
    with client() as http:
        body = fetch(http, "GET", url)
    if body[:4] != b"PK\x03\x04":
        raise SourceError("On-Time download is not a ZIP file")
    return store.save("BTS_ONTIME", part, url, body, "zip")


def parse_ontime(body: bytes, states: set[str], year: int,
                 month: int) -> tuple[pl.DataFrame, pl.DataFrame, int]:
    """Return (valid rows, rejected rows, rows read) for flights touching the given states."""
    raw = pl.read_csv(io.BytesIO(unzip_member(body, lambda n: n.endswith(".csv"))), infer_schema=False,
                      encoding="utf8-lossy")
    if missing := set(ONTIME_COLUMNS) - set(raw.columns):
        raise SourceError(f"On-Time schema changed: missing {sorted(missing)}")
    keep = raw.select([pl.col(k).alias(v) for k, v in ONTIME_COLUMNS.items()]).filter(
        pl.col("origin_state").is_in(list(states)) | pl.col("dest_state").is_in(list(states)))

    def num(c, t):
        return pl.col(c).cast(pl.Float64, strict=False).cast(t, strict=False).alias(c)

    reals = ["dep_delay", "arr_delay", "carrier_delay", "weather_delay", "nas_delay", "security_delay",
             "late_aircraft_delay"]
    flags = ["cancelled", "diverted", "dep_del15", "arr_del15"]
    # The delay flags may be absent (a cancelled flight has none), but one that is present must be 0 or 1.
    df = keep.with_columns(pl.all_horizontal(
        [_blank(c) | _flag(c).is_not_null() for c in ("dep_del15", "arr_del15")]).alias("flags_ok")).with_columns(
        pl.col("flight_date").str.to_date("%Y-%m-%d", strict=False), num("origin_id", pl.Int64),
        num("dest_id", pl.Int64),
        *[_flag(c).cast(pl.Boolean if c in ("cancelled", "diverted") else pl.Int16).alias(c) for c in flags],
        *[num(c, pl.Float64) for c in reals])
    key = ["flight_date", "carrier", "flight_number", "origin_id", "dest_id", "crs_dep_time"]
    ok = pl.all_horizontal(
        *[pl.col(c).is_not_null() for c in [*key, "cancelled", "diverted"]], pl.col("flags_ok"),
        pl.col("flight_date").dt.year() == year, pl.col("flight_date").dt.month() == month,
    ).fill_null(False) & ~pl.struct(key).is_duplicated()
    return df.filter(ok).drop("flags_ok"), df.filter(~ok).drop("flags_ok"), raw.height
