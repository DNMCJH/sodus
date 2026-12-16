"""Task and run commands: create, dispatch, follow, inspect."""

from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path
from urllib.parse import quote, urlencode

from ..client import call, watch


def _filters(parser):
    parser.add_argument("--harness", help="filter explicit candidates by CLI family")
    parser.add_argument("--billing", action="append", help="allow this billing source; repeatable")


def _dispatch_args(args):
    fields = {"candidates": args.candidate}
    for field in ("harness", "billing", "model", "input_kinds"):
        value = getattr(args, field, None)
        if value:
            fields[field] = value
    return fields


def dispatch_preview(args) -> int:
    result = call("POST", "/dispatch/preview", _dispatch_args(args))
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result.get("selected") else 1


def add(sub) -> None:
    p = sub.add_parser("context",help="project activity and handoff guidance without dispatch")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--project", help="project ID or unique registered name")
    group.add_argument("--cwd", help="defaults to the calling directory")
    group.add_argument("--all", action="store_true",help="show coverage and project IDs only")
    p.add_argument("--days",type=int,default=14,help="rolling days, 0 for all recorded runs")
    p.set_defaults(func=context)

    p = sub.add_parser("project-link",help="correct the attribution of one task or run")
    p.add_argument("subject",help="task ID or run ID")
    p.add_argument("target",help="project ID, unique name, shared, unassigned or auto")
    p.set_defaults(func=link_project,needs_daemon=False)
    p = sub.add_parser("dispatch", help="preview an ordered set of routes without starting work")
    p.add_argument("candidate", nargs="+", metavar="ROUTE")
    p.add_argument("--model", help="require a matching explicit CLI model")
    p.add_argument("--input-kind", dest="input_kinds", action="append", help="require native input support, e.g. text")
    _filters(p)
    p.set_defaults(func=dispatch_preview)

    p = sub.add_parser("task", help="create a task")
    p.add_argument("goal")
    p.add_argument("--project", help="registered project ID or name")
    p.add_argument("--request-id")
    p.add_argument("--accept", default="")
    p.add_argument("--title", default="")
    p.set_defaults(func=task)

    p = sub.add_parser("assess", help="record an external judgment without changing machine checks")
    p.add_argument("run")
    p.add_argument("--source", choices=("manual","external"), required=True)
    p.add_argument("--verdict", choices=("accepted","rejected","inconclusive"), required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--evidence", type=Path, required=True, help="local evidence file, only its SHA-256 is sent")
    p.add_argument("--request-id", required=True)
    p.set_defaults(func=assess)

    p = sub.add_parser("revise", help="append an explicit task correction without dispatch")
    p.add_argument("task")
    p.add_argument("correction")
    p.add_argument("--expected-revision", type=int, required=True)
    p.add_argument("--request-id", required=True)
    p.add_argument("--accept", help="replace the current acceptance requirements")
    p.set_defaults(func=revise)

    p = sub.add_parser("tasks", help="list tasks")
    p.set_defaults(func=tasks)

    p = sub.add_parser("queue", help="list waiting and active runs or cancel a waiting run")
    p.add_argument("--cancel", metavar="RUN")
    p.set_defaults(func=queue_cmd)

    p = sub.add_parser("run", help="start (or resume) a run for a task")
    p.add_argument("--queue",action="store_true",help="persist and return a run ID, wait for capacity in the daemon")
    p.add_argument("task", nargs="?")
    p.add_argument("--request-id")
    p.add_argument("--candidate", action="append", help="allow this explicit dispatch route; repeatable")
    p.add_argument("--expect-dispatch", help="require this preview fingerprint")
    _filters(p)
    p.add_argument(
        "--continue",
        dest="continue_run",
        default="",
        metavar="RUN",
        help="resume the vendor session of a previous run (same conversation)",
    )
    p.add_argument(
        "--resume",
        dest="resume_session",
        default="",
        metavar="SESSION",
        help="resume a vendor session id (needs --route/--agent)",
    )
    p.add_argument("--agent", default="", help="route name (kept for older scripts)")
    p.add_argument("--route", default="", help="route: agent + ordered fallback chain")
    p.add_argument("--profile", default="", help="profile to run under")
    p.add_argument("--cwd", default=None)
    p.add_argument("--parent", default=None)
    p.add_argument("--note", default="")
    p.add_argument("--effort", default="")
    p.add_argument("--model", default="", help="pin the model for this run only")
    p.add_argument(
        "--allow-expensive",
        action="store_true",
        help="run an expensive route even after today's soft budget is used up",
    )
    p.add_argument(
        "--propose",
        action="store_true",
        help="work in an isolated git worktree and produce a mergeable proposal",
    )
    p.add_argument(
        "--no-verify",
        action="store_true",
        help="do not run the project's tests when the worker changed files",
    )
    p.add_argument(
        "--no-memory",
        action="store_true",
        help="do not inject remembered facts into the brief",
    )
    p.add_argument(
        "--wait",
        type=float,
        default=0.0,
        help="seconds to wait for a busy --cwd instead of failing at once",
    )
    p.add_argument(
        "--review",
        action="store_true",
        help="force coordinator review even for explicit routes",
    )
    p.add_argument(
        "--no-review",
        action="store_true",
        help="skip review entirely, even on auto routes",
    )
    p.add_argument(
        "--clarify",
        action="store_true",
        help="run L1 intake before dispatch (opt-in; writes refined_spec.md)",
    )
    p.set_defaults(func=run)

    p = sub.add_parser("watch", help="follow a run")
    p.add_argument("run")
    p.add_argument("--after", type=int, default=0)
    p.set_defaults(func=lambda a: watch(a.run, a.after))

    p = sub.add_parser("runs", help="list runs")
    p.add_argument("--task", default=None)
    p.set_defaults(func=runs)

    p = sub.add_parser("show", help="task context or raw run record as JSON")
    p.add_argument("--run-id", help="specific work run of the task")
    p.add_argument("--full-handoff", action="store_true", help="read the complete verified handoff file")
    p.add_argument("run")
    p.set_defaults(func=show)

    p = sub.add_parser("handoff", help="print a task or run handoff")
    p.add_argument("--scope", choices=("run", "task"), default="task")
    p.add_argument("run")
    p.set_defaults(func=handoff)

    p = sub.add_parser("stop", help="kill a run's process tree")
    p.add_argument("run")
    p.set_defaults(func=stop)


def context(args) -> int:
    query = {"days":args.days}
    if args.all:
        query["all"]="1"
    elif args.project:
        query["project"]=args.project
    else:
        query["cwd"]=str(Path(args.cwd or Path.cwd()).expanduser().resolve())
    data=call("GET","/context?"+urlencode(query))
    if data.get("context_version")!=1 or not data.get("runtime"):
        raise RuntimeError("daemon does not support project context")
    print(json.dumps(data,indent=2,ensure_ascii=False))
    return 0


def link_project(args) -> int:
    from ... import project_context
    _deny_worker()
    print(json.dumps(project_context.link(args.subject,args.target),indent=2,ensure_ascii=False))
    return 0


def task(args) -> int:
    t = call(
        "POST",
        "/tasks",
        {"goal": args.goal, "acceptance": args.accept, "title": args.title,
         **({"project":args.project} if getattr(args,"project",None) else {}),
         **({"request_id": args.request_id} if args.request_id else {})},
    )
    print(t["id"])
    return 0


def _deny_worker() -> None:
    if os.environ.get("SODUS_ROLE") == "worker" or int(os.environ.get("SODUS_DEPTH", "0")) != 0:
        raise ValueError("recursion_denied")


def assess(args) -> int:
    _deny_worker()
    rid = quote(args.run, safe="")
    run = call("GET", f"/runs/{rid}")
    tid = quote(run["task_id"], safe="")
    context = call("GET", f"/tasks/{tid}/context?run_id={rid}")
    subject = context.get("assessment_subject")
    if not subject:
        raise ValueError("no stable assessment subject for this work run")
    try:
        with args.evidence.open("rb") as evidence:
            if not os.fstat(evidence.fileno()).st_size:
                raise ValueError("empty evidence file")
            digest = hashlib.file_digest(evidence, "sha256").hexdigest()
    except OSError as exc:
        raise ValueError(f"cannot read assessment evidence: {exc}") from exc
    result = call("POST", f"/runs/{rid}/assessments", dict(
        source=args.source, verdict=args.verdict, reason=args.reason,
        evidence_sha256=digest, subject=subject, request_id=args.request_id))
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


def revise(args) -> int:
    _deny_worker()
    body = dict(correction=args.correction, expected_revision=args.expected_revision,
                request_id=args.request_id)
    if args.accept is not None:
        body["acceptance"] = args.accept
    result = call("POST", f"/tasks/{quote(args.task, safe='')}/revisions", body)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


def tasks(args) -> int:
    for t in call("GET", "/tasks"):
        print(f"{t['id']}  {t['status']:<10} {t['title']}")
    return 0


def queue_cmd(args) -> int:
    if args.cancel:
        _deny_worker()
        data = call("POST", "/queue/" + quote(args.cancel,safe="") + "/cancel", {})
    else:
        data = call("GET", "/queue")
    print(json.dumps(data, indent=2, ensure_ascii=False))
    return int(bool(args.cancel) and not data.get("cancelled"))


def run(args) -> int:
    # `auto` is not resolved here: the daemon owns the policy layer, and doing
    # it client-side would mean two dispatchers disagreeing about the same
    # task. The run row that comes back says which route actually ran.
    route = args.route or args.agent or ""
    body: dict = {
        "route": route,
        "profile": args.profile,
        "cwd": args.cwd,
        "parent_run_id": args.parent,
        "note": args.note,
        "effort": args.effort,
        "model": args.model,
        "wait": args.wait,
        "verify": not args.no_verify,
        "propose": args.propose,
        "no_memory": args.no_memory,
        "allow_expensive": args.allow_expensive,
        "force_review": args.review,
        "skip_review": args.no_review,
        "clarify_first": getattr(args, "clarify", False),
    }

    if getattr(args,"queue",False):
        body["queue"] = True
    if args.candidate:
        if route or args.continue_run or args.resume_session or args.profile or args.effort:
            raise ValueError("candidate dispatch cannot override a route, session or profile")
        body["dispatch"] = _dispatch_args(args)
        body["model"] = ""
        if args.expect_dispatch:
            body["dispatch"]["expected"] = args.expect_dispatch
    elif args.expect_dispatch or args.harness or args.billing:
        raise ValueError("dispatch filters require --candidate")
    if getattr(args, "request_id", None):
        body["request_id"] = args.request_id
        if args.resume_session and not args.task:
            raise ValueError("--request-id with --resume requires an existing task")
    if args.continue_run:
        # Same conversation, new turn: the previous run row is the only place
        # the vendor session id is recorded, so a killed run that persisted it
        # early (runner does) can be continued here without redoing the work.
        previous = call("GET", f"/runs/{args.continue_run}")
        try:
            ref = json.loads(previous.get("session_ref_json") or "{}")
        except ValueError:
            ref = {}
        session_id = str(ref.get("session_id") or "")
        if not session_id:
            print(
                f"error: {args.continue_run} 没有可续的会话（session_ref 为空）。"
                "被强杀/孤儿化的 run 只有早期落盘的 session_id 才能续；"
                "也可以先用 sodus debug sessions 找到会话再 --resume。",
                file=sys.stderr,
            )
            return 1
        if args.task and args.task != previous["task_id"]:
            raise ValueError("continue_run belongs to another task")
        body.update(
            {
                "continue_run": args.continue_run,
                "task_id": previous["task_id"],
                "route": route
                or previous.get("route")
                or previous.get("agent")
                or "",
                "profile": args.profile or previous.get("profile") or "",
                "cwd": args.cwd or previous.get("cwd"),
                "parent_run_id": previous["id"],
                "note": args.note or f"继续 {previous['id']} 的会话",
                "effort": args.effort,
                "model": args.model,
                "session_id": session_id,
                "session_mode": "resume",
            }
        )
        print(f"继续 {previous['id']} 的会话 {session_id}")
    elif args.resume_session:
        if not route:
            print(
                "error: --resume 需要 --route/--agent 指定用哪个 harness 接续",
                file=sys.stderr,
            )
            return 1
        task_id = args.task
        if not task_id:
            task = call(
                "POST",
                "/tasks",
                {"goal": args.note or "接续会话", "acceptance": ""},
            )
            task_id = task["id"]
        body.update(
            {
                "task_id": task_id,
                "route": route,
                "cwd": args.cwd or os.getcwd(),
                "session_id": args.resume_session,
                "session_mode": "resume",
            }
        )
        print(f"接续会话 {args.resume_session}（{route}）")
    else:
        if not args.task:
            print(
                "error: 要给一个 task id；接续旧会话用 --continue <run> 或 --resume <session>",
                file=sys.stderr,
            )
            return 1
        body["task_id"] = args.task
        # Empty means "whatever the daemon's configured default is": the
        # operator sets it in config.routing.default, and duplicating that
        # decision here is how the two silently disagreed about "claude".
        body["route"] = route

    r = call("POST", "/runs", body)
    print(f"run {r['id']} ({r.get('route') or body.get('route') or ''})")
    return 0 if body.get("queue") else watch(r["id"])


def runs(args) -> int:
    for r in call("GET", f"/runs?task_id={args.task or ''}"):
        # `completed` alone means the process exited 0. Say whether anything
        # was actually checked, so a blocked worker cannot read as success.
        print(
            f"{r['id']}  {r['status']:<9} {(r.get('route') or r['agent']):<8} "
            f"{(r.get('provider') or '-'):<12} verify={r.get('verify', 'none'):<4} "
            f"task={r['task_id']}"
        )
    return 0


def show(args) -> int:
    if args.run.startswith("task-"):
        path = f"/tasks/{quote(args.run, safe='')}/context"
        query = {}
        if args.run_id:
            query["run_id"] = args.run_id
        if args.full_handoff:
            query["full_handoff"] = "1"
        if query:
            path += "?" + urlencode(query)
        result = call("GET", path)
        if args.full_handoff and (result.get("handoff") or {}).get("truncated"):
            raise RuntimeError("daemon cannot provide full_handoff")
        if result.get("context_version") != 1 or result.get("task_id") != args.run:
            raise RuntimeError("daemon does not support context_version=1")
    else:
        if getattr(args, "run_id", None):
            raise ValueError("--run-id requires a task ID")
        result = call("GET", f"/runs/{args.run}")
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


def handoff(args) -> int:
    suffix = "?scope=run" if getattr(args, "scope", "task") == "run" else ""
    h = call("GET", f"/runs/{args.run}/handoff" + suffix)
    if suffix and h.get("from_run_id") != args.run:
        print("No exact handoff for this run")
        return 1
    print(h.get("text") or "(no handoff)")
    return 0


def stop(args) -> int:
    if args.run.startswith("pipe-"):
        print(call("POST", f"/pipelines/{args.run}/stop"))
        return 0
    print(call("POST", f"/runs/{args.run}/stop"))
    # Interrupting is not losing the conversation: the runner persisted the
    # vendor session id before the kill, so say how to pick it back up.
    try:
        run = call("GET", f"/runs/{args.run}")
        ref = json.loads(run.get("session_ref_json") or "{}")
    except (RuntimeError, ValueError):
        ref = {}
    if ref.get("session_id"):
        print(
            f"会话已保留（{ref.get('provider') or 'vendor'}:{ref['session_id']}）；"
            f"接着聊：sodus run --continue {args.run}"
        )
    return 0
