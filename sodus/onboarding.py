"""Offline discovery and first-run checks. Discovery must never start a worker."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil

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


def host_info(host):
    if host not in config.HARNESS_VENDORS:
        raise ValueError("unknown harness")
    from .cli.commands import mcp

    if host == "dsh":
        cmd = agents._dsh_command()
        installed = bool(shutil.which(cmd[0]) and (cmd[1] == "headless" or Path(cmd[1]).is_file()))
    elif host in config.EXPLICIT_MODEL_VENDORS:
        installed = bool(shutil.which(agents._native_command(host)[0]))
    else:
        installed = bool(shutil.which(host))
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


def add(sub):
    parser = sub.add_parser("setup", help="inspect hosts without sending a model request")
    parser.add_argument("--json", action="store_true")
    parser.set_defaults(func=run, needs_daemon=False, skip_setup=True)


def run(args):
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
    print("查看技术详情可运行 sodus setup --json")
    return 0
