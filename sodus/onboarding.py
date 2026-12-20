"""Offline discovery and first-run checks. Discovery must never start a worker."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess

from . import agents, automation, config, routes

LABELS = {"codex":"Codex", "claude":"Claude Code", "dsh":"DeepSeek Harness",
          "opencode":"OpenCode", "pi":"Pi", "agy":"Antigravity"}


def connection_path(host, *, dsh_home=None, opencode_config=None):
    if host == "dsh":
        folder = Path(dsh_home).expanduser() if dsh_home else config.harness_home(host)
        return folder / "cordis.patch.yml"
    if host == "codex":
        return config.harness_home(host) / "config.toml"
    if host == "opencode":
        return Path(opencode_config or os.environ.get("OPENCODE_CONFIG")
                    or config.harness_home(host) / "opencode.json")
    return config.json_mcp_path(host)


def detected(host):
    if host == "dsh":
        cmd = agents._dsh_command()
        installed = bool(shutil.which(cmd[0]) and (cmd[1] == "headless" or Path(cmd[1]).is_file()))
    elif host in config.EXPLICIT_MODEL_VENDORS:
        installed = bool(shutil.which(agents._native_command(host)[0]))
    else:
        installed = bool(shutil.which(host))
    return installed


def host_info(host):
    if host not in config.HARNESS_VENDORS:
        raise ValueError("unknown harness")
    from .cli.commands import mcp

    installed = detected(host)
    try:
        path = connection_path(host)
        if not path.is_file():
            state = "missing"
        elif path.stat().st_size > 4 * 1024 * 1024:
            state = "oversize"
        else:
            state, _ = mcp._merge(host, path.read_text(encoding="utf-8"), False)
    except (ValueError, RuntimeError, OSError, TypeError):
        state = "unreadable"
    return dict(id=host, name=LABELS[host], detected=installed, connection=state,
                native=host in config.native_vendors(), authentication="unchecked")


CONNECTIONS = {
    "missing": "尚未连接", "configured": "已配置连接", "drift": "连接设置有变动",
    "disabled": "已停用", "remote": "使用远程连接", "unreadable": "无法读取设置",
    "oversize": "设置文件过大，已跳过",
}


def role_label(entry):
    route = entry["route"]
    if not route:
        return "尚未选择" if entry["source"] == "unset" else "设置需要修正"
    if not entry["known"]:
        return "找不到原来选择的工具"
    if route == "auto":
        return "按任务自动选择"
    if route.startswith("native-") and route[7:] in LABELS:
        return "这台电脑上的 " + LABELS[route[7:]]
    spec = routes.resolve(route)
    agent = agents.get(spec.agent) if spec else None
    if agent and route == spec.agent:
        return LABELS.get(agent.vendor, route) + "（单独配置）"
    return route


def inspect():
    roles = {role: {"route": name, "source": source, "known": bool(name and (name == "auto" or routes.resolve(name)))}
             for role, (name, source) in config.role_defaults().items()}
    return dict(version=config.VERSION, roles=roles, automation=automation.public(),
                hosts=[host_info(name) for name in config.HARNESS_VENDORS])


def _enable_work(settings, host, workspace, billing, included, background):
    if host == "dsh" and billing in ("subscription", "local"):
        raise ValueError("当前 DSH 接入使用 API 密钥，请按实际选择 API 或中转计费。")
    if not background or billing not in ("local","subscription","api","relay","credits"):
        raise ValueError("choose billing and explicitly allow background use")
    if (billing == "subscription") != included:
        raise ValueError("confirm included subscription quota only for a subscription")
    if not detected(host):
        raise ValueError("the selected command line tool is missing")
    if host in config.EXPLICIT_MODEL_VENDORS and not config.harness_model(host):
        raise ValueError("select the exact model in harness settings first")
    path = Path(workspace).expanduser().resolve(strict=True)
    if not path.is_dir() or path == Path(path.anchor) or path == Path.home().resolve():
        raise ValueError("select a specific project folder")
    name = "native-" + host
    grant = dict(level=2, roots=[str(path)], routes=[name], billing=[billing])
    expected = dict(default=name, allowed_providers=[name], billing={name:billing},
                    usage={name:"background"}, included_available=[name] if included else [])
    previous = settings.get("automation")
    if previous not in (None, {"level":1}, grant):
        raise ValueError("preserve existing automation settings; edit the policy separately")
    routing = settings.setdefault("routing",{})
    if not isinstance(routing,dict) or any(key in routing and routing[key]!=v for key,v in expected.items()):
        raise ValueError("existing routing settings would be replaced")
    hosts = settings.setdefault("harnesses",{})
    if not isinstance(hosts, dict):
        raise ValueError("invalid host settings")
    options = hosts.setdefault(host,{})
    if not isinstance(options, dict) or options.get("native", True) is not True:
        raise ValueError("native execution explicitly disabled")
    options["native"] = True
    routing.update(expected)
    settings["automation"] = grant
    stat = path.stat()
    return [str(path), stat.st_dev, stat.st_ino]


def configure(host, *, workspace=None, billing=None, included=False, background=False, apply=None):
    """Connect one host. Changing dispatch requires a separate, scoped user choice."""
    from . import setup_changes
    from .cli.commands import mcp
    setup_changes.guard()
    if host not in config.HARNESS_VENDORS:
        raise ValueError("unknown harness")
    path = connection_path(host)
    primary = config.config_path()
    if path.resolve() == primary.resolve():
        raise ValueError("host settings cannot point at Sodus settings")
    try:
        source = setup_changes.read(primary)
        settings = json.loads(source.lstrip("\ufeff")) if source is not None else {}
        if not isinstance(settings, dict):
            raise ValueError
        original = setup_changes.read(path)
        raw = (original or "").lstrip("\ufeff")
        state, merged = mcp._merge(host, raw.replace("\r\n","\n"), False)
    except (ValueError, TypeError, OSError):
        raise ValueError("settings are unreadable or unsafe; nothing changed") from None
    if state not in ("configured","missing"):
        raise ValueError("existing connection needs manual review; nothing changed")
    if state == "configured":
        merged = original
    else:
        if "\r\n" in raw:
            merged = merged.replace("\n","\r\n")
        if (original or "").startswith("\ufeff"):
            merged = "\ufeff" + merged
    binding = None
    updated = source
    if workspace is not None:
        binding = _enable_work(settings, host, workspace, billing, included, background)
        if source is None or settings != json.loads(source.lstrip("\ufeff")):
            updated = json.dumps(settings, ensure_ascii=False, indent=2) + "\n"
    elif billing or background or included:
        raise ValueError("select a project folder before configuring dispatch")
    elif source is None and state == "missing":
        updated = json.dumps(dict(automation=dict(level=1)), indent=2) + "\n"
    result = setup_changes.apply(host, [(primary,source,updated),(path,original,merged)], binding, apply)
    return dict(**result, connection=state, workspace=binding[0] if binding else None,
                billing=billing, path=str(path), limits_changed=updated!=source)


def undo(*, apply=None):
    from . import setup_changes
    return setup_changes.undo(apply,connection_path)


def check(host):
    """Test the registered local bridge. Never execute a command supplied by a host file."""
    from .cli.commands import mcp
    info = host_info(host)
    if info["connection"] != "configured":
        return {**info, "bridge":False, "reason":CONNECTIONS[info["connection"]]}
    requests = [{"jsonrpc":"2.0","id":i,"method":m,"params":{}}
                for i,m in enumerate(["initialize","tools/list"],1)]
    try:
        proc = subprocess.run([mcp.COMMAND, *mcp.ARGS], cwd=Path(__file__).resolve().parents[1],
                              input="".join(json.dumps(q)+"\n" for q in requests), capture_output=True,
                              timeout=15, creationflags=config.NO_WINDOW, encoding="utf8")
        hello, tools = [json.loads(s)["result"] for s in proc.stdout.splitlines()]
        names = {item["name"] for item in tools["tools"]}
        ok = (proc.returncode == 0 and hello["serverInfo"]["version"] == config.VERSION
              and {"sodus_context", "sodus_work", "sodus_task_context"} <= names)
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        ok = False
    return {**info, "bridge":ok, "reason":"本机连接程序正常" if ok else "本机连接程序未响应或版本不一致"}


def add(sub):
    parser = sub.add_parser("setup", help="inspect hosts without sending a model request")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--open", action="store_true", help="open the local Sodus window on demand")
    mode.add_argument("--host", choices=config.HARNESS_VENDORS)
    mode.add_argument("--undo", action="store_true", help="preview undo for the last connection")
    parser.add_argument("--check", action="store_true", help="check the expected local bridge without a model request")
    parser.add_argument("--workspace", help="enable background work in one project folder")
    parser.add_argument("--billing", choices=("local","subscription","api","relay","credits"))
    parser.add_argument("--included", action="store_true", help="subscription has included quota")
    parser.add_argument("--background", action="store_true", help="account permits background use")
    parser.add_argument("--apply", metavar="PREVIEW", help="apply the exact preview")
    parser.add_argument("--json", action="store_true")
    parser.set_defaults(func=run, needs_daemon=False, skip_setup=True)


def run(args):
    if args.open:
        if any([args.json,args.check,args.apply,args.workspace,args.billing,args.included,args.background]):
            raise ValueError("--open does not accept configuration changes")
        from .workbench import launch
        return launch()
    if args.check:
        if not args.host or any([args.apply,args.billing,args.workspace,args.included,args.background]):
            raise ValueError("--check requires just --host")
        result = check(args.host)
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
        else:
            print(result["name"], result["reason"], "· 尚未验证宿主是否已加载、账号是否可用")
        return int(not result["bridge"])
    if args.undo or args.host:
        if args.undo and any([args.workspace, args.billing, args.included, args.background]):
            raise ValueError("cannot combine undo with connection options")
        try:
            result = undo(apply=args.apply) if args.undo else configure(
                args.host, workspace=args.workspace, billing=args.billing, included=args.included,
                background=args.background, apply=args.apply)
        except OSError as exc:
            raise ValueError("cannot access the selected settings or project folder") from exc
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(LABELS[result["host"]])
            if result.get("path"):
                print("连接位置",result["path"])
            if result.get("workspace"):
                print("允许在此项目后台执行任务", result["workspace"])
            elif result.get("limits_changed"):
                print("仅查询进度和记录任务，暂不允许派工。")
            elif not args.undo:
                print("保留 Sodus 原有权限和执行设置。")
            if result["action"] == "preview":
                print("将更新", "、".join(result["changes"]) or "没有需要修改的文件")
                if result["changes"] or args.undo:
                    print("确认后在刚才的命令后加 --apply", result["token"])
            else:
                print("已还原" if args.undo else "配置已就绪。请在新会话中验证连接。")
        return 0
    if args.apply or args.workspace or args.billing or args.included or args.background:
        raise ValueError("select one host first")
    view = inspect()
    if args.json:
        print(json.dumps(view, ensure_ascii=False, indent=2))
        return 0
    print("Sodus", config.VERSION, " · 连接检查")
    for host in view["hosts"]:
        detected = "已找到" if host["detected"] else "未找到命令行工具"
        print(f"  {host['name']}    {detected} · {CONNECTIONS[host['connection']]}")
    roles = [view["roles"][key] for key in ("planner", "executor", "plan_review")]
    if all(not item["route"] and item["source"] == "unset" for item in roles):
        print("还没选择由谁处理任务。只查询进度时无需选择。")
    elif all(item["route"] == roles[0]["route"] and item["known"] for item in roles):
        print(f"规划、执行和复核默认都用{role_label(roles[0])}。")
        print("这三步按需进行。需要不同模型复核时，请另外指定。")
    else:
        for title, entry in zip(("制订计划", "执行任务", "复核结果"), roles):
            print(f"  {title}    {role_label(entry)}")
    print("本次只检查本机设置，未验证登录或调用模型。")
    print("预览接入可运行 sodus setup --host codex，将 codex 换成要连接的工具。")
    print("查看技术详情可运行 sodus setup --json")
    return 0
