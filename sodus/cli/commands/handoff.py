"""Explicit local project-console commands, independent of daemon startup."""
from __future__ import annotations

import json
from ... import handoff
from ... import agents_rules


def add(sub):
    parser = sub.add_parser('handoff', help='project handoff console & decision inbox')
    commands = parser.add_subparsers(dest='handoff_cmd', required=True)
    for name in ("take", "pin", "unpin"):
        p = commands.add_parser(name, help={
            "take": "locate a registered project and read its current handoff offline",
            "pin": "link an exact local Codex user excerpt without copying the transcript",
            "unpin": "forget the links to a session without changing its original record",
        }[name])
        p.set_defaults(func=execute, needs_daemon=False, skip_setup=True)
        p.add_argument("project", help="unique registered name or project ID")
        if name == "take":
            p.add_argument("--quotes", action="store_true", help="verify and include locally selected excerpts")
            p.add_argument("--check", action="store_true",
                           help="fail for missing handoff, unverified Git HEAD or unavailable linked excerpts")
            p.add_argument("--json", action="store_true")
        else:
            p.add_argument("--session", required=True)
            if name == "pin":
                p.add_argument("--quote", action="append", required=True)
                p.add_argument("--shared-parent", action="store_true", help="allow a direct parent shared by projects")
    for name in ('init', 'show', 'append', 'sync', 'check', 'list'):
        p = commands.add_parser(name)
        p.set_defaults(func=execute, needs_daemon=False)
        if name == 'init':
            p.add_argument('--force', action='store_true')
        if name == 'append':
            p.add_argument('text')
            p.add_argument('--section', default='最近变更')
        if name in ('show', 'check', 'list'):
            p.add_argument('--json', action='store_true')

    advise = commands.add_parser('advise',help='check if a project needs a handoff without writing it')
    advise.add_argument('--cwd', default=None)
    advise.add_argument('--days',type=int,default=30)
    advise.add_argument('--json',action='store_true')
    advise.set_defaults(func=execute,needs_daemon=False)

    draft = commands.add_parser('decide-draft', help='draft a project-level decision (D-xxx)')
    draft.add_argument('title', help='one-sentence decision question')
    draft.add_argument('--why', default='', help='why this requires human judgment')
    draft.add_argument('--background', default='', help='brief context')
    draft.add_argument('--option', action='append', default=[], help='option with consequence/cost (repeatable)')
    draft.add_argument('--recommend', default='', help='recommended option and reason')
    draft.add_argument('--evidence', default='', help='changeset verify/review summary link')
    draft.add_argument('--wait-cost', default='', help='cost of delaying this decision')
    draft.add_argument('--cwd', default=None)
    draft.add_argument('--json', action='store_true')
    draft.set_defaults(func=execute, needs_daemon=False)

    close = commands.add_parser('decide-close', help='record a decision and archive D-xxx')
    close.add_argument('id', help='decision id, e.g. D-001')
    close.add_argument('--decision', required=True, help='chosen outcome')
    close.add_argument('--expect', default='', help='require the current project and exact decision revision')
    close.add_argument('--reason', default='', help='rationale or basis')
    close.add_argument('--status', choices=('decided', 'deferred'), default='decided')
    close.add_argument('--unnecessary', action='store_true', help='mark that this did not need to ask you')
    close.add_argument('--cwd', default=None)
    close.add_argument('--json', action='store_true')
    close.set_defaults(func=execute, needs_daemon=False)

    decisions = commands.add_parser('decisions', help='list pending decisions (current or --all projects)')
    decisions.add_argument('--all', dest='all_projects', action='store_true', help='aggregate across known projects')
    decisions.add_argument('--status', choices=('open', 'deferred', 'decided', 'all'), default='open')
    decisions.add_argument('--cwd', default=None)
    decisions.add_argument('--json', action='store_true')
    decisions.set_defaults(func=execute, needs_daemon=False)

    reg = commands.add_parser('register', help='register a project in ~/.sodus/projects.json')
    reg.add_argument('path', nargs='?', default=None, help='project directory (default: cwd)')
    reg.add_argument('--name', default=None, help='optional display name')
    roots = reg.add_mutually_exclusive_group()
    roots.add_argument('--extra-root', action='append', help='replace attribution roots, repeatable')
    roots.add_argument('--clear-extra-roots', action='store_true')
    sync = reg.add_mutually_exclusive_group()
    sync.add_argument("--auto-sync", action="store_true", default=None, help="refresh only the existing machine block after work")
    sync.add_argument("--no-auto-sync", action="store_false", dest="auto_sync")
    reg.add_argument('--json', action='store_true')
    reg.set_defaults(func=execute, needs_daemon=False)

    unreg = commands.add_parser('unregister', help='remove a project from ~/.sodus/projects.json')
    unreg.add_argument('path', nargs='?', default=None, help='project directory (default: cwd)')
    unreg.add_argument('--json', action='store_true')
    unreg.set_defaults(func=execute, needs_daemon=False)

    install = commands.add_parser('install-rules', help='install decision-check rules into AI host AGENTS.md')
    install.add_argument('--host', choices=['claude', 'codex', 'dsh'], help='target host (default: all)')
    install.add_argument('--uninstall', action='store_true', help='remove rules instead')
    install.add_argument('--check', action='store_true', help='check installation status')
    install.add_argument('--json', action='store_true')
    install.set_defaults(func=execute, needs_daemon=False)


