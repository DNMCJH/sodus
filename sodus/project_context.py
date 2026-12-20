"""Read-only project context. Facts are counts of Sodus work, not inferred user traits."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import json
import subprocess
import os
from pathlib import Path

from . import config, coordinator, db, handoff, ledger, routes
from .mcp_catalog import TOOLS, catalog_digest


def _catalog():
    items = {}
    for entry in handoff.registered_projects():
        primary = entry["resolved_root"].resolve()
        if handoff._is_daemon_home(primary):
            continue
        key = entry.get("project_id") or handoff.project_id(primary)
        roots = {primary}
        extra = entry.get("extra_roots") or []
        for raw in extra if isinstance(extra, list) else []:
            if not isinstance(raw, str) or not os.path.isabs(raw):
                continue
            path = Path(os.path.normpath(raw))
            if path.parent != path and not handoff._is_daemon_home(path):
                roots.add(path)
        if key in items:
            raise ValueError("duplicate project identity")
        items[key] = dict(
            id=key,
            name=entry.get("name") or primary.name,
            primary=primary,
            roots=roots,
            root_count=len(roots),
        )
    return items


def _public(p):
    return {k: p[k] for k in ("id", "name", "root_count")}


def _by_name(catalog, name):
    if name in catalog:
        return name
    choices = [k for k, v in catalog.items() if str(v["name"]).casefold() == name.casefold()]
    if len(choices) != 1:
        raise ValueError("project missing or ambiguous; use a registered project ID")
    return choices[0]


def _match(catalog, cwd):
    # Only compare normalized paths. Never stat arbitrary caller-supplied directories.
    if not cwd or not os.path.isabs(cwd):
        return "unassigned"
    target = Path(os.path.normpath(cwd))
    matches = [
        (len(root.parts), key)
        for key, p in catalog.items()
        for root in p["roots"]
        if target.is_relative_to(root)
    ]
    if not matches:
        return "unassigned"
    longest = max(depth for depth, _ in matches)
    winners = {key for depth, key in matches if depth == longest}
    return next(iter(winners)) if len(winners) == 1 else "shared"


def resolve(name):
    if not isinstance(name, str) or not name.strip():
        raise ValueError("project requires a registered ID or unique name")
    return _by_name(_catalog(), name.strip())


def _matches_task(conn, tid, target, catalog):
    """A folder grant covers execution there, not every task in the workspace."""
    ws = config.workspace_id()
    destination = _match(catalog, target)
    if destination == "shared":
        return False
    link = conn.execute(
        "SELECT target FROM project_link WHERE workspace_id=? AND subject=? ORDER BY seq DESC LIMIT 1",
        (ws, tid),
    ).fetchone()
    if link and link[0] != "auto":
        # Only a task correction can move the task. Per-run links are accounting.
        return link[0] in catalog and destination == link[0]

    origin = conn.execute(
        "SELECT s.workspace,e.payload_json FROM task t JOIN session s"
        " ON s.id=t.session_id AND s.workspace_id=t.workspace_id"
        " JOIN event e ON e.run_id=t.id AND e.type='task.origin' AND e.seq=1"
        " WHERE t.id=? AND t.workspace_id=?", (tid, ws),
    ).fetchone()
    if origin:
        source = _match(catalog, origin[0])
        if source != "unassigned" or destination != "unassigned":
            return source == destination
        root = Path(os.path.normpath(json.loads(origin[1])["root"]))
        return (root.is_absolute() and root.parent != root
                and Path(os.path.normpath(origin[0])).is_relative_to(root)
                and target.is_relative_to(root))

    # Older clients also stored the daemon's cwd as a session workspace. Only
    # actual work can establish ownership in the absence of a task.origin event.
    for (folder,) in conn.execute(
        "SELECT DISTINCT cwd FROM run r WHERE workspace_id=? AND task_id=?"
        " AND COALESCE(NULLIF(kind,''),'work')='work'"
        " AND NOT EXISTS(SELECT 1 FROM event WHERE run_id=r.id AND type='review.done')",
        (ws, tid),
    ):
        if _match(catalog, folder) != destination:
            return False
        if destination == "unassigned" and not target.is_relative_to(Path(os.path.normpath(folder))):
            return False
    return True


def guard_task_project(tid, cwd, *, connection=None):
    """Restrict automated dispatch. Explicit legacy calls and historical reads are unaffected."""
    from . import automation

    if automation.settings() is None:
        return
    try:
        if not isinstance(tid, str) or not tid or not cwd:
            raise ValueError("missing task or directory")
        target = Path(cwd).resolve(strict=True)
        catalog = _catalog()
        if connection is not None:
            allowed = _matches_task(connection, tid, target, catalog)
        else:
            with db.connect() as conn:
                conn.execute("BEGIN")
                allowed = _matches_task(conn, tid, target, catalog)
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        allowed = False
    if not allowed:
        raise ValueError("task_project_mismatch: check task ownership and the working directory")


def link(subject, target, *, dry_run=False, expect=None, reason=""):
    """A CLI-only override. Appending 'auto' reverts to the next source of evidence."""
    if os.environ.get("SODUS_ROLE") == "worker" or os.environ.get("SODUS_DEPTH", "0") != "0":
        raise ValueError("recursion_denied")
    catalog = _catalog()
    if target not in ("shared", "unassigned", "auto"):
        target = _by_name(catalog, target)
    key = "run" if subject.startswith("run-") else "task"
    if not subject.startswith(key + "-"):
        raise ValueError("expected a run or task ID")
    ws = config.workspace_id()
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        if not c.execute(f"SELECT 1 FROM {key} WHERE workspace_id=? AND id=?", (ws, subject)).fetchone():
            raise ValueError("unknown subject in this workspace")
        old = c.execute(
            "SELECT target FROM project_link WHERE workspace_id=? AND subject=?"
            " ORDER BY seq DESC LIMIT 1",
            (ws, subject),
        ).fetchone()
        previous = old[0] if old else "auto"
        rows, links = _facts(0, float("inf"), connection=c, subject=subject)
        proposed = {**links, subject: target}
        cache = {}
        changes = {}
        for row in rows:
            before = _attribution(row, links, catalog, cache)
            after = _attribution(row, proposed, catalog, cache)
            if before != after:
                changes[row["id"]] = (before, after)
        if len(reason) > 1000:
            raise ValueError("correction reason is too long")
        revision = c.execute("SELECT revision FROM task WHERE id=? AND workspace_id=?",
                             (subject,ws)).fetchone() if key == "task" else None
        payload = [ws, subject, previous, target, changes, reason, revision[0] if revision else None]
        preview = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        if expect is not None and expect != preview:
            raise ValueError("project-link preview changed; check affected runs again")
        if previous != target and not dry_run:
            c.execute(
                "INSERT INTO project_link(workspace_id,subject,target,created_at) VALUES(?,?,?,?)",
                (ws, subject, target, db.now()),
            )
            if reason:
                context = dict(previous=previous, target=target, reason=reason,
                               revision=revision[0] if revision else None)
                c.execute("INSERT INTO event(run_id,seq,type,payload_json,ts)"
                          " SELECT ?,COALESCE(MAX(seq),0)+1,'work.corrected',?,? FROM event WHERE run_id=?",
                          (subject, json.dumps(context), db.now(), subject))
    return dict(subject=subject, previous=previous, target=target, changed=previous != target,
                applied=previous != target and not dry_run, affected_runs=list(changes), preview=preview)


def _facts(start, end, *, connection=None, subject="", task_ids=None):
    if connection is None:
        with db.connect() as c:
            c.execute("BEGIN")
            return _facts(start, end, connection=c, subject=subject, task_ids=task_ids)
    ws = config.workspace_id()
    c = connection
    links = {
        r["subject"]: r["target"]
        for r in c.execute(
            "SELECT subject,target FROM project_link WHERE workspace_id=? ORDER BY seq", (ws,)
        )
    }
    if task_ids is not None and not task_ids:
        return [], links
    # Keep the work of matching noisy event histories proportional to the title hits.
    filters, values = [], []
    if subject:
        filters.append("(r.task_id=? OR r.id=?)")
        values.extend([subject, subject])
    if task_ids is not None and len(task_ids) <= 400:
        filters.append("r.task_id IN (" + ",".join("?" for _ in task_ids) + ")")
        values.extend(task_ids)
    restrict = "".join(" AND " + item for item in filters)
    rows = c.execute(
        "SELECT r.id,r.task_id,r.agent,r.route,r.provider,r.cwd,r.status,r.started_at,r.ended_at,"
        "r.session_ref_json,r.usage_json,r.task_revision,t.revision,t.status AS task_status,"
        "EXISTS(SELECT 1 FROM event e WHERE e.run_id=r.id AND e.type='assessment.recorded') assessed,"
        "r.id IN (SELECT run_id FROM artifact WHERE workspace_id=? AND kind='file' AND run_id IS NOT NULL) produced"
        " FROM run r LEFT JOIN task t ON t.id=r.task_id AND t.workspace_id=r.workspace_id"
        " WHERE r.workspace_id=? AND r.started_at>=? AND r.started_at<=?"
        " AND COALESCE(NULLIF(r.kind,''),'work')='work'"
        + restrict +
        " AND NOT EXISTS(SELECT 1 FROM event e WHERE e.run_id=r.id AND e.type='review.done')"
        " ORDER BY r.started_at,r.rowid",
        (ws, ws, start, end, *values),
    ).fetchall()
    return rows, links


def _attribution(row, links, catalog, cache):
    for source, subject in (("run", row["id"]), ("task", row["task_id"])):
        key = links.get(subject, "auto")
        if key != "auto":
            if key in catalog or key in ("shared", "unassigned"):
                return key, source
            return "unassigned", "missing_project"
    cwd = row["cwd"]
    if cwd not in cache:
        cache[cwd] = _match(catalog, cwd)
    return cache[cwd], "directory"


def describe_link(tid, run, *, catalog=None):
    """Expose effective attribution on exact handoff lookups, without any local paths."""
    try:
        if catalog is None:
            catalog = _catalog()
        with db.connect() as c:
            links = {
                row["subject"]: row["target"]
                for row in c.execute(
                    "SELECT subject,target FROM project_link WHERE workspace_id=? AND subject IN (?,?) ORDER BY seq",
                    (config.workspace_id(), tid, run.get("id")),
                )
            }
            original = None
            if not run:
                row = c.execute("SELECT s.workspace FROM task t JOIN session s ON s.id=t.session_id"
                                " AND s.workspace_id=t.workspace_id WHERE t.id=? AND t.workspace_id=?"
                                " AND EXISTS (SELECT 1 FROM event WHERE run_id=t.id AND type='task.origin')",
                                (tid, config.workspace_id())).fetchone()
                original = row[0] if row else None
        item = {"id": run.get("id"), "task_id": tid, "cwd": run.get("cwd") or original}
        key, source = _attribution(item, links, catalog, {})
    except (ValueError, TypeError, OSError, RuntimeError):
        return dict(project=None, source="registry_unavailable", match="unassigned")
    if not run and source == "directory":
        source = "created_here" if original else "no_run"
    return dict(
        project=_public(catalog[key]) if key in catalog else None,
        source=source,
        match="assigned" if key in catalog else key,
    )


def _session(row):
    try:
        ref = json.loads(row["session_ref_json"] or "{}")
    except (ValueError, TypeError):
        return None
    if not isinstance(ref, dict) or not isinstance(ref.get("session_id"), str) or not ref["session_id"]:
        return None
    return (
        str(ref.get("provider") or row["agent"]),
        str(ref.get("home_id") or row["provider"]),
        ref["session_id"],
    )


def _handoff(p, stats, now, *, local=False):
    cfg = config.load_config().get("handoff") or {}
    root = p["primary"]
    path = handoff.console_path(root)
    # Context is an index. Never send the handoff body or inspect unregistered files.
    exists = path.is_relative_to(root) and path.is_file()
    recent = stats["last_activity"]
    repeated = stats["active_days"] >= 2 and (stats["sessions"] >= 2 or stats["tasks"] >= 2)
    seen = bool(recent and now - recent <= 30 * 86400)
    alternate = (root / "handoff").is_dir() or (root / "HANDOFF").is_file()
    stamp = None
    stale = False
    changed = False
    if exists:
        try:
            with path.open("r", encoding="utf-8-sig") as f:
                header = f.read(8192)
                stamp = datetime.fromisoformat(handoff.field(header, "snapshot_at"))
            recorded = handoff.field(header, "head")
            if local and len(recorded) in (40,64) and all(c in "0123456789abcdef" for c in recorded):
                actual = handoff.git(root,"rev-parse","HEAD")
                changed = bool(actual and actual != recorded and not handoff._console_only_commit(root, recorded, path))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            stamp = stamp.timestamp()
            stale = changed or now - stamp > float(cfg.get("max_age_days", 7)) * 86400 or stamp > now + 60
        except (ValueError, TypeError, OverflowError, AttributeError, OSError):
            stale = True
            stamp = None
    if exists:
        action = "check_freshness" if stale else "keep"
    elif alternate:
        action = "inspect_existing"
    elif repeated and seen:
        action = "suggest_create"
    else:
        action = "skip"
    return dict(
        action=action,
        exists=exists,
        snapshot_at=stamp,
        recent_activity=seen,
        repeated_work=repeated,
        alternate=alternate,
        stale=stale,
        reason=(
            ("head_changed" if changed else "snapshot")
            if exists
            else (
                "existing_material"
                if alternate
                else "repeated_recent_work" if repeated and seen else "insufficient_recent_history"
            )
        ),
    )


def _local_git(root, days, now):
    """Only explicit local handoff advice inspects Git. Never request history from a remote."""
    if not (root / ".git").exists():
        return None
    try:
        p = subprocess.run(
            [
                "git",
                "--no-pager",
                "--no-optional-locks",
                "-C",
                str(root),
                "log",
                "-n",
                "100",
                "--format=%ct",
                "--no-show-signature",
            ],
            env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"},
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=4,
            creationflags=config.NO_WINDOW,
        )
        if p.returncode:
            return None
        dates = [int(t) for t in p.stdout.splitlines() if t.isdigit()]
        window = [s for s in dates if (not days or s >= now - days * 86400) and s <= now]
        return dict(
            active_days=len({datetime.fromtimestamp(s).date() for s in window}),
            commits=len(window),
            last_commit=max(dates, default=None),
            sample_limit=100,
        )
    except (ValueError, OverflowError, OSError, subprocess.TimeoutExpired):
        return None


def _file_signals(ids):
    """A run may touch several categories. Do not export names or contents."""
    categories = Counter()
    with db.connect() as c:
        for i in range(0, len(ids), 350):
            chunk = ids[i : i + 350]
            marks = ",".join("?" for _ in chunk)
            rows = c.execute(
                "SELECT run_id,rel_path FROM artifact WHERE workspace_id=?"
                f" AND kind='file' AND run_id IN ({marks})",
                (config.workspace_id(), *chunk),
            )
            unique = set()
            for rid, rel in rows:
                if not rel:
                    continue
                path = Path(rel.replace("\\", "/").lower())
                if (
                    {"test", "tests", "__tests__"}.intersection(path.parts)
                    or path.name.startswith("test_")
                    or path.stem.endswith(("_test", ".test", ".spec"))
                ):
                    category = "test"
                elif path.suffix in {".md", ".rst", ".txt", ".tex"}:
                    category = "docs"
                elif path.suffix in {
                    ".py",
                    ".js",
                    ".ts",
                    ".jsx",
                    ".tsx",
                    ".rs",
                    ".go",
                    ".c",
                    ".cc",
                    ".cpp",
                    ".cs",
                    ".java",
                    ".swift",
                    ".kt",
                    ".sh",
                    ".ps1",
                }:
                    category = "code"
                elif path.suffix in {".toml", ".yaml", ".yml", ".json", ".ini"}:
                    category = "config"
                else:
                    category = "other"
                unique.add((rid, category))
            categories.update(category for _, category in unique)
    return dict(categories)


def _activity(rows):
    from . import task_context
    with db.connect() as c:
        filed = {r[0] for r in c.execute(
            "SELECT DISTINCT task_id FROM task_filing WHERE workspace_id=?", (config.workspace_id(),)
        )}
    visibility = Counter()
    hidden = set()
    accepted = []
    outdated = []
    checks = {}
    ids = [r["id"] for r, _ in rows]
    for i in range(0, len(ids), 350):
        checks.update(db.verification_checks(ids[i : i + 350]))
    sessions = set()
    tasks = defaultdict(list)
    costs = defaultdict(Counter)
    days = set()
    breakdown = Counter()
    sources = Counter()
    by_task = Counter()
    harnesses = Counter()
    incomplete = []
    missing = []
    unknown_cost = []
    completed = 0
    failed = 0
    in_progress = 0
    last = 0
    for r, source in rows:
        sid = _session(r)
        if sid:
            sessions.add(sid)
        stamp = r["started_at"]
        last = max(last, r["ended_at"] or stamp)
        days.add(datetime.fromtimestamp(stamp).date())
        tasks[r["task_id"]].append(r)
        sources[source] += 1
        harnesses[sid[0] if sid else r["agent"]] += 1
        usage = ledger.parse(r["usage_json"])
        breakdown.update(usage.tokens.as_report())
        by_task[r["task_id"]] += usage.tokens.total()
        pending = r["status"] in ("queued", "running", "stalled")
        if pending:
            in_progress += 1
        elif not usage.tokens.recorded() or len(usage.cost.attempts) > 1:
            incomplete.append(r["id"])
        if usage.cost.amount is None:
            if not pending:
                unknown_cost.append(r["id"])
        else:
            costs[usage.cost.currency or "unknown"][usage.cost.basis or "unknown"] += usage.cost.amount
        completed += r["status"] == "completed"
        failed += r["status"] == "failed"
    repeated = []
    mismatched = []
    newer = []
    check_failed = []
    recent_tasks = []
    source_by_run = {r["id"]: source for r, source in rows}
    for tid, history in tasks.items():
        latest = history[-1]
        recent_tasks.append(
            dict(
                task_id=tid,
                run_id=latest["id"],
                started_at=latest["started_at"],
                status=latest["status"],
                attribution=source_by_run[latest["id"]],
            )
        )
        accepted_now = False
        if latest["revision"] is not None and (tid in filed or latest["assessed"]):
            ctx = task_context.read(tid, latest["id"])
            state = ctx["filing"]["state"]
            if state in ("archived", "deferred"):
                visibility[state] += 1
                if ctx["filing"]["history"][-1]["action"] == "elsewhere":
                    visibility["elsewhere"] += 1
                recent_tasks.pop()
                hidden.update(r["id"] for r in history)
                continue
            if ctx["filing"].get("resurfaced"):
                visibility["reopened"] += 1
            judgment = (ctx["assessments"] or [{}])[-1]
            if judgment and not judgment.get("current"):
                outdated.append(tid)
            if (judgment.get("current") and judgment.get("verdict") == "accepted"
                    and ctx["delivery"] in ("verified", "unverified")):
                accepted.append(tid)
                accepted_now = True
        if latest["revision"] is not None and latest["revision"] > latest["task_revision"]:
            newer.append(tid)
            continue
        if latest["status"] == "failed" and sum(x["status"] == "failed" for x in history) >= 2:
            repeated.append(tid)
        if latest["status"] == "completed":
            if db.check_mark(checks.get(latest["id"], [])) == "red":
                check_failed.append(tid)
            if not checks.get(latest["id"]) and not latest["assessed"]:
                missing.append(tid)
            if latest["task_status"] == "open" and not accepted_now:
                mismatched.append(tid)
    findings = []

    def add(kind, items, caveat, action):
        if items:
            findings.append(
                dict(kind=kind, count=len(items), examples=items[:4], caveat=caveat, next=action)
            )

    add(
        "newer_requirements",
        newer,
        "当前项目内最新执行早于需求修订，其他工作区可能已处理。",
        "读取修订和验收条件，再判断是否需要重新执行。",
    )
    add(
        "repeated_failure",
        repeated,
        "仅在当前项目和时间窗内统计，其他会话可能已处理。",
        "检查最近失败原因和依赖，避免原样重试。",
    )
    add(
        "check_failed",
        check_failed,
        "执行进程已结束，但最近记录有失败、材料变化或检查异常，不能直接判定为代码缺陷。",
        "对照检查输出、变更文件和最新要求，排除环境错误。",
    )
    add(
        "no_recorded_check",
        sorted(missing, key=by_task.get, reverse=True),
        "缺少记录不能证明没有做过验收。",
        "先检查高用量任务的交接和产物，必要时补充外部验收。",
    )
    add(
        "assessment_outdated",
        outdated,
        "验收记录与当前材料或要求不再匹配。",
        "重新核对提交物和验收依据。不要复用旧结论。",
    )
    add(
        "open_after_completion",
        mismatched,
        "进程成功结束不代表用户目标已经达成。",
        "按任务读取交付依据，核对是否还有未完成要求。",
    )
    add(
        "usage_gap", [rid for rid in incomplete if rid not in hidden], "未计量或存在多次尝试，汇总可能低估总投入。", "检查相应执行的逐次回执。"
    )
    add(
        "price_gap",
        [rid for rid in unknown_cost if rid not in hidden],
        "订阅用量或缺少金额都不能推断为零费用。",
        "按提供方核对费用来源和账单。",
    )
    return (
        dict(
            runs=len(rows),
            tasks=len(tasks),
            sessions=len(sessions),
            active_days=len(days),
            last_activity=last or None,
            completed=completed,
            failed=failed,
            in_progress=in_progress,
            assessment_records=sum(r["assessed"] for r, _ in rows),
            current_acceptances=len(accepted),
            feedback={k: visibility[k] for k in ("elsewhere","reopened")},
            archived=visibility["archived"],
            deferred=visibility["deferred"],
            without_evidence=len(missing),
            with_file_record=sum(r["produced"] for r, _ in rows),
            attribution=dict(sources),
            harnesses=dict(harnesses),
            file_signals=_file_signals(ids),
            recent_tasks=sorted(recent_tasks, key=lambda r: r["started_at"], reverse=True)[:5],
            tokens=sum(breakdown.values()),
            token_breakdown=dict(breakdown),
            unpriced=len(unknown_cost),
            costs={k: {b: round(v, 8) for b, v in a.items()} for k, a in costs.items()},
            top_tasks=[dict(task_id=tid, tokens=n) for tid, n in by_task.most_common(5) if n > 0],
        ),
        findings,
    )


def runtime():
    from . import automation, discovery
    roles = {}
    for role, (name, source) in config.role_defaults().items():
        route = routes.resolve(name) if name else None
        roles[role] = dict(
            route=name,
            source=source,
            family=coordinator._family(name) if route else "unknown",
            billing=routes.billing_source(route.primary) if route else "unknown",
        )
    tools = sorted(t["name"] for t in TOOLS)
    return dict(
        version=config.VERSION,
        tools=tools,
        tool_catalog=catalog_digest(TOOLS),
        automation=automation.public(),
        model_catalog=discovery.summary(),
        roles=roles,
        native=config.native_vendors(),
        input_kinds=["text"],
        standby=[
            v
            for v in config.native_vendors()
            if v in config.EXPLICIT_MODEL_VENDORS and not config.harness_model(v)
        ],
    )


def read(*, project="", cwd="", days=14, all_projects=False, local_root=None):
    if type(days) is not int or not 0 <= days <= 36500:
        raise ValueError("days must be 0 (all) or a positive integer up to 36500")
    if sum(bool(v) for v in (project, cwd, all_projects)) > 1:
        raise ValueError("choose project, cwd or all")
    if cwd and not os.path.isabs(cwd):
        raise ValueError("cwd must be absolute")
    now = db.now()
    catalog = _catalog()
    key = _by_name(catalog, project) if project else _match(catalog, cwd)
    if local_root is not None:
        # Available only to the local CLI. This neither registers a directory
        # nor expands the remote handoff read whitelist.
        root = handoff.project_root(local_root)
        key = _match(catalog, str(root))
        if key not in catalog:
            key = handoff.project_id(root)
            catalog[key] = dict(id=key, name=root.name, primary=root, roots={root}, root_count=1)
            result_source = "local_preview"
        else:
            result_source = "registered"
    result = dict(
        context_version=1,
        runtime=runtime(),
        days=days,
        as_of=now,
        project=None,
        match="all" if all_projects else "assigned" if key in catalog else key,
        scope="Sodus work runs by start time; no external session transcripts",
    )
    if not all_projects and key not in catalog:
        return result
    rows, links = _facts(now - 86400 * days if days else 0, now)
    groups = defaultdict(list)
    cache = {}
    for row in rows:
        owner, source = _attribution(row, links, catalog, cache)
        groups[owner].append((row, source))
    if all_projects:
        tokens = Counter()
        for owner, items in groups.items():
            tokens[owner] = sum(ledger.parse(r["usage_json"]).tokens.total() for r, _ in items)
        result["projects"] = [
            dict(_public(p), runs=len(groups[k]), tokens=tokens[k]) for k, p in catalog.items()
        ]
        result["coverage"] = dict(
            runs=len(rows),
            tokens=sum(tokens.values()),
            buckets=dict(
                assigned=sum(len(groups[k]) for k in catalog),
                shared=len(groups["shared"]),
                unassigned=len(groups["unassigned"]),
            ),
            unattributed_tokens=tokens["unassigned"] + tokens["shared"],
        )
        return result
    activity, insights = _activity(groups[key])
    result.update(
        project=_public(catalog[key]),
        activity=activity,
        insights=insights,
        handoff=_handoff(catalog[key], activity, now, local=local_root is not None),
    )
    if local_root is not None:
        result["scope_source"] = result_source
        result["git"] = _local_git(root, days, now)
    stamp = result["handoff"]["snapshot_at"]
    git = result.get("git") or {}
    advisory = result["handoff"]
    if git.get("commits"):
        if (
            advisory["action"] == "skip"
            and git["active_days"] >= 2
            and git["last_commit"] >= now - 30 * 86400
        ):
            advisory.update(action="suggest_create", reason="multiple_git_days")
        if stamp and git["last_commit"] > stamp and advisory["reason"] != "head_changed":
            advisory.update(action="check_freshness", reason="newer_commit", stale=True)
    evidence = []
    if stamp and (not days or now - 86400 * days <= stamp <= now):
        evidence.append("handoff.snapshot_at")
    if git.get("commits"):
        evidence.append("git.last_commit")
    if not activity["runs"] and evidence:
        insights.append(
            dict(
                kind="activity_gap",
                count=len(evidence),
                examples=evidence,
                caveat="本窗口有交接或提交记录，但没有匹配的 Sodus 工作执行。这不能证明项目停工。",
                next="检查隔离目录里的执行、宿主自有会话，以及没有经过 Sodus 的修改。",
            )
        )
    return result
