import errno
import io
import itertools
import os
import time
from collections.abc import Callable, Iterator
from datetime import date, timedelta
from email.utils import formatdate
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import httpx
import pytest

from ingest.sec.client import DOWNLOAD_RESTARTS, DOWNLOAD_STALLS, SecClient
from ingest.sec.errors import SecHttpError
from jobs import ingest_sec
from jobs.ingest_sec import RunPlan, Tally, _current_facts, plan_run


def _plan(**overrides: object) -> RunPlan:
    args: dict[str, object] = {
        "rebuild": False,
        "fy_only": False,
        "members": 973,
        "tickers": None,
        "limit": None,
    }
    args.update(overrides)
    return plan_run(**args)  # type: ignore[arg-type]


def test_default_is_a_full_refresh_that_never_touches_membership() -> None:
    plan = _plan()
    assert plan == RunPlan("refresh", full=True, reads_zip=True)
    assert plan.dates_dataset is True
    assert plan.enforce_band is False


def test_only_a_full_rebuild_enforces_the_band() -> None:
    assert _plan(rebuild=True).enforce_band is True
    assert _plan(rebuild=True, tickers={"AAPL"}).enforce_band is False


def test_partial_and_fy_only_runs_do_not_date_the_dataset() -> None:
    assert _plan(tickers={"AAPL"}).dates_dataset is False
    assert _plan(limit=5).dates_dataset is False
    assert _plan(fy_only=True).dates_dataset is False


def test_a_full_refresh_reads_the_bulk_file_and_a_partial_one_does_not() -> None:
    assert _plan().reads_zip is True
    assert _plan(per_cik=True).reads_zip is False
    assert _plan(tickers={"AAPL"}).reads_zip is False
    assert _plan(limit=5).reads_zip is False
    assert _plan(tickers={"AAPL"}, zip_asked=True).reads_zip is True
    assert _plan(rebuild=True, tickers={"AAPL"}).reads_zip is True
    assert _plan(fy_only=True, per_cik=True).reads_zip is False


def test_contradictory_flags_and_an_empty_universe_are_rejected() -> None:
    with pytest.raises(RuntimeError, match="cannot be combined"):
        _plan(per_cik=True, zip_asked=True)
    with pytest.raises(RuntimeError, match="--rebuild"):
        _plan(members=0)
    assert _plan(members=0, rebuild=True, tickers={"AAPL"}).mode == "rebuild"


def test_mass_fetch_failures_block_the_data_date() -> None:
    assert Tally(listed=973, fetch_failed=40).fetch_ok_enough() is True
    assert Tally(listed=973, fetch_failed=600).fetch_ok_enough() is False
    assert Tally(listed=0).fetch_ok_enough() is False


def _zip_bytes(name: str) -> bytes:
    buffer = io.BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr(name, os.urandom(1_100_000))
    return buffer.getvalue()


NEW_ZIP = _zip_bytes("CIK0000000001.json")
OLD_BYTES = _zip_bytes("CIK0000000002.json")


class _CutStream(httpx.SyncByteStream):
    def __init__(self, body: bytes) -> None:
        self._body = body

    def __iter__(self) -> Iterator[bytes]:
        yield self._body
        raise httpx.ReadError("cut")


class FakeSec:
    """The bulk-file endpoint: HEAD, plus ranged GETs that can cut, stall or change."""

    def __init__(self, body: bytes = NEW_ZIP, *, cut_at: int | None = None) -> None:
        self.body = body
        self.cut_at = cut_at
        self.published = float(int(time.time()) - 86_400)
        self.head_status = 200
        self.get_status = 206
        self.starts: list[int] = []
        # What SEC publishes once the first download is cut, and how often it does so.
        self.swaps: list[bytes] = []
        self.version = 1

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.method == "HEAD":
            return httpx.Response(
                self.head_status,
                headers={
                    "content-length": str(len(self.body)),
                    "last-modified": formatdate(self.published, usegmt=True),
                    "etag": f'"v{self.version}"',
                },
            )
        start = int(request.headers["range"].removeprefix("bytes=").rstrip("-"))
        self.starts.append(start)
        if start and self.swaps:
            self.body = self.swaps.pop(0)
            self.version += 1
        if request.headers["if-range"] != f'"v{self.version}"':
            return httpx.Response(200, content=self.body)
        if self.get_status != 206:
            return httpx.Response(self.get_status)
        if self.cut_at is not None and start < self.cut_at:
            return httpx.Response(206, stream=_CutStream(self.body[start : self.cut_at]))
        return httpx.Response(206, stream=httpx.ByteStream(self.body[start:]))