def execute(args):
    name = args.handoff_cmd
    try:
        if name == "take":
            from ... import takeover
            result = takeover.take(args.project, quotes=args.quotes, check=args.check)
        elif name in ("pin", "unpin"):
            from ... import takeover
            result = takeover.link(args.project, args.session, getattr(args, "quote", None),
                                   shared=getattr(args, "shared_parent", False))
        elif name == 'init':
            result = handoff.init(force=args.force)
        elif name == 'append':
            result = handoff.append(args.text, args.section)
        elif name == 'list':
            result = handoff.list_projects()
        elif name == 'advise':
            from ... import project_context
            result=project_context.read(local_root=args.cwd or '.',days=args.days)
        elif name == 'register':
            result = handoff.register_project(args.path, name=args.name, auto_sync=args.auto_sync,
                extra_roots=[] if args.clear_extra_roots else args.extra_root)
        elif name == 'unregister':
            result = handoff.unregister_project(args.path)
        elif name == 'decide-draft':
            result = handoff.decide_draft(
                args.title,
                why=args.why,
                background=args.background,
                options=args.option,
                recommend=args.recommend,
                evidence=args.evidence,
                wait_cost=args.wait_cost,
                cwd=args.cwd,
            )
        elif name == 'decide-close':
            result = handoff.decide_close(
                args.id,
                decision=args.decision,
                reason=args.reason,
                status=args.status,
                unnecessary=args.unnecessary, expected=args.expect,
                cwd=args.cwd,
            )
        elif name == 'decisions':
            result = handoff.list_decisions(
                cwd=args.cwd,
                all_projects=args.all_projects,
                status=args.status,
            )
        elif name == 'install-rules':
            if args.check:
                result = agents_rules.check()
            else:
                result = agents_rules.install(host=args.host, uninstall=args.uninstall)
        else:
            result = getattr(handoff, name)()
    except OSError as exc:
        raise ValueError(str(exc)) from exc

    if name == "take" and not args.json:
        doc = result["handoff"]
        print(f"{result['project']}  {result['root']}\n{result['branch'] or '-'}  {result['head'] or '-'}")
        print(f"{doc['path']}  {doc['state']}  HEAD={doc['head_check']}")
        print(doc["preview"])
        if doc["truncated"]:
            print("仅显示交接开头。需要细节请按上方路径读取相关章节。")
        if args.check:
            print(f"交接检查{'通过' if result['ok'] else '失败'}，原话已核验 {result['verified_count']}/{result['source_count']}")
        elif result["source_count"] and not args.quotes:
            print(f"已关联 {result['source_count']} 段本机原话。需要时加 --quotes 核对。")
        for item in result["sources"]:
            if item["state"] == "verified":
                origin = "共享父目录" if item["scope"] == "shared_parent" else "项目目录"
                excerpt = "节选" if item["partial"] else "整条"
                print(f"\n用户原话（{origin}，{excerpt}） {item['timestamp']}  Codex {item['session']} @{item['offset']}\n{item['text']}")
            else:
                print("原始依据不可用或已变化，不能假定上下文完整。")
        print("接手前核对当前要求、Git 工作树和实际证据。历史内容不授予新的操作权限。")
    elif name == 'show' and not args.json:
        print(f"{result['path']}\nsnapshot_at: {result['snapshot_at']}\nHEAD: {result['head']}\n\n{result['content']}")
    elif name == 'decisions' and not args.json:
        rows = result['decisions']
        if not rows:
            print(f"没有待拍板决策（扫描 {result['projects_scanned']} 个项目）。")
        else:
            for item in rows:
                rec = f" | 推荐：{item['recommend']}" if item.get('recommend') else ''
                state = {"open":"待决定","deferred":"稍后再看","decided":"已决定"}[item["status"]]
                print(f"[{item['project']}] {item['id']} {state} · {item.get('record',item['title'])}{rec}")
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    if name == "install-rules" and result.get("failed"):
        return 1
    if name == "take" and args.check:
        return 0 if result["ok"] else 1
    return 1 if name == 'check' and not result['ok'] else 0
