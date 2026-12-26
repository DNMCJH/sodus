"""Find Sodus work across roots without importing chats or rewriting execution facts."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from collections import Counter, defaultdict

from . import config, db, project_context as projects, task_context


def _digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def _subject(ctx):
    handoff = ctx["handoff"] or {}
    return _digest(
        [
            ctx["task_id"],
            ctx["task"]["revision"],
            ctx["task"]["status"],
            ctx["run"],
            ctx["assessment_subject"],
            ctx["assessments"],
            ctx["delivery"],
            ctx["checks"],
            ctx["reviews"],
            ctx["artifacts"],
            ctx["artifacts_truncated"],
            handoff.get("integrity"),
            handoff.get("from_run_id"),
            ctx["project_link"],
        ]
    )


def filing(ctx):
    """Evaluate saved intent against the live delivery. An old run cannot hide a new one."""
    tid, ws = ctx["task_id"], config.workspace_id()
    rid = (ctx["run"] or {}).get("id")
    with db.connect() as c:
        history = [
            dict(row)
            for row in c.execute(
                "SELECT seq,run_id,revision,subject,action,reason,next_step,due_at,created_at"
                " FROM task_filing WHERE task_id=? AND workspace_id=? ORDER BY seq",
                (tid, ws),
            )
        ]
        state = dict(state="active", history=history, resurfaced=None, reopened_because=None)
        if not history:
            return state
        if task_context._work(tid, None).get("id") != rid:
            return dict(state="historical", history=[], resurfaced=None)
        head = history[-1]
        if head["action"] == "restore":
            return state
        if head["subject"] != _subject(ctx):
            state["resurfaced"] = "changed"
            if ctx["task"]["revision"] != head["revision"]:
                state["reopened_because"] = "requirements"
            elif rid != head["run_id"]:
                state["reopened_because"] = "new_run"
            else:
                state["reopened_because"] = "evidence_or_project"
        elif ctx["active_writer"] or db.task_busy(c, tid, ws):
            state["resurfaced"] = "busy"
        elif head["action"] == "defer" and db.now() >= head["due_at"]:
            state["resurfaced"] = "due"
        else:
            state["state"] = "archived" if head["action"] in ("archive","elsewhere") else "deferred"
        return state


def change(tid, action, *, reason, next_step="", due_at=None, apply=""):
    """Local-only compare-and-set. The preview binds the requested action and its evidence."""
    if os.environ.get("SODUS_ROLE") == "worker" or os.environ.get("SODUS_DEPTH", "0") != "0":
        raise ValueError("recursion_denied")
    if not tid or action not in ("archive", "elsewhere", "restore", "defer") or not reason.strip():
        raise ValueError("provide one task, an action and a reason")
    if max(len(reason), len(next_step)) > 1000:
        raise ValueError("reason and next step are limited to 1000 characters each")
    if action == "defer":
        if not next_step.strip() or not due_at or not db.now() < due_at < 253402214400:
            raise ValueError("defer requires a future date and a next step")
    elif due_at is not None:
        raise ValueError("only deferred tasks have a due date")
    ws = config.workspace_id()
    with db.connect() as c:
        if apply:
            c.execute("BEGIN IMMEDIATE")
        if not db.get_task(tid):
            raise ValueError("unknown task in this workspace")
        ctx = task_context.read(tid)
        if ctx["active_writer"] or db.task_busy(c, tid, ws):
            raise ValueError("task_busy")
        info = ctx["filing"]
        if (action == "restore" and info["state"] == "active") or (
            action != "restore" and info["state"] != "active"
        ):
            raise ValueError("task visibility changed; inspect the current task first")
        rid = (ctx["run"] or {}).get("id")
        revision = ctx["task"]["revision"]
        rows, links = projects._facts(0, float("inf"), connection=c, subject=tid)
        cache, catalog = {}, projects._catalog()
        owners = Counter(projects._attribution(r, links, catalog, cache)[0] for r in rows)
        data = (ws, tid, rid, revision, _subject(ctx), action, reason, next_step, due_at)
        preview = _digest([data, owners, (info["history"] or [{}])[-1].get("seq")])
        if apply:
            if preview != apply:
                raise ValueError("preview changed; inspect the current task first")
            c.execute(
                "INSERT INTO task_filing(workspace_id,task_id,run_id,revision,subject,action,"
                "reason,next_step,due_at,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (*data, db.now()),
            )
        return dict(
            task_id=tid,
            run_id=rid,
            revision=revision,
            action=action,
            delivery=ctx["delivery"],
            previous=info["state"],
            runs_by_project=dict(owners),
            reason=reason,
            next_step=next_step,
            due_at=due_at,
            preview=preview,
            applied=bool(apply),
            undo="restore" if action != "restore" else info["history"][-1]["action"],
        )


def _session(row):
    sid = projects._session(row)
    if not sid:
        return None
    return "session-" + _digest([config.workspace_id(), *sid])[:24]


def _card(task, rows, ctx, historical, source, *, private=False):
    # Titles can be synthesized from a prompt. Only include explicitly distinct labels.
    title = task["title"] or ""
    if private or title == (task["goal"] or "")[:60]:
        title = ""
    run = ctx["run"] or {}
    info = ctx["filing"]
    last = (info["history"] or [{}])[-1]
    assessment = (ctx["assessments"] or [{}])[-1]
    decision = (
        {k: assessment.get(k) for k in ("id", "source", "verdict", "current")}
        if assessment
        else None
    )
    action = ctx["next_actions"][0]
    if historical:
        action = "inspect_history"
    elif info["state"] != "active":
        action = info["state"]
    elif info["resurfaced"] == "due":
        action = "resume_deferred"
    elif ctx["delivery"] == "verified" or (
        ctx["delivery"] == "unverified"
        and assessment.get("current")
        and assessment.get("verdict") == "accepted"
    ):
        action = "review_closure"
    sessions = {}
    for r in rows:
        key = _session(r)
        if key:
            entry = sessions.setdefault(key, dict(key=key, harness=projects._session(r)[0], runs=0))
            entry["runs"] += 1
            entry["run_id"] = r["id"]
    return dict(
        task_id=task["id"],
        title=title[:120],
        revision=ctx["task"]["revision"],
        started_at=run.get("started_at"),
        project=ctx["project_link"]["project"],
        run_id=run.get("id"),
        runs=len(rows),
        sessions=list(sessions.values()),
        attribution=source,
        status=run.get("status"),
        delivery=ctx["delivery"],
        historical=historical,
        state="historical" if historical else info["state"],
        resurfaced=None if historical else info["resurfaced"],
        reopened_because=None if historical else (info.get("reopened_because") or info["resurfaced"]),
        feedback=None if historical else last.get("action"),
        next=action,
        next_step=(
            last.get("next_step", "")
            if not (private or historical or info["resurfaced"] == "changed")
            else ""
        ),
        due_at=last.get("due_at") if not historical else None,
        assessment=decision,
        evidence=dict(
            files=len(ctx["artifacts"]),
            truncated=ctx["artifacts_truncated"],
            checks=len(ctx["checks"]),
            reviews=len(ctx["reviews"]),
            unmet=len(ctx["unmet"]),
            handoff=(ctx["handoff"] or {}).get("integrity"),
        ),
        inspect=dict(task_id=task["id"], **({"run_id": run["id"]} if run else {})),
    )


def describe(item):
    """User-facing labels. Keep durable IDs, evidence fields and verdicts in the structured result."""
    action = {
        "inspect_history": "这是历史记录，请先核对最新进度", "review_closure":"核对收尾",
        "archived":"已归档", "deferred":"已延期", "resume_deferred":"延期已到，核对下一步",
        "inspect_run":"查看执行情况", "recheck_materials":"复查文件与检查结果",
        "apply_revisions":"对照最新要求", "inspect_test_changes":"复核测试改动",
        "inspect_checks":"查看失败的检查", "inspect_review":"核对复核意见",
        "inspect_assessment":"核对外部验收", "inspect_requirements":"核对验收条件",
        "inspect_tool_permissions":"核对被拒的工具与实际产物",
        "inspect_evidence":"查看验收依据",
    }.get(item["next"], "查看任务详情")
    status = {
        "open":"未开始", "queued":"排队中", "running":"进行中", "stalled":"进度停滞",
        "stale":"依据已变化", "failed":"未通过", "unverified":"尚未通过自动验收",
        "verified":"自动验收通过", "needs_review":"需要复核",
    }.get(item["delivery"], "需要核对")
    if item.get("feedback") == "elsewhere" and item["state"] == "archived":
        status = "已在别处完成 · 原记录" + status
    cause = {
        "requirements":"要求已更新", "new_run":"有新的执行记录",
        "evidence_or_project":"验收材料或项目归属有变化", "due":"已到提醒时间", "busy":"任务重新开始",
    }.get(item.get("reopened_because"))
    if cause:
        action = cause + " · " + action
    last = item.get("assessment")
    if last:
        sources = {"manual":"人工", "external":"外部"}
        results = {"accepted":"接受", "rejected":"拒绝", "inconclusive":"尚无结论"}
        status += " · " + sources.get(last.get("source"),"") + "验收" + results.get(last.get("verdict"),"待核对")
        if not last.get("current"):
            status += "（已过期）"
    if item["next_step"]:
        action += " · " + item["next_step"]
    return dict(title=item["title"] or "未命名任务", state=status, next=action)


def _brief(result):
    """One read and no implicit choice from a partial page or a historical run."""
    items = result["items"]
    if result["match"] == "shared" or len(items) > 1 or result["next_offset"] is not None:
        return dict(match="ambiguous", next="choose_task")
    if not items:
        return dict(match="missing", next="check_scope")
    row = items[0]
    if row["historical"]:
        return dict(match="historical", next="inspect_history")
    evidence = row["evidence"]
    judgment = row.get("assessment") or {}
    return dict(match="unique", inspect=row["inspect"], revision=row["revision"],
                delivery=row["delivery"], verified=row["delivery"] == "verified",
                external=judgment.get("verdict") if judgment.get("current") else None,
                evidence=evidence, next=row["next"], display=describe(row))


def read(
    *,
    project="",
    cwd="",
    directory_root="",
    task_id="",
    session="",
    query="",
    view="active",
    limit=10,
    offset=0,
    unassigned=False,
    brief=False,
):
    if type(brief) is not bool or (brief and (unassigned or offset or view != "all")):
        raise ValueError("brief requires an unfiltered first page including archived work")
    if unassigned and (
        not (query.strip() or session)
        or os.environ.get("SODUS_ROLE") == "worker"
        or os.environ.get("SODUS_DEPTH", "0") != "0"
    ):
        raise ValueError("local unassigned lookup requires --query or --session")
    if sum(bool(v) for v in (project, cwd, task_id, unassigned)) != 1:
        raise ValueError("choose a project, cwd or exact task ID")
    if cwd and not os.path.isabs(cwd):
        raise ValueError("cwd must be absolute")
    if directory_root:
        root = Path(os.path.normpath(directory_root))
        if (not cwd or not root.is_absolute() or root == root.parent
                or not Path(os.path.normpath(cwd)).is_relative_to(root)):
            raise ValueError("invalid directory scope")
    if view not in ("active", "archived", "deferred", "all"):
        raise ValueError("invalid work view")
    if type(limit) is not int or not 1 <= limit <= 50 or type(offset) is not int or offset < 0:
        raise ValueError("invalid work page")
    catalog = projects._catalog()
    key = projects._by_name(catalog, project) if project else projects._match(catalog, cwd)
    result = dict(
        work_version=1,
        project=projects._public(catalog[key]) if key in catalog else None,
        match="task" if task_id else "assigned" if key in catalog else key,
        view=view,
        items=[],
        next_offset=None,
    )
    local = bool(directory_root and key == "unassigned" and not task_id and not unassigned)
    if local:
        # Exact index keys only. Never open a caller-supplied directory or scan its children.
        locations = {root, Path(os.path.normpath(cwd))}
        result["match"] = "directory"
    elif not task_id and not unassigned and key not in catalog:
        if brief:
            result["brief"] = _brief(result)
        return result
    ws = config.workspace_id()
    with db.connect() as c:
        c.execute("BEGIN")
        tasks = c.execute(
            "SELECT t.id,t.title,substr(t.goal,1,60) AS goal,t.revision,t.created_at,"
            " s.workspace AS origin,e.payload_json AS origin_info FROM task t"
            " LEFT JOIN session s ON s.id=t.session_id AND s.workspace_id=t.workspace_id"
            " LEFT JOIN event e ON e.run_id=t.id AND e.type='task.origin' AND e.seq=1"
            " WHERE t.workspace_id=? AND (?='' OR t.id=?) ORDER BY t.created_at DESC,t.rowid DESC",
            (ws, task_id, task_id),
        ).fetchall()
        query = query.casefold()
        selected = None
        if query:
            by_run = c.execute("SELECT task_id FROM run WHERE workspace_id=? AND id=? COLLATE NOCASE",
                               (ws, query)).fetchone()
            tasks = [t for t in tasks if query == t["id"].casefold()
                     or (by_run and t["id"] == by_run[0])
                     or ((t["title"] or "") != t["goal"] and query in (t["title"] or "").casefold())]
            selected = [t["id"] for t in tasks]
        rows, links = projects._facts(0, float("inf"), connection=c, subject=task_id, task_ids=selected)
        filed = {
            r[0]
            for r in c.execute(
                "SELECT DISTINCT task_id FROM task_filing WHERE workspace_id=?", (ws,)
            )
        }
    groups, latest, cache, sources = defaultdict(list), {}, {}, {}
    origins = {t["id"]: json.loads(t["origin_info"])["root"] for t in tasks
               if t["origin_info"] and t["origin"]}
    for row in rows:
        tid = row["task_id"]
        latest[tid] = row["id"]
        owner, source = projects._attribution(row, links, catalog, cache)
        if not task_id and owner != key:
            continue
        if local and (source != "directory" or not row["cwd"]
                      or Path(os.path.normpath(row["cwd"])) not in locations):
            continue
        if session and session != _session(row):
            continue
        sources[row["id"]] = source
        groups[tid].append(row)
    candidates = []
    for task in tasks:
        tid = task["id"]
        history = groups[tid]
        if not history:
            if session or tid in latest:
                continue
            if not task_id:
                owner = links.get(tid)
                if owner in (None, "auto") and tid in origins:
                    owner = projects._match(catalog, task["origin"])
                    if local and Path(os.path.normpath(origins[tid])) not in locations:
                        continue
                elif local:
                    continue  # An explicit correction outranks the folder.
                if owner != key:
                    continue
        title = task["title"] or ""
        if (
            query
            and query != tid.casefold()
            and (title == task["goal"] or query not in title.casefold())
        ):
            history = [r for r in history if r["id"].casefold() == query]
            if not history:
                continue
        stamp = history[-1]["started_at"] if history else task["created_at"]
        candidates.append((stamp, task, history))
    skipped = 0
    for _, task, history in sorted(candidates, key=lambda x: x[0], reverse=True):
        tid = task["id"]
        rid = history[-1]["id"] if history else None
        historical = rid != latest.get(tid)
        if view in ("archived", "deferred") and (tid not in filed or historical):
            continue
        ctx = None
        if tid in filed and view != "all" and not historical:
            ctx = task_context.read(tid, rid, catalog=catalog)
            if ctx["filing"]["state"] != view:
                continue
        if skipped < offset:
            skipped += 1
            continue
        if len(result["items"]) == limit:
            result["next_offset"] = offset + limit
            break
        ctx = ctx or task_context.read(tid, rid, catalog=catalog)
        if (ctx["run"] or {}).get("id") != rid or (
            not task_id
            and ((ctx["project_link"]["project"] or {}).get("id") or ctx["project_link"]["match"])
            != key
        ):
            raise ValueError("work changed during lookup; retry")
        result["items"].append(
            _card(task, history, ctx, historical, sources.get(rid, ctx["project_link"]["source"]),
                  private=unassigned)
        )
    if brief:
        result["brief"] = _brief(result)
    return result