def _sync(
    tmp_path: Path,
    sec: FakeSec,
    *,
    local_age_days: float | None = None,
    clock: Callable[[], float] = time.monotonic,
    **kwargs: object,
) -> Path:
    path = tmp_path / "companyfacts.zip"
    if local_age_days is not None:
        path.write_bytes(OLD_BYTES)
        stamp = time.time() - local_age_days * 86_400
        os.utime(path, (stamp, stamp))
    client = SecClient(
        "test test@example.com",
        cache_dir=tmp_path,
        client=httpx.Client(transport=httpx.MockTransport(sec)),
        sleep=lambda _seconds: None,
        clock=clock,
    )
    result = client.ensure_facts_zip(**kwargs)  # type: ignore[arg-type]
    assert not (tmp_path / "companyfacts.zip.part").exists()
    return result


def test_bulk_file_is_downloaded_once_per_sec_release(tmp_path: Path) -> None:
    sec = FakeSec()
    path = _sync(tmp_path, sec, local_age_days=0.1)
    assert path.read_bytes() == NEW_ZIP
    # The file carries SEC's date, which later dates the stored facts.
    assert path.stat().st_mtime == sec.published
    _sync(tmp_path, sec)
    assert sec.starts == [0]
    sec.published += 3_600
    _sync(tmp_path, sec)
    assert sec.starts == [0, 0]


def test_a_cut_download_resumes_where_it_stopped(tmp_path: Path) -> None:
    sec = FakeSec(cut_at=400_000)
    assert _sync(tmp_path, sec).read_bytes() == NEW_ZIP
    assert sec.starts == [0, 400_000]


@pytest.mark.parametrize("problem", ["head", "server", "changed", "not_a_zip"])
def test_a_failed_download_never_replaces_the_local_copy(tmp_path: Path, problem: str) -> None:
    sec = FakeSec(b"z" * 1_200_000 if problem == "not_a_zip" else NEW_ZIP)
    sec.head_status = 503 if problem == "head" else 200
    sec.get_status = {"server": 503, "changed": 200}.get(problem, 206)
    path = _sync(tmp_path, sec, local_age_days=2, max_age=timedelta(days=7))
    assert path.read_bytes() == OLD_BYTES
    if problem == "server":
        assert len(sec.starts) == DOWNLOAD_STALLS


def test_a_failed_download_without_a_usable_copy_raises(tmp_path: Path) -> None:
    sec = FakeSec()
    sec.head_status = 503
    with pytest.raises(SecHttpError):
        _sync(tmp_path, sec)
    with pytest.raises(SecHttpError, match="too old"):
        _sync(tmp_path, sec, local_age_days=78, max_age=timedelta(days=7))
    assert _sync(tmp_path, sec, local_age_days=78).read_bytes() == OLD_BYTES


def test_a_rate_limit_is_not_hidden_by_the_local_copy(tmp_path: Path) -> None:
    sec = FakeSec()
    sec.head_status = 429
    with pytest.raises(SecHttpError) as caught:
        _sync(tmp_path, sec, local_age_days=1)
    assert caught.value.status_code == 429


@pytest.mark.parametrize(
    ("bulk", "stored", "source"),
    [
        (date(2026, 9, 30), date(2026, 9, 30), "bulk"),
        (date(2026, 9, 30), None, "bulk"),
        (date(2026, 6, 30), date(2026, 9, 30), "live"),
        (None, date(2026, 9, 30), "live"),
        ("absent", None, "live"),
    ],
)
def test_bulk_facts_never_replace_a_newer_stored_quarter(
    monkeypatch: pytest.MonkeyPatch, bulk: object, stored: date | None, source: str
) -> None:
    def parse(payload: dict, *, require_quarters: bool) -> object:
        return payload["as_of"] and SimpleNamespace(as_of=payload["as_of"])

    monkeypatch.setattr(ingest_sec, "ttm_from_facts", parse)
    entry = None if bulk == "absent" else {"as_of": bulk, "from": "bulk"}
    archive = SimpleNamespace(load=lambda _cik: entry)
    live = {"as_of": date(2026, 9, 30), "from": "live"}
    client = SimpleNamespace(fetch_companyfacts=lambda _cik: live)
    tally = Tally()
    facts = _current_facts(client, archive, "1", "AAPL", stored, tally)
    assert facts is not None
    assert facts[0]["from"] == source
    assert tally.refetched == ([] if source == "bulk" else ["AAPL"])
    assert tally.failures == []


