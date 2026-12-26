"""Task evidence projection and separately attributed external assessments."""
from __future__ import annotations

import hashlib
import json
import shlex
import sys
from pathlib import Path

from . import config, db, runner, scheduler, verify


def _match(path: Path, root: Path, digest: str) -> str:
    if not digest or len(digest) not in (16, 64):
        return "unknown"
    try:
        path = path.resolve()
        if not path.is_relative_to(root.resolve()) or not path.is_file():
            return "missing"
        with path.open("rb") as f:
            actual = hashlib.file_digest(f, "sha256").hexdigest()
    except (OSError, RuntimeError):
        return "missing"
    return "ok" if actual[:len(digest)] == digest else "mismatch"


def _command(args: list) -> tuple:
    parts = [str(a).strip('"') for a in args]
    if parts and parts[0] in ("python", "python3", sys.executable):
        parts[0] = "python"
    return tuple(parts)


def unmet(acceptance: str, checks: list[dict]) -> list[str]:
    """Compare recorded commands only. Never execute a stored string."""
    done = {_command(c["cmd"]) for c in checks if c.get("cmd") and c["state"] == "ok"}
    missing = []
    for line in acceptance.splitlines():
        if not line.strip():
            continue
        try:
            parts = shlex.split(line, posix=False)
        except ValueError:
            parts = []
        if not parts or _command(parts) not in done:
            missing.append(line)
    return missing


def _work(tid: str, rid: str | None) -> dict:
    with db.connect() as conn:
        row = conn.execute(
            "SELECT r.* FROM run r WHERE r.workspace_id=? AND r.task_id=?"
            " AND (? IS NULL OR r.id=?) AND COALESCE(NULLIF(r.kind,''),'work')='work'"
            " AND NOT EXISTS (SELECT 1 FROM event e WHERE e.run_id=r.id AND e.type='review.done')"
            " ORDER BY r.started_at DESC,r.rowid DESC LIMIT 1",
            (config.workspace_id(), tid, rid, rid),
        ).fetchone()
    if rid is not None and not row:
        raise KeyError("work run not found for task")
    return dict(row) if row else {}


def _reviews(tid: str, rid: str) -> list[dict]:
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT r.id,r.status,r.parent_run_id,r.kind,e.payload_json FROM run r"
            " LEFT JOIN event e ON r.id=e.run_id AND e.type='review.done'"
            " WHERE r.workspace_id=? AND r.task_id=? AND (r.kind='review' OR e.id IS NOT NULL)"
            " ORDER BY r.started_at,r.rowid,e.id",
            (config.workspace_id(), tid),
        ).fetchall()
    reviews = []
    for row in rows:
        result = json.loads(row["payload_json"] or "{}")
        if (result.get("target_run") or row["parent_run_id"]) != rid:
            continue
        reviews.append(dict(run_id=row["id"], status=row["status"], subject=result.get("subject"),
                            verdict=result.get("verdict") or "pending",
                            ok=row["status"] == "completed" and result.get("ok") is True,
                            summary=result.get("summary", "")[:1500]))
    return reviews


