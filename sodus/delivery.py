"""Read-only changeset and cost projection over existing task, run and artifact records."""
from __future__ import annotations

from collections import Counter, defaultdict
import hashlib
import json
import math
from pathlib import Path, PureWindowsPath

from . import db, ledger, task_context, verify


def _scope(value):
    path = PureWindowsPath(value)
    if not value or path.anchor or ".." in path.parts:
        raise ValueError("scope must be a relative file or directory")
    return path


def _cost_rows(run):
    usage = ledger.parse(run.get("usage_json"))
    attempts = usage.cost.attempts
    for number, attempt in enumerate(attempts or (usage.raw,), 1):
        # Aggregate usage describes the chosen attempt, never charge it a second time.
        money = ledger.parse(attempt)
        cost = money.cost
        amount = cost.amount
        if not ledger.number(amount) or not math.isfinite(amount) or amount < 0 or not cost.currency:
            amount = None
        tokens = attempt.get("tokens")
        if isinstance(tokens, dict):
            counters = ledger.parse(tokens).tokens
            tokens = counters.as_report() if counters.recorded() else None
        else:
            tokens = usage.tokens.as_report() if number == (len(attempts) or 1) and usage.tokens.recorded() else None
        yield dict(run_id=run["id"], attempt=number,
                   start=attempt.get("started_at") or run["started_at"],
                   end=attempt.get("ended_at") or run["ended_at"],
                   route=run["route"], provider=attempt.get("provider") or run["provider"],
                   model=attempt.get("reported_model") or None,
                   requested=attempt.get("requested_model") or attempt.get("model") or run["model"],
                   billing=attempt.get("billing") or "unknown", tokens=tokens,
                   status=attempt.get("status") or run["status"], amount=amount,
                   currency=cost.currency, basis=cost.basis or "unknown",
                   account_delta=attempt.get("meter_observed"), settlement=attempt.get("settlement"),
                   estimate_cny=attempt.get("estimate_cny"),
                   tiers=(attempt["receipt"].get("tiers") if isinstance(attempt.get("receipt"), dict) else None))


def _changeset(tid, scope):
    ctx = task_context.read(tid)
    head = (ctx.get("run") or {}).get("id")
    rows = db.list_runs(tid, limit=-1)
    checks = db.verification_checks([r["id"] for r in rows]) if rows else {}
    materials, current, outside = {}, set(), set()
    incomplete = False
    work = []
    for row in rows:
        rid = row["id"]
        if ((row.get("kind") or "work") != "work" or db.events_filtered(rid, ("review.done",))):
            continue
        work.append(dict(run_id=rid, revision=row["task_revision"], status=row["status"],
                         checks=db.check_mark(checks.get(rid, []))))
        if row["task_revision"] != ctx["task"]["revision"]:
            continue
        if db.events_filtered(rid, ("artifacts.truncated",)):
            incomplete = True
        root = Path(row["cwd"]).resolve()
        for a in db.artifacts_for(rid):
            if a["kind"] != "file":
                continue
            try:
                path = Path(a["path"]).resolve()
                rel = path.relative_to(root).as_posix()
            except (OSError, ValueError, RuntimeError):
                incomplete = True
                continue
            if scope and not any(PureWindowsPath(rel).is_relative_to(s) for s in scope):
                outside.add(rel)
            if rid == head:
                current.add(path)
            fingerprint = (rid,rel,a.get("hash"))
            materials[fingerprint] = (path,verify._digest(path))
    uncovered = {rel for (_,rel,_),(path,_) in materials.items() if path not in current}
    verdict = ctx["delivery"]
    if outside:
        verdict = "scope_violation"
    elif incomplete or uncovered:
        verdict = "incomplete_coverage"
    if any(r["status"] in ("queued","running","stalled") for r in rows):
        verdict = "in_progress"
    evidence = [tid, ctx["task"]["revision"], head, ctx.get("assessment_subject"),
                [(list(k),v[1]) for k,v in materials.items()], work, verdict]
    evidence.append([[a.get("id"),a.get("current"),a.get("verdict")] for a in ctx["assessments"]])
    digest = hashlib.sha256(json.dumps(evidence,sort_keys=True).encode()).hexdigest()
    summary = dict(task_id=tid, revision=ctx["task"]["revision"], latest=head, history=work,
                   delivery=ctx["delivery"], verdict=verdict, fingerprint=digest,
                   checks=[{k:x.get(k) for k in ("check_id","state","integrity","sha256","subject")}
                           for x in ctx["checks"]],
                   unmet_count=len(ctx["unmet"]), reviews=[{k:x.get(k) for k in ("run_id","verdict","ok")}
                                                            for x in ctx["reviews"]],
                   outside=sorted(outside), uncovered=sorted(uncovered), incomplete=incomplete,
                   next="inspect_scope" if outside else "recheck_materials" if incomplete or uncovered
                   else ctx["next_actions"][0])
    return summary, rows


@db.connection_scope()
def report(task_ids, scope=()):
    """One denominator per distinct requested goal. Never mix currencies or cost bases."""
    allowed = [_scope(s) for s in scope]
    tasks, attempts = [], []
    for tid in dict.fromkeys(task_ids):
        if not db.get_task(tid):
            raise ValueError("unknown task in this workspace")
        task, rows = _changeset(tid, allowed)
        tasks.append(task)
        for row in rows:
            attempts.extend(_cost_rows(row))
    amounts = defaultdict(Counter)
    missing = unsettled = 0
    only_metered = True
    for item in attempts:
        if item["settlement"] == "unconfirmed" or (item["account_delta"] == 0 and item["amount"]):
            unsettled += 1
        if item["amount"] is None:
            missing += 1
            continue
        amounts[item["currency"]][item["basis"]] += item["amount"]
        only_metered &= item["basis"] in ("metered","metered_request")
    accepted = sum(t["verdict"] == "verified" for t in tasks)
    per_verified = None
    if accepted and amounts and not missing and not unsettled and only_metered:
        per_verified = {k:round(sum(v.values()) / accepted, 10) for k,v in amounts.items()}
    digest = hashlib.sha256(json.dumps([sorted(t["fingerprint"] for t in tasks),
                                        sorted(str(s) for s in allowed)]).encode()).hexdigest()
    return dict(goals=len(tasks),accepted=accepted,tasks=tasks,fingerprint=digest,
                attempts=len(attempts),failed_attempts=sum(i["status"]=="failed" for i in attempts),
                unpriced=missing,by_currency=dict(amounts),per_verified=per_verified,
                coverage=dict(unsettled=unsettled, missing_tokens=sum(i["tokens"] is None for i in attempts)),
                receipts=attempts)