def test_a_file_swapped_during_the_download_is_fetched_again(tmp_path: Path) -> None:
    newer = _zip_bytes("CIK0000000003.json")
    sec = FakeSec(cut_at=400_000)
    sec.swaps = [newer]
    path = _sync(tmp_path, sec, local_age_days=40)
    assert path.read_bytes() == newer
    assert sec.starts == [0, 400_000, 0, 400_000]


def test_endless_swaps_stop_and_keep_the_local_copy(tmp_path: Path) -> None:
    sec = FakeSec(cut_at=400_000)
    sec.swaps = [NEW_ZIP] * 10
    assert _sync(tmp_path, sec, local_age_days=2).read_bytes() == OLD_BYTES
    assert sec.starts == [0, 400_000] * DOWNLOAD_RESTARTS


def test_a_full_disk_keeps_the_local_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def full_disk(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(SecClient, "_fetch_ranges", full_disk)
    assert _sync(tmp_path, FakeSec(), local_age_days=2).read_bytes() == OLD_BYTES
    (tmp_path / "companyfacts.zip").unlink()
    # The job catches SecHttpError and asks name by name.
    with pytest.raises(SecHttpError, match="No space left"):
        _sync(tmp_path, FakeSec())


def test_a_damaged_local_copy_is_not_used(tmp_path: Path) -> None:
    path = tmp_path / "companyfacts.zip"
    path.write_bytes(OLD_BYTES[:-100])
    sec = FakeSec()
    sec.head_status = 503
    with pytest.raises(SecHttpError):
        _sync(tmp_path, sec, max_age=timedelta(days=7))


def test_a_name_asked_directly_after_the_bulk_file_skips_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    quarter = date(2026, 9, 30)
    monkeypatch.setattr(
        ingest_sec,
        "ttm_from_facts",
        lambda payload, *, require_quarters: SimpleNamespace(as_of=quarter),
    )
    archive = SimpleNamespace(load=lambda _cik: {"from": "bulk"})
    client = SimpleNamespace(fetch_companyfacts=lambda _cik: {"from": "amended"})
    tally = Tally(newer_than_bulk=frozenset({"AAPL"}))
    # Same quarter in both, so only the record of the direct request tells them apart.
    amended = _current_facts(client, archive, "1", "AAPL", quarter, tally)
    other = _current_facts(client, archive, "2", "MSFT", quarter, tally)
    assert amended is not None and amended[0]["from"] == "amended"
    assert other is not None and other[0]["from"] == "bulk"
    # Recorded again, so the next run on the same file does not undo it either.
    assert tally.direct == ["AAPL"]
    assert ingest_sec._fetch(client, archive, "1", "AAPL", tally) == {"from": "amended"}


@pytest.mark.parametrize(
    ("max_age", "local_age_days", "gives_up"),
    [
        (timedelta(days=7), 2, True),  # refresh, usable copy
        (None, 2, True),  # rebuild, recent copy
        (None, 40, False),  # rebuild, only an old copy: wait for the new file
    ],
)
def test_a_crawling_download_is_abandoned_for_a_recent_copy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    max_age: timedelta | None,
    local_age_days: float,
    gives_up: bool,
) -> None:
    # Each read advances the clock past a check, at a speed that leaves hours to go.
    monkeypatch.setattr("ingest.sec.client.DOWNLOAD_MAX_REMAINING", 60.0)
    clock = itertools.count(0.0, 61.0)
    path = _sync(
        tmp_path,
        FakeSec(cut_at=100_000),
        local_age_days=local_age_days,
        clock=lambda: next(clock),
        max_age=max_age,
    )
    assert path.read_bytes() == (OLD_BYTES if gives_up else NEW_ZIP)
