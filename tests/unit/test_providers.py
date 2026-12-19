"""Source adapters against small synthetic files. No network."""
import io
import json
import zipfile

import httpx
import pytest

from airport_intel.infrastructure.providers import bts, noaa, socrata
from airport_intel.infrastructure.providers.http import (
    RawStore,
    SourceError,
    _check_host,
    fetch,
    unzip_member,
)


def zipped(**files: str) -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for n, t in files.items():
            z.writestr(n.replace("__", "."), t)
    return b.getvalue()


def t100(*rows: dict, drop: str | None = None) -> bytes:
    base = dict.fromkeys(bts.T100_FIELDS, "x") | {
        "DEPARTURES_SCHEDULED": "10.00", "DEPARTURES_PERFORMED": "9.00", "SEATS": "900.00",
        "PASSENGERS": "700.00", "DISTANCE": "3000.00", "ORIGIN_AIRPORT_ID": "1", "DEST_AIRPORT_ID": "2",
        "ORIGIN_STATE_ABR": "VT", "DEST_STATE_ABR": "MA", "AIRCRAFT_TYPE": "600", "AIRCRAFT_CONFIG": "1",
        "YEAR": "2025", "MONTH": "1", "CLASS": "F"}
    cols = [c for c in bts.T100_FIELDS if c != drop]
    lines = [",".join(cols)] + [",".join({**base, **r}[c] for c in cols) for r in rows]
    return zipped(Documentation__csv="a,b\n1,2\n", T_T100_SEGMENT_ALL_CARRIER__csv="\n".join(lines))


def test_t100_skips_documentation_and_the_other_states_rows():
    ok, bad, read = bts.parse_t100(t100({}, {"ORIGIN_STATE_ABR": "MA", "DEST_STATE_ABR": "VT"}), "VT", 2025)
    assert (read, ok.height, bad.height) == (2, 1, 0)
    assert ok["departures_performed"][0] == 9


@pytest.mark.parametrize("row", [{"SEATS": "-1"}, {"PASSENGERS": ""}, {"YEAR": "2023"}, {"MONTH": "13"},
                                 {"PASSENGERS": "1.6"}, {"DISTANCE": "far"}, {"DISTANCE": "-5"}])
def test_t100_quarantines_bad_rows_instead_of_zero_filling(row):
    ok, bad, _ = bts.parse_t100(t100({}, row), "VT", 2025)
    assert (ok.height, bad.height) == (1, 1)


def test_t100_keeps_rows_with_unknown_distance_as_null():
    ok, _, _ = bts.parse_t100(t100({"DISTANCE": ""}), "VT", 2025)
    assert ok["distance_miles"][0] is None


def test_schema_change_is_an_error():
    with pytest.raises(SourceError, match="SEATS"):
        bts.parse_t100(t100({}, drop="SEATS"), "VT", 2025)
    with pytest.raises(SourceError, match="VIEWSTATE"):
        bts.build_form("<html></html>", "VT", 2025)
    with pytest.raises(SourceError):
        socrata.parse_sfo(b'[{"other": 1}]')
    with pytest.raises(SourceError):
        noaa.parse_airports(b'[{"iataId": "BOS"}]')


def ontime(*rows: dict) -> bytes:
    base = dict.fromkeys(bts.ONTIME_COLUMNS, "") | {
        "FlightDate": "2025-01-02", "Reporting_Airline": "AA", "Flight_Number_Reporting_Airline": "1",
        "OriginAirportID": "1", "Origin": "LAX", "OriginState": "CA", "DestAirportID": "2", "Dest": "JFK",
        "DestState": "NY", "CRSDepTime": "0900", "Cancelled": "0.00", "Diverted": "0.00"}
    lines = [",".join(base)] + [",".join({**base, **r}.values()) for r in rows]
    return zipped(On_Time__csv="\n".join(lines))


def test_ontime_filters_states_and_quarantines_duplicates():
    body = ontime({"DepDel15": "1.00"}, {"CRSDepTime": "1000"}, {"CRSDepTime": "1000"}, {"OriginState": "TX"})
    ok, bad, read = bts.parse_ontime(body, {"CA"}, 2025, 1)
    assert (read, ok.height, bad.height) == (4, 1, 2)
    assert ok["dep_del15"][0] == 1 and ok["arr_del15"][0] is None


@pytest.mark.parametrize("row", [{"Cancelled": "2"}, {"Diverted": "0.5"}, {"DepDel15": "3"}, {"ArrDel15": "x"}])
def test_ontime_quarantines_flags_that_are_not_zero_or_one(row):
    ok, bad, _ = bts.parse_ontime(ontime({}, {"CRSDepTime": "1000", **row}), {"CA"}, 2025, 1)
    assert (ok.height, bad.height) == (1, 1)


def test_noaa_cache_is_not_reused_for_other_airports(tmp_path, monkeypatch):
    asked = []

    def fake_fetch(http, method, url, *, params):
        asked.append(params["ids"])
        return json.dumps([{"iataId": i[1:], "icaoId": i, "lat": 1, "lon": 2}
                           for i in params["ids"].split(",")]).encode()

    monkeypatch.setattr(noaa, "fetch", fake_fetch)
    store = RawStore(tmp_path)
    for ids in (["KBOS"], ["KLAX"], ["KBOS"]):
        assert list(noaa.parse_airports(noaa.fetch_airports(store, ids).read())) == [ids[0][1:]]
    assert asked == ["KBOS", "KLAX"]


@pytest.mark.parametrize("body", [b"<html>error</html>", b"PK\x03\x04broken", zipped(a__txt="x")])
def test_bad_zip(body):
    with pytest.raises(SourceError):
        unzip_member(body, lambda n: n.endswith(".csv"))


def mock(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True,
                        event_hooks={"request": [_check_host]})


def test_retry_honours_retry_after_then_succeeds():
    replies, waits = iter([httpx.Response(429, headers={"retry-after": "7"}), httpx.Response(503),
                           httpx.Response(200, content=b"ok")]), []
    assert fetch(mock(lambda r: next(replies)), "GET", "https://data.sf.gov/x", sleep=waits.append) == b"ok"
    assert waits == [7.0, 2.0]


def test_retry_is_bounded_and_permanent_errors_fail_at_once():
    calls = []
    with pytest.raises(SourceError, match="gave up after 4"):
        fetch(mock(lambda r: calls.append(1) or httpx.Response(503)), "GET", "https://data.sf.gov/x",
              sleep=lambda s: None)
    assert len(calls) == 4
    with pytest.raises(SourceError, match="404"):
        fetch(mock(lambda r: httpx.Response(404)), "GET", "https://data.sf.gov/x")


def test_redirect_to_a_private_host_is_blocked():
    c = mock(lambda r: httpx.Response(302, headers={"location": "https://169.254.169.254/latest"}))
    with pytest.raises(SourceError, match="not allowed"):
        fetch(c, "GET", "https://data.sf.gov/x")


def test_raw_store_ignores_a_tampered_file(tmp_path):
    s = RawStore(tmp_path)
    art = s.save("X", "p", "https://data.sf.gov", json.dumps([1]).encode(), "json")
    assert s.latest("X", "p").sha256 == art.sha256
    art.path.write_bytes(b"changed")
    assert s.latest("X", "p") is None
