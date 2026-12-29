from collections.abc import Sequence
from datetime import UTC, datetime
from importlib.util import find_spec
from pathlib import Path

import pytest

from jobs.update import STEPS, BackupStore, Status, UpdateRun, select_steps, single_run


def _run(*, full: bool, failing: set[str]) -> dict[str, Status]:
    steps = select_steps(full=full)
    codes = {tuple(step.command()): int(step.name in failing) for step in steps}

    def execute(command: Sequence[str]) -> int:
        return codes[tuple(command)]

    return {item.step.name: item.status for item in UpdateRun(steps, execute).results()}


def test_every_step_is_a_real_job_and_needs_only_earlier_steps() -> None:
    seen: set[str] = set()
    for step in STEPS:
        assert find_spec(step.args[0]) is not None
        assert set(step.needs) <= seen
        assert step.name not in seen
        seen.add(step.name)


def test_quick_run_never_depends_on_a_full_only_step() -> None:
    quick = {step.name for step in select_steps(full=False)}
    assert "sec" not in quick and "prices" not in quick
    assert all(set(step.needs) <= quick for step in select_steps(full=False))


def test_pack_is_built_last() -> None:
    assert select_steps(full=False)[-1].name == "pack"
    assert select_steps(full=True)[-1].name == "pack"


def test_failure_skips_the_whole_chain_and_nothing_else() -> None:
    status = _run(full=True, failing={"prices"})
    assert status["prices"] is Status.FAILED
    for name in ("prune", "valuation", "quant", "scores", "risk", "credit"):
        assert status[name] is Status.SKIPPED
    assert status["finra"] is Status.OK
    assert status["pack"] is Status.OK


def test_sec_failure_keeps_membership_but_reprices() -> None:
    status = _run(full=True, failing={"sec"})
    assert status["prune"] is Status.SKIPPED
    assert status["scores"] is Status.OK


def test_pack_is_not_rebuilt_on_old_rates() -> None:
    status = _run(full=False, failing={"fred"})
    assert status["regime"] is Status.SKIPPED
    assert status["pack"] is Status.SKIPPED


def test_second_run_is_refused_then_allowed(tmp_path: Path) -> None:
    lock = tmp_path / "update.lock"
    with single_run(lock):
        with pytest.raises(RuntimeError, match="already running"), single_run(lock):
            pass
    with single_run(lock):
        pass


def test_rotation_keeps_the_newest_and_ignores_other_files(tmp_path: Path) -> None:
    names = [f"market_agent_2026120{day}T000000Z.dump" for day in range(1, 6)]
    for name in [*names, "mine.dump"]:
        (tmp_path / name).touch()
    BackupStore(tmp_path, keep=2).rotate()
    assert sorted(path.name for path in tmp_path.iterdir()) == [*names[-2:], "mine.dump"]


def test_backup_goes_to_its_own_folder(tmp_path: Path) -> None:
    command = BackupStore(tmp_path).command(datetime(2026, 12, 29, 21, 5, tzinfo=UTC))
    assert command[-1] == str(tmp_path / "market_agent_20261229T210500Z.dump")
