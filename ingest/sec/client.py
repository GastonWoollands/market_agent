from __future__ import annotations

import json
import logging
import os
import time
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import BinaryIO
from zipfile import BadZipFile, ZipFile

import httpx

from ingest.retry import http_get, http_request
from ingest.sec.errors import SecError, SecHttpError, SecParseError
from ingest.sec.parse import (
    pad_cik,
    profile_from_submissions,
    tickers_from_payload,
    ttm_from_facts,
)
from ingest.yahoo.rate_limit import TokenBucket
from store.canonical import MetricTtm, SecProfile, SecTicker
from store.settings import REPO_ROOT

TICKERS_URL = "https://www.sec.gov/files/company_tickers_exchange.json"
FACTS_ZIP_URL = "https://www.sec.gov/Archives/edgar/daily-index/xbrl/companyfacts.zip"
FACTS_JSON_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"
log = logging.getLogger(__name__)
DEFAULT_CACHE = REPO_ROOT / "data" / "sec"
# A local copy older than this never stands in for a failed download on a refresh.
ZIP_MAX_AGE = timedelta(days=7)
ZIP_MIN_BYTES = 1_000_000
# A cut connection resumes where it stopped; give up after this many tries without new bytes.
DOWNLOAD_STALLS = 5
DOWNLOAD_TIMEOUT = 30.0
# SEC can swap the file while it is being read; start over with the new one this many times.
DOWNLOAD_RESTARTS = 3
# SEC serves at 1-5 MB/s on good days and about 33 KB/s per connection on bad ones (11 hours).
# Every minute the rest is projected at that minute's speed; beyond this it is not worth it.
DOWNLOAD_CHECK_SECONDS = 60.0
DOWNLOAD_MAX_REMAINING = 3600.0


class _FileChanged(SecHttpError):
    """SEC published a new bulk file while the old one was being downloaded."""


@dataclass(frozen=True)
class RemoteFile:
    """What SEC says about the bulk file now. `published` is Last-Modified, epoch seconds."""

    size: int
    published: float
    etag: str

    def matches(self, path: Path) -> bool:
        # A finished download carries SEC's date as its mtime, so no side file is needed.
        stat = path.stat()
        return stat.st_size == self.size and int(stat.st_mtime) == int(self.published)


