"""Bounded downloads with an on-disk cache. Only allow-listed public hosts are contacted."""
from __future__ import annotations

import hashlib
import io
import json
import time
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx

ALLOWED_HOSTS = {"www.transtats.bts.gov", "transtats.bts.gov", "data.sf.gov", "aviationweather.gov",
                 "taf.faa.gov"}
MAX_BYTES = 200 * 1024 * 1024
MAX_UNZIPPED = 1024 * 1024 * 1024
TRANSIENT = {429, 500, 502, 503, 504}


class SourceError(RuntimeError):
    """The source could not be fetched or did not have the expected shape."""


@dataclass(frozen=True)
class Artifact:
    source_id: str
    partition: str
    url: str
    path: Path
    sha256: str
    retrieved_at: datetime
    from_cache: bool

    def read(self) -> bytes:
        return self.path.read_bytes()


def _check_host(request: httpx.Request) -> None:
    if request.url.scheme != "https" or request.url.host not in ALLOWED_HOSTS:
        raise SourceError(f"Host not allowed: {request.url.host}")


def client() -> httpx.Client:
    # The hook also runs for every redirect hop.
    return httpx.Client(timeout=httpx.Timeout(180, connect=20), follow_redirects=True, max_redirects=3,
                        headers={"User-Agent": "airport-intelligence/0.1"},
                        event_hooks={"request": [_check_host]})


def fetch(http: httpx.Client, method: str, url: str, *, attempts: int = 4, sleep=time.sleep, **kw) -> bytes:
    """Retry transient failures with bounded backoff, honouring Retry-After."""
    last = "unknown"
    for attempt in range(attempts):
        delay = 2.0 ** attempt
        try:
            with http.stream(method, url, **kw) as r:
                if r.status_code in TRANSIENT:
                    last = f"HTTP {r.status_code}"
                    ra = r.headers.get("retry-after", "")
                    delay = min(float(ra), 60) if ra.isdigit() else delay
                elif r.status_code != 200:
                    raise SourceError(f"{urlsplit(url).hostname}: HTTP {r.status_code}")
                else:
                    buf = bytearray()
                    for chunk in r.iter_bytes():
                        buf += chunk
                        if len(buf) > MAX_BYTES:
                            raise SourceError("Response is larger than the allowed size")
                    return bytes(buf)
        except httpx.TransportError as e:
            last = type(e).__name__
        if attempt < attempts - 1:
            sleep(delay)
    raise SourceError(f"{urlsplit(url).hostname}: gave up after {attempts} attempts ({last})")


class RawStore:
    """Immutable raw files named by content hash, plus a pointer to the latest one per partition."""

    def __init__(self, root: Path):
        self.root = root

    def latest(self, source_id: str, partition: str) -> Artifact | None:
        meta = self.root / source_id / f"{partition}.json"
        if not meta.exists():
            return None
        m = json.loads(meta.read_text())
        path = self.root / source_id / m["file"]
        if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != m["sha256"]:
            return None
        return Artifact(source_id, partition, m["url"], path, m["sha256"],
                        datetime.fromisoformat(m["retrieved_at"]), True)

    def save(self, source_id: str, partition: str, url: str, body: bytes, ext: str) -> Artifact:
        sha = hashlib.sha256(body).hexdigest()
        folder = self.root / source_id
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{partition}-{sha[:12]}.{ext}"
        path.write_bytes(body)
        now = datetime.now(UTC)
        (folder / f"{partition}.json").write_text(json.dumps(
            {"url": url, "file": path.name, "sha256": sha, "retrieved_at": now.isoformat()}, indent=1))
        return Artifact(source_id, partition, url, path, sha, now, False)


def unzip_member(body: bytes, predicate) -> bytes:
    if body[:4] != b"PK\x03\x04":
        raise SourceError("Expected a ZIP file")
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as z:
            names = [i for i in z.infolist() if predicate(Path(i.filename).name)]
            if len(names) != 1:
                raise SourceError(f"Expected one matching file in ZIP, found {len(names)}")
            if names[0].file_size > MAX_UNZIPPED:
                raise SourceError("Unzipped file is larger than the allowed size")
            return z.read(names[0])
    except zipfile.BadZipFile as e:
        raise SourceError("Corrupt ZIP file") from e
