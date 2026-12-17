"""Idempotent host configuration for the stdio HTTP bridge."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import tomllib
from datetime import datetime

from ... import config

def _mcp_command() -> str:
    """The host must not pop a console window for an stdio server.

    A GUI host (DSH, Claude, Codex) spawns this command itself; on Windows a
    console-subsystem python.exe gets its own visible console. pythonw.exe
    keeps the same stdio pipes without a window.
    """
    if os.name == "nt":
        candidate = Path(sys.executable).with_name("pythonw.exe")
        if candidate.exists():
            return str(candidate)
    return sys.executable


COMMAND = _mcp_command()
ARGS = ["-m", "sodus", "mcp"]


def add_install(parser):
    sub = parser.add_subparsers(dest="mcp_command")
    p = sub.add_parser("install", help="configure Codex / Claude / DSH / opencode / Pi / agy MCP")
    p.add_argument("--host", action="append", help="codex|claude|dsh|opencode|pi|agy; repeat or comma-separate")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--uninstall", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--dsh-home")
    p.add_argument("--opencode-config", help="override opencode config file path")
    p.set_defaults(func=install, needs_daemon=False)

    p = sub.add_parser("guidance", help="preview Sodus guidance in local host instruction files")
    p.add_argument("--host", choices=config.HARNESS_VENDORS)
    p.add_argument("--remove", action="store_true", help="preview removal of the managed block")
    p.add_argument("--legacy", action="store_true", help="preview technical fragments of old guidance; use --remove for restore")
    p.add_argument("--apply", metavar="PREVIEW", help="apply an exact preview for one host")
    p.set_defaults(func=guidance_cmd, needs_daemon=False, skip_setup=True)


def guidance_cmd(args):
    from ... import agents_rules
    try:
        result = agents_rules.guidance(args.host, remove=args.remove, apply=args.apply, legacy=args.legacy)
    except OSError as exc:
        raise ValueError("failed to update host guidance") from exc
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _yaml():
    try:
        import yaml
        return yaml
    except ImportError:
        raise ValueError("DSH 配置需要 PyYAML；请安装 PyYAML") from None


def _protected(entry):
    """Never take over an explicitly disabled or remote connection by installing locally."""
    if entry.get("enabled") is False or entry.get("disabled") is True:
        return "disabled"
    if ("url" in entry or "serverUrl" in entry or
            entry.get("type") in ("http", "sse", "remote", "streamable-http")):
        return "remote"
    return None


def _codex(text, uninstall):
    data = tomllib.loads(text)
    servers = data.get("mcp_servers", {})
    if not isinstance(servers, dict):
        raise ValueError("mcp_servers must be a table")
    current = servers.get("sodus")
    if current is not None and not isinstance(current, dict):
        raise ValueError("sodus must be a table")
    launch = {"command": COMMAND, "args": ARGS}
    expected = {**(current or {}), **launch}
    state = "missing" if current is None else "configured" if current == expected else "drift"
    if not uninstall:
        protected = _protected(current or {})
        if protected or state == "configured":
            return protected or state, text
    elif current is None:
        return state, text

    # Only the parent table owns launch fields. Subtables belong to the user.
    headers = list(re.finditer(r'(?m)^[ \t]*(\[\[?[^\n]+\]\]?)[ \t]*(?:#.*)?$', text))
    spans = []
    for i, match in enumerate(headers):
        parsed = tomllib.loads(match.group(1).strip()).get("mcp_servers", {})
        if isinstance(parsed, dict) and "sodus" in parsed and (uninstall or parsed["sodus"] == {}):
            end = headers[i + 1].start() if i + 1 < len(headers) else len(text)
            spans.append((match.start(), end))
    if current is not None and not spans:
        raise ValueError("cannot safely edit an inline or implicit sodus table")

    updated = text
    if current is None:
        updated = text.rstrip() + "\n\n[mcp_servers.sodus]\n"
        for key, value in launch.items():
            updated += f"{key} = {json.dumps(value, ensure_ascii=False)}\n"
    for start, end in reversed(spans):
        block = "" if uninstall else updated[start:end]
        if not uninstall:
            for key, value in launch.items():
                if current.get(key) == value:
                    continue
                line = f"{key} = {json.dumps(value, ensure_ascii=False)}"
                pattern = rf"(?m)^[ \t]*{key}[ \t]*=.*$"
                block, count = re.subn(pattern, lambda _: line, block)
                if not count:
                    block += ("" if block.endswith("\n") else "\n") + line + "\n"
        updated = updated[:start] + block + updated[end:]

    # Check the entire parsed document, including user fields under sodus.env.
    if uninstall:
        servers.pop("sodus")
    else:
        servers["sodus"] = expected
    after = tomllib.loads(updated)
    data.setdefault("mcp_servers", servers)
    after.setdefault("mcp_servers", {})
    if after != data:
        raise ValueError("cannot safely preserve TOML settings")
    return state, updated


def _merge(host, text, uninstall):
    if host == "codex":
        return _codex(text, uninstall)
    expected = {"command": COMMAND, "args": ARGS}
    if host in ("claude", "opencode", "pi", "agy"):
        data = json.loads(text) if text.strip() else {}
        key = 'mcp' if host == 'opencode' else 'mcpServers'
        if not isinstance(data, dict) or not isinstance(data.get(key, {}), dict):
            raise ValueError(f"{key} must be an object")
        current = data.get(key, {}).get('sodus')
        if current is not None and not isinstance(current, dict):
            raise ValueError("sodus must be an object")
        protected = _protected(current or {})
        if protected and not uninstall:
            return protected, text
        if host == "opencode":
            expected = {"type": "local", "command": [COMMAND, *ARGS], "enabled": True}
        elif host == "claude":
            expected["type"] = "stdio"
        if uninstall:
            data.get(key, {}).pop('sodus', None)
        else:
            merged = dict(current or {})
            merged.update(expected)
            data.setdefault(key, {})['sodus'] = merged
            expected = merged
        updated = json.dumps(data, ensure_ascii=False, indent=2) + '\n'
    else:
        yaml = _yaml()
        try:
            data = yaml.safe_load(text) if text.strip() else []
        except yaml.YAMLError as exc:
            # PyYAML includes the original line, which may contain inline credentials.
            mark = getattr(exc, "problem_mark", None)
            where = f" at line {mark.line + 1}" if mark else ""
            raise ValueError("invalid DSH YAML" + where) from None
        if not isinstance(data, list):
            raise ValueError("cordis.patch.yml must contain a patch array")
        expected = {"name": "@deepseek-ai/dsh-mcp-client", "config": dict(expected, serverName="sodus", transport="stdio", toolCallTimeoutMs=600000)}
        matches = []
        for patch in data:
            if not isinstance(patch, dict):
                raise ValueError("patch entries must be objects")
            entries = patch.get('insert', [])
            if not isinstance(entries, list):
                raise ValueError("insert must be an array")
            for entry in entries:
                if isinstance(entry, dict) and entry.get('name') == expected['name'] and isinstance(entry.get('config'), dict) and entry['config'].get('serverName') == 'sodus':
                    matches.append(entry)
        if len(matches) > 1 and not uninstall:
            raise ValueError("multiple DSH sodus entries; refusing to merge different settings")
        current = matches[0] if matches else None
        if current and not uninstall:
            protected = _protected(current) or _protected(current["config"])
            if protected:
                return protected, text
        for patch in data:
            if 'insert' in patch:
                patch['insert'] = [e for e in patch['insert'] if e not in matches]
        if not uninstall:
            if matches:
                merged = dict(matches[0])
                cfg = dict(merged.get('config') or {})
                cfg.update(expected['config'])
                merged.update(expected)
                merged['config'] = cfg
                expected = merged
            data.append({'insert': [expected]})
        data = [p for p in data if p != {'insert': []}]
        updated = yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
    state = 'missing' if current is None else ('configured' if current == expected else 'drift')
    if (uninstall and current is None) or (not uninstall and state == 'configured'):
        updated = text
    return state, updated


def install(args):
    defaults = ["codex","claude","dsh","opencode"] + [
        v for v in config.native_vendors() if v in ("pi","agy")]
    hosts = list(dict.fromkeys(h.strip() for item in (args.host or defaults) for h in item.split(',')))
    if any(h not in config.HARNESS_VENDORS for h in hosts):
        raise ValueError("--host must be codex|claude|dsh|opencode|pi|agy")
    failed = False
    for host in hosts:
        if host == "dsh":
            path = Path(args.dsh_home).expanduser() if args.dsh_home else config.harness_home("dsh")
            if not (args.dsh_home or os.environ.get("DSH_HOME") or config.harness_options("dsh").get("home") or path.is_dir()):
                print("dsh: missing — 跳过 DSH：未找到配置目录")
                continue
            path = path / "cordis.patch.yml"
        elif host == "codex":
            path = config.harness_home("codex") / "config.toml"
        elif host in ("claude","pi","agy"):
            path = config.json_mcp_path(host)
        else:
            path = Path(args.opencode_config or os.environ.get("OPENCODE_CONFIG")
                        or config.harness_home("opencode") / "opencode.json")
        try:
            text = path.read_text(encoding='utf-8') if path.exists() else ''
            state, updated = _merge(host, text, args.uninstall)
            print(f'{host}: {state} ({path})')
            if args.check or state in ("disabled", "remote"):
                failed |= state != 'configured'
            elif updated != text:
                if args.dry_run:
                    print(f'  dry-run: would {"uninstall" if args.uninstall else "install"} sodus')
                else:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    if path.exists():
                        backup = path.with_name(path.name + '.bak-' + datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
                        shutil.copy2(path, backup)
                    fd, temp_name = tempfile.mkstemp(prefix=path.name + '.', suffix='.tmp', dir=path.parent)
                    try:
                        with os.fdopen(fd, 'w', encoding='utf-8', newline='') as stream:
                            stream.write(updated)
                            stream.flush()
                            os.fsync(stream.fileno())
                        os.replace(temp_name, path)
                    finally:
                        if os.path.exists(temp_name):
                            os.unlink(temp_name)
        except (json.JSONDecodeError, tomllib.TOMLDecodeError, UnicodeError):
            print(f"{host}: drift — invalid configuration syntax or encoding; no changes")
            failed = True
        except (ValueError, OSError, TypeError) as exc:
            print(f'{host}: drift — 配置无效，未写入：{exc}')
            failed = True
    return int(failed)
