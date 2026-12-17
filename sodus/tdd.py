"""TDD pipeline: a failing test first, then an implementation that turns it green.

The acceptance signal is the test runner's exit code, not an agent's claim.
The writer and the implementer are different agents so the test is not tailor-made
for the implementation.

Every verification result is persisted (artifact + event) so the red/green story
survives the terminal. `review=True` adds a third agent that reads the evidence
and reports findings; its verdict can downgrade the task, never upgrade it.
"""

from __future__ import annotations

from pathlib import Path

from . import config, db, verify, lifecycle
from . import review as review_mod
from .runner import RUNNER

WRITER_NOTE = """只写测试，不实现功能。

要求：
- 新增或修改测试文件，覆盖任务的验收标准。
- 测试当前必须是失败的（因为功能还没实现）。
- 不要修改任何生产代码。
- 结束时说明：加了哪个测试、断言什么、为什么现在会失败。
"""

IMPL_NOTE = """让现有测试通过。

要求：
- 只改生产代码，不要修改测试文件；改测试视为作弊。
- 下面是最近一次测试失败输出，先读懂再动手：

{failure}
"""


def plan(cwd: Path, test_cmd: str = "") -> dict:
    found = verify.detect(cwd)
    if test_cmd:
        return {"cmd": test_cmd.split(), "kind": "custom", "reason": "explicit --test"}
    if not found:
        return {}
    return found


def run_tdd(
    task_id: str,
    cwd: Path,
    writer: str = "",
    impl: str = "",
    test_cmd: str = "",
    retries: int = 2,
    dry_run: bool = False,
    review: bool = False,
    reviewer: str = "",
    on_run=None,
    cancelled=None,
) -> dict:
    from .jobs import wait_for_worker

    cwd = Path(cwd).resolve()
    detected = plan(cwd, test_cmd)
    if not detected:
        return {"ok": False, "stage": "detect", "error": f"no test runner detected in {cwd}"}

    writer = writer or config.planner_route()
    impl = impl or config.default_route()
    cmd = detected["cmd"]
    result = {
        "ok": False,
        "stage": "detect",
        "cmd": cmd,
        "kind": detected.get("kind"),
        "reason": detected.get("reason"),
        "runs": [],
        "review": None,
    }
    if dry_run:
        result["stage"] = "dry_run"
        steps = [
            {"agent": writer, "role": "write failing test"},
            {"step": "verify", "expect": "fail"},
        ]
        steps += [{"agent": impl, "role": "implement", "retries": retries}]
        steps += [{"step": "verify", "expect": "pass"}]
        if review:
            steps += [{"agent": reviewer or f"not {impl}", "role": "review findings"}]
        result["planned"] = steps
        return result

    if retries < 0:
        raise ValueError("retries must be nonnegative")

    initial = verify.test_file_hashes(cwd)
    # 1. writer adds a failing test
    run = RUNNER.start(task_id, writer, str(cwd), note=WRITER_NOTE, verify_run=False)
    if on_run:
        on_run(run["id"])
    result["runs"].append(run["id"])
    db.append_event(run["id"], db.next_seq(run["id"]), "pipeline.managed", {"role": "writer"})
    result["stage"] = "writer"
    if not wait_for_worker(run["id"], task_id, result, cancelled):
        result["stage"] = "writer_failed"
        return result

    red = verify.run(cmd, cwd)
    changed_by_writer = verify.changed_tests(initial, cwd)
    red["expected_failure"] = verify.expected_red(red, detected.get("kind"), changed_by_writer)
    red_ev = verify.persist(run["id"], task_id, "red" if red["expected_failure"] else "invalid_red", red, note=f"after writer {writer}")
    result["red"] = red
    result["red_artifact"] = red_ev.get("path")
    if not red["expected_failure"]:
        result["stage"] = "red_unexpected_pass" if red["ok"] else "red_invalid"
        result["error"] = "expected a failing test; check the test command and dependencies"
        db.update_task(task_id, status="failed")
        return result

    hashes_before = verify.test_file_hashes(cwd)

    # 2. implementer turns it green
    last = red
    parent = run["id"]
    impl_run_id = ""
    for attempt in range(retries + 1):
        if cancelled and cancelled():
            return dict(result, error="pipeline cancelled")
        note = IMPL_NOTE.format(failure=last["tail"][-1500:])
        impl_run = RUNNER.start(task_id, impl, str(cwd), note=note, parent_run_id=parent, verify_run=False)
        if on_run:
            on_run(impl_run["id"])
        impl_run_id = impl_run["id"]
        result["runs"].append(impl_run_id)
        db.append_event(impl_run_id, db.next_seq(impl_run_id), "pipeline.managed", {"role": "impl"})
        parent = impl_run_id
        result["stage"] = f"impl_{attempt + 1}"
        if not wait_for_worker(impl_run_id, task_id, result, cancelled):
            return result
        if review:
            db.append_event(impl_run_id, db.next_seq(impl_run_id), "review.required", {"source": "tdd"})
        last = verify.measured(impl_run_id, cmd, cwd)
        phase = "green" if last["ok"] else f"impl{attempt + 1}"
        green_ev = verify.persist(impl_run_id, task_id, phase, last, note=f"attempt {attempt + 1}")
        if last["ok"]:
            result["green_artifact"] = green_ev.get("path")
        changed = verify.changed_tests(hashes_before, cwd)
        if changed or last["ok"]:
            break

    if cancelled and cancelled():
        return dict(result, error="pipeline cancelled")
    result["tests_changed"] = changed
    if changed and impl_run_id:
        db.append_event(
            impl_run_id,
            db.next_seq(impl_run_id),
            "verify.tests_changed",
            {"files": changed},
        )

    if changed:
        db.update_task(task_id, status="needs_review")
        return dict(result, stage="tests_changed", error="test baseline changed")
    result["green"] = last
    result["ok"] = last["ok"]
    result["stage"] = "green" if last["ok"] else "retry_exhausted"
    work = db.get_run(impl_run_id)
    status = lifecycle.task_state({}, [work], verify="pass" if last["ok"] else "red")
    db.update_task(task_id, status="needs_review" if review and result["ok"] else status)

    # 3. optional review by a different agent
    if review and result["ok"]:
        try:
            rev = review_mod.run_review(impl_run_id, by=reviewer, scope="task", on_run=on_run)
        except (ValueError, RuntimeError) as exc:
            rev = {"ok": False, "error": str(exc)}
        result["review"] = rev
        if cancelled and cancelled():
            return dict(result, ok=False, error="pipeline cancelled")
        if not rev.get("ok") or rev.get("verdict") != "accept":
            return dict(result, ok=False, stage="needs_review", error=rev.get("error") or "review not accepted")
        db.update_task(task_id, status=status)

    return result