class CompanyFactsArchive:
    """Read CIK JSON out of the official companyfacts.zip bulk file."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._zip = ZipFile(path)
        self._names = {Path(name).name.upper(): name for name in self._zip.namelist()}

    def close(self) -> None:
        self._zip.close()

    def __enter__(self) -> CompanyFactsArchive:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def load(self, cik: str) -> dict | None:
        padded = pad_cik(cik)
        for key in (f"CIK{padded}.JSON", f"{padded}.JSON"):
            name = self._names.get(key)
            if name is None:
                continue
            try:
                with self._zip.open(name) as handle:
                    payload = json.load(handle)
            except (BadZipFile, zlib.error) as exc:
                raise SecParseError(f"{padded}: damaged zip member") from exc
            if not isinstance(payload, dict):
                raise SecParseError(f"{padded}: zip member is not an object")
            return payload
        return None


def _opens_as_zip(path: Path) -> bool:
    try:
        with ZipFile(path):
            return True
    except (BadZipFile, OSError):
        return False


class SecClient:
    """Official EDGAR tickers + companyfacts. Do not scrape EDGAR HTML or add edgartools."""

    def __init__(
        self,
        user_agent: str,
        *,
        rate: float = 8.0,
        timeout: float = 60.0,
        client: httpx.Client | None = None,
        cache_dir: Path | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        ua = user_agent.strip()
        if not ua:
            raise SecError("SEC_USER_AGENT is missing")
        self._bucket = TokenBucket(rate=rate, burst=10)
        self._owns_client = client is None
        self._cache = cache_dir or DEFAULT_CACHE
        self._sleep = sleep
        self._clock = clock
        self._http = client or httpx.Client(
            timeout=timeout,
            follow_redirects=True,
            headers={
                "User-Agent": ua,
                "Accept-Encoding": "gzip, deflate",
                "Accept": "application/json, application/zip, */*",
            },
        )

    def close(self) -> None:
        if self._owns_client:
            self._http.close()

    def __enter__(self) -> SecClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def fetch_tickers(self, *, exchanges: list[str]) -> list[SecTicker]:
        payload = self._get_json(TICKERS_URL)
        return tickers_from_payload(payload, exchanges=exchanges)

    def ensure_facts_zip(self, *, refresh: bool = False, max_age: timedelta | None = None) -> Path:
        """Local bulk file, downloaded only when SEC has published a different one.

        When SEC cannot be reached, or would take hours, the local copy is used, unless it is
        older than `max_age`. Without `max_age` any copy will do, so a slow download is only
        abandoned for a recent one.
        """
        self._cache.mkdir(parents=True, exist_ok=True)
        path = self._cache / "companyfacts.zip"
        try:
            patient = max_age is None and not self._recent(path)
            for left in reversed(range(DOWNLOAD_RESTARTS)):
                remote = self._remote_zip()
                if not refresh and path.exists() and remote.matches(path):
                    break
                try:
                    self._download(remote, path, patient=patient)
                    break
                except _FileChanged:
                    if left == 0:
                        raise
                    log.info("companyfacts.zip changed during the download; starting over")
            return path
        except (SecHttpError, httpx.HTTPError, OSError) as exc:
            if isinstance(exc, SecHttpError) and exc.status_code == 429:
                raise
            if not _opens_as_zip(path):
                raise SecHttpError(f"companyfacts.zip download failed ({exc})") from exc
            age = time.time() - path.stat().st_mtime
            if max_age is not None and age > max_age.total_seconds():
                raise SecHttpError(
                    f"companyfacts.zip download failed ({exc}) and the local copy is too old"
                ) from exc
            log.warning("companyfacts.zip download failed (%s); using the local copy", exc)
            return path

    def fetch_companyfacts(self, cik: str) -> dict:
        padded = pad_cik(cik)
        payload = self._get_json(FACTS_JSON_URL.format(cik=padded))
        if not isinstance(payload, dict):
            raise SecParseError(f"{padded}: companyfacts is not an object")
        return payload

    def fetch_profile(self, cik: str) -> SecProfile:
        return profile_from_submissions(self._get_json(SUBMISSIONS_URL.format(cik=pad_cik(cik))))

    def metric_from_archive(
        self, archive: CompanyFactsArchive, cik: str, *, require_quarters: bool = False
    ) -> MetricTtm | None:
        payload = archive.load(cik)
        if payload is None:
            return None
        return ttm_from_facts(payload, require_quarters=require_quarters)

    def _get_json(self, url: str) -> object:
        try:
            response = http_get(self._http, self._bucket, url)
        except httpx.HTTPError as exc:
            raise SecHttpError(f"request failed ({exc.__class__.__name__})") from exc
        self._raise_http(response)
        try:
            return response.json()
        except ValueError as exc:
            raise SecParseError("response is not JSON") from exc

    @staticmethod
    def _recent(path: Path) -> bool:
        if not path.exists():
            return False
        return time.time() - path.stat().st_mtime <= ZIP_MAX_AGE.total_seconds()

    def _remote_zip(self) -> RemoteFile:
        response = http_request(self._http, self._bucket, "HEAD", FACTS_ZIP_URL, sleep=self._sleep)
        self._raise_http(response)
        try:
            remote = RemoteFile(
                size=int(response.headers["content-length"]),
                published=parsedate_to_datetime(response.headers["last-modified"]).timestamp(),
                etag=response.headers["etag"],
            )
        except (KeyError, ValueError) as exc:
            raise SecHttpError("companyfacts.zip: size, date or etag missing") from exc
        if remote.size < ZIP_MIN_BYTES:
            raise SecHttpError("companyfacts.zip: too small")
        return remote

    def _download(self, remote: RemoteFile, path: Path, *, patient: bool) -> None:
        """Fetch to a .part file, resuming cuts; replace `path` only with a complete zip."""
        tmp = path.with_suffix(".zip.part")
        try:
            with tmp.open("wb") as handle:
                self._fetch_ranges(remote, handle, patient=patient)
            if tmp.stat().st_size != remote.size:
                raise SecHttpError("companyfacts.zip: incomplete download")
            if not _opens_as_zip(tmp):
                raise SecHttpError("companyfacts.zip: not a valid zip")
            os.utime(tmp, (remote.published, remote.published))
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)

    def _fetch_ranges(self, remote: RemoteFile, handle: BinaryIO, *, patient: bool) -> None:
        stalls = 0
        checked_at, checked_bytes = self._clock(), 0
        while handle.tell() < remote.size:
            start = handle.tell()
            self._bucket.acquire()
            # If-Range: SEC answers 200 (not 206) when it swapped the file meanwhile.
            headers = {
                "Range": f"bytes={start}-",
                "If-Range": remote.etag,
                "Accept-Encoding": "identity",
            }
            error: Exception | None = None
            try:
                with self._http.stream(
                    "GET", FACTS_ZIP_URL, headers=headers, timeout=DOWNLOAD_TIMEOUT
                ) as response:
                    if response.status_code < 500:
                        self._raise_http(response)
                        if response.status_code != 206:
                            raise _FileChanged("companyfacts.zip changed during the download")
                        for chunk in response.iter_raw():
                            handle.write(chunk)
                            elapsed = self._clock() - checked_at
                            if patient or elapsed < DOWNLOAD_CHECK_SECONDS:
                                continue
                            done = handle.tell()
                            speed = (done - checked_bytes) / elapsed
                            if remote.size - done > speed * DOWNLOAD_MAX_REMAINING:
                                raise SecHttpError(
                                    f"companyfacts.zip too slow ({speed / 1024:.0f} KB/s)"
                                )
                            checked_at, checked_bytes = self._clock(), done
                    else:
                        error = SecHttpError(f"HTTP {response.status_code}")
            except httpx.HTTPError as exc:
                error = exc
            if handle.tell() > start:
                stalls = 0
                continue
            stalls += 1
            if stalls >= DOWNLOAD_STALLS:
                raise SecHttpError(f"companyfacts.zip stalled at {start} bytes ({error})")
            self._sleep(min(2**stalls, 30))

    def _raise_http(self, response: httpx.Response) -> None:
        if response.status_code == 429:
            raise SecHttpError("SEC rate limited", status_code=429)
        if response.status_code == 403:
            raise SecHttpError(
                "SEC forbidden — set SEC_USER_AGENT to 'MarketAgent you@real-email'",
                status_code=403,
            )
        if response.status_code >= 400:
            raise SecHttpError(f"HTTP {response.status_code}", status_code=response.status_code)