def read(tid: str, run_id: str | None = None, *, full_handoff: bool = False, catalog=None) -> dict:
    task = db.get_task(tid)
    if not task:
        raise KeyError("task not found")
    from . import project_context, work
    run = _work(tid, run_id)
    acceptance = task.get("acceptance") or ""
    out = dict(context_version=1, task_id=tid, task=task, revisions=db.task_revisions(task), run=None, checks=[], reviews=[],
               assessment_subject=None, assessments=[], handoff=None, artifacts=[], artifacts_truncated=False, active_writer=None, delivery="open",
               unmet=unmet(acceptance, []), next_actions=["inspect_requirements"])
    out["project_link"] = project_context.describe_link(tid, run, catalog=catalog)
    if not run:
        out["filing"] = work.filing(out)
        return out
    rid = run["id"]
    out["scheduling"] = scheduler.get(rid)
    selected = db.events_filtered(rid, ("dispatch.selected",))
    sources = db.events_filtered(rid, ("handoff.selected",))
    if sources:
        out["handoff_source"] = sources[-1]["payload"]
    if selected:
        out["dispatch"] = selected[-1]["payload"]
    checks = db.verification_checks([rid]).get(rid, [])
    subject = verify.subject(rid)
    for check in checks:
        path = check.get("path")
        if path:
            local = config.HOME / "runs" / rid
            check["integrity"] = _match(local / Path(path).name, local, check.get("sha256"))
        else:
            check["integrity"] = "unknown"
    artifacts = []
    for artifact in db.artifacts_for(rid):
        if artifact["kind"] != "file":
            continue
        state = _match(Path(artifact["path"]), Path(run["cwd"]), artifact["hash"])
        artifacts.append(dict(path=artifact["rel_path"] or artifact["path"], integrity=state,
                              digest=artifact["hash"]))
    truncated = bool(db.events_filtered(rid, ("artifacts.truncated",)))
    reviews = _reviews(tid, rid)
    holder = db.write_holder(run["cwd"])
    writer = holder.get("run_id") if holder.get("workspace_id") == config.workspace_id() else None
    handoff = runner.read_handoff(tid, rid)
    handoff_digest = (hashlib.sha256(handoff["text"].encode()).hexdigest()
                      if handoff["integrity"] == "ok" else None)
    handoff["text_length"] = len(handoff["text"])
    handoff["truncated"] = not full_handoff and handoff["text_length"] > 4000
    if handoff["truncated"]:
        handoff["text"] = handoff["text"][:4000]
    missing = unmet(acceptance, checks)
    mark = db.check_mark(checks)
    status = run["status"]
    if run.get("task_revision", 0) != task.get("revision", 0):
        delivery, action = "stale", "apply_revisions"
        missing = unmet(acceptance, [])
    elif status != "completed":
        delivery, action = status, "inspect_run"
    elif (any(x["integrity"] in ("missing", "mismatch") for x in artifacts + checks)
          or any(c["state"] == "stale" or (c.get("subject") and c["subject"] != subject) for c in checks)):
        delivery, action = "stale", "recheck_materials"
    elif any(c["state"] == "changed" for c in checks):
        delivery, action = "needs_review", "inspect_test_changes"
    elif mark == "red":
        delivery, action = "failed", "inspect_checks"
    elif reviews and (not reviews[-1]["ok"] or reviews[-1]["verdict"] != "accept"
                      or reviews[-1]["subject"] != subject):
        delivery, action = "needs_review", "inspect_review"
    elif not reviews and db.events_filtered(rid, ("review.required",)):
        delivery, action = "needs_review", "inspect_review"
    elif (mark != "ok" or missing or not acceptance.strip() or not artifacts or holder or truncated
          or not subject or any(not c.get("subject") for c in checks)
          or any(x["integrity"] != "ok" for x in artifacts + checks)):
        delivery, action = "unverified", "inspect_requirements"
    else:
        delivery, action = "verified", "inspect_evidence"
    # Hash the full handoff before preview truncation. A judgment is about
    # the inspected materials, not an unchanging property of the task ID.
    if (subject and not holder and not truncated and status in ("completed", "failed")
            and delivery != "stale" and (artifacts or handoff_digest)
            and all(x["integrity"] == "ok" for x in artifacts)
            and (not handoff["from_run_id"] or handoff_digest)):
        parts = [rid, status, subject, handoff_digest, checks, reviews]
        out["assessment_subject"] = hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()
    for event in db.events_filtered(rid, ("assessment.recorded",)):
        item = event["payload"]
        current = bool(out["assessment_subject"] and item.get("subject") == out["assessment_subject"])
        out["assessments"].append(dict(item, current=current, at=event["ts"]))
    latest = (out["assessments"] or [{}])[-1]
    if latest.get("current") and latest["verdict"] == "rejected" and delivery in ("verified", "unverified"):
        delivery, action = "needs_review", "inspect_assessment"
    try:
        usage = json.loads(run.get("usage_json") or "{}")
    except (TypeError, ValueError):
        usage = {}
    if not isinstance(usage, dict):
        usage = {}
    if (usage.get("tool_permission_denials") and delivery in ("verified", "unverified")
            and not (latest.get("current") and latest.get("verdict") == "accepted")):
        delivery, action = "needs_review", "inspect_tool_permissions"
    out.update(run={k: run.get(k) for k in ("id", "task_revision", "status", "route", "agent", "provider", "model",
                                            "started_at", "ended_at", "cwd", "error")},
               attempts=usage.get("attempts", []), timing=usage.get("timing"),
               checks=checks, reviews=reviews, artifacts=artifacts,
               handoff=handoff, active_writer=writer, artifacts_truncated=truncated,
               delivery=delivery, unmet=missing,
               next_actions=[action])
    out["filing"] = work.filing(out)
    return out


def assess(rid: str, body: dict) -> tuple[dict, bool]:
    """Record an explicitly attributed judgment. It can never grant a machine pass."""
    fields = {"request_id", "subject", "evidence_sha256", "source", "reason", "verdict"}
    if not isinstance(body, dict) or set(body) != fields or any(
        not isinstance(v, str) or not v.strip() for v in body.values()
    ):
        raise ValueError("invalid assessment fields")
    if body["source"] not in ("manual", "external") or body["verdict"] not in ("accepted", "rejected", "inconclusive"):
        raise ValueError("invalid assessment decision")
    for key in ("subject", "evidence_sha256"):
        if len(body[key]) != 64 or any(ch not in "0123456789abcdef" for ch in body[key]):
            raise ValueError(f"invalid {key}")
    run = db.get_run(rid)
    if not run:
        raise KeyError(rid)
    current = read(run["task_id"], rid)["assessment_subject"]
    with db.connect() as c:
        ident, first = db.claim_request(c, "assessment", {**body, "run_id": rid})
        if first:
            task = c.execute("SELECT revision FROM task WHERE id=? AND workspace_id=?",
                             (run["task_id"], config.workspace_id())).fetchone()
            if not task or task["revision"] != run["task_revision"] or current != body["subject"]:
                raise db.RequestConflict("assessment_subject_changed")
            data = {**body, "id": ident, "run_id": rid, "task_revision": run["task_revision"]}
            c.execute("INSERT INTO event(run_id,seq,type,payload_json,ts)"
                      " SELECT ?,COALESCE(MAX(seq),0)+1,'assessment.recorded',?,? FROM event WHERE run_id=?",
                      (rid, json.dumps(data, ensure_ascii=False), db.now(), rid))
            return data, True
        for event in db.events_filtered(rid, ("assessment.recorded",)):
            if event["payload"].get("id") == ident:
                return event["payload"], False
        raise db.RequestConflict("request_target_missing")
