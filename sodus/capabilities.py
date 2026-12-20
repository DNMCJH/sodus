"""Read-only launch preview. Declared capabilities do not prove tool access."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tomllib

from . import agents, config, profiles, routes
from .mcp_catalog import FALLBACKS, TOOLS, catalog_digest

_PACKAGES = {"dsh": "@deepseek-ai/dsh", "codex": "@openai/codex",
             "claude": "@anthropic-ai/claude-code", "opencode": "opencode-ai",
             "pi": "@earendil-works/pi-coding-agent"}


def effective_home(spec, provider_name, profile=None):
    if spec.native:
        return config.harness_home(spec.vendor)
    if spec.vendor in ("claude", "codex"):
        return profiles.dir_of(profile) / spec.name / provider_name
    if spec.vendor == "dsh":
        return Path.home() / ".dsh"
    return Path.home() / ".config" / "opencode"


def home_id(home: Path) -> str:
    resolved = str(home.resolve())
    # Concurrent mkdir can change PATH_NOT_FOUND to FILE_NOT_FOUND mid-resolve.
    # Windows then leaves a transient device prefix. Recheck rather than strip
    # a potentially meaningful prefix from a real device or junction target.
    if os.name == "nt" and resolved.startswith("\\\\?\\") and not str(home).startswith("\\\\?\\"):
        resolved = str(home.resolve())
    return hashlib.sha256(os.path.normcase(resolved).encode()).hexdigest()[:16]


def _count(path: Path, key: str) -> int | None:
    try:
        text = path.read_text(encoding="utf-8-sig")
        data = tomllib.loads(text) if path.suffix == ".toml" else json.loads(text)
        value = data.get(key, {}) if isinstance(data, dict) else None
        return len(value) if isinstance(value, (dict, list)) else None
    except (OSError, ValueError):
        return None


def _inventory(spec, home):
    vendor = spec.vendor
    user = config.harness_home(vendor)
    out = dict(mode="native" if spec.native else "managed", home_id=home_id(home),
               same_as_user=home_id(home) == home_id(user), exists=home.is_dir(),
               mcp_servers=None, plugins=None, skills=None, instructions=None)
    if vendor in ("pi", "agy"):
        out["mcp_servers"] = _count(config.json_mcp_path(vendor), "mcpServers")
        if vendor == "agy":
            # The CLI's resource discovery differs from the IDE and legacy folders.
            return out
    if not home.is_dir():
        return out
    out["skills"] = sum(1 for f in (home / "skills").glob("*/SKILL.md") if f.is_file())
    out["instructions"] = (home / ("CLAUDE.md" if vendor == "claude" else "AGENTS.md")).is_file()
    if vendor == "codex":
        out["mcp_servers"] = _count(home/"config.toml", "mcp_servers")
        out["plugins"] = _count(home/"config.toml", "plugins")
    elif vendor == "claude":
        out["mcp_servers"] = _count(config.claude_mcp_path() if spec.native else home/".claude.json", "mcpServers")
        out["plugins"] = _count(home/"settings.json", "enabledPlugins")
    elif vendor == "opencode":
        out["mcp_servers"] = _count(home/"opencode.json", "mcp")
        out["plugins"] = _count(home/"opencode.json", "plugin")
    return out


def local_version(spec):
    """Only trust a matching local package next to an npm launcher."""
    exe = shutil.which(spec.command[0])
    if not exe:
        return None
    package = _PACKAGES.get(spec.vendor)
    if not package:
        return None
    base = Path(exe).resolve().parent
    roots = [base/"node_modules"/package, base.parent/package, base.parent]
    if spec.vendor == "dsh" and spec.command[1] != "headless":
        roots.insert(0, Path(spec.command[1]).parent.parent)
    for root in roots:
        try:
            meta = json.loads((root/"package.json").read_text(encoding="utf-8"))
            if isinstance(meta, dict) and meta.get("name") == package and isinstance(meta.get("version"), str):
                return meta["version"]
        except (OSError, ValueError):
            continue
    return None


def _observed(run_id: str) -> dict:
    """Consult an existing run without performing migrations or changing its bill."""
    path = config.HOME / "sodus.sqlite3"
    if not path.is_file():
        raise KeyError(run_id)
    conn = sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)
    try:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM run WHERE id=? AND workspace_id=?",
                           (run_id, config.workspace_id())).fetchone()
    finally:
        conn.close()
    if not row:
        raise KeyError(run_id)
    usage = json.loads(row["usage_json"] or "{}")
    usage = usage if isinstance(usage, dict) else {}
    attempts = usage.get("attempts") or []
    if not isinstance(attempts, list) or any(not isinstance(a, dict) for a in attempts):
        raise ValueError("invalid attempt data")
    last = attempts[-1] if attempts else {}
    result = dict(run_id=run_id, route=row["route"], agent=row["agent"], provider=row["provider"],
                  recorded_cost=usage.get("cost"), currency=usage.get("currency"),
                  cost_basis=usage.get("cost_basis"), reported_model=last.get("reported_model"),
                  continuation=last.get("continuation"), used_tools=last.get("used_tools"),
                  config_mode=last.get("config_mode"), harness_version=last.get("harness_version"),
                  sent_model=last.get("sent_model"), model_status=last.get("model_status"),
                  meter_observed=last.get("meter_observed"),
                  reported_session_cost_usd=last.get("reported_session_cost_usd"),
                  tokens={key: usage.get(key) for key in ("input_tokens", "output_tokens", "cache_read", "cache_write")},
                  source="recorded", receipt=last.get("receipt"))
    previous = result.get("receipt") or {}
    replay_usage = (previous.get("source") == "codex_turn_context"
                    and result["continuation"] in ("resumed","forked") and not previous.get("usage_scope"))
    if (row["agent"] in ("dsh", "native-dsh", "codex", "native-codex", "opencode-gemini",
                          "opencode-glm", "native-opencode") and (not previous or replay_usage)
            and row["started_at"] and row["ended_at"] and len(attempts) <= 1):
        from . import codex_receipt, dsh_usage
        spec = agents.get(row["agent"])
        if spec is None:
            return result
        home = effective_home(spec, row["provider"], row["profile"])
        ref = json.loads(row["session_ref_json"] or "{}")
        if not isinstance(ref, dict) or not row["cwd"]:
            return result
        if ref.get("cwd") and Path(ref["cwd"]).resolve() != Path(row["cwd"]).resolve():
            return result
        # Legacy references could leave cwd empty. The native header must still match.
        ref["cwd"] = row["cwd"]
        if ref.get("home_id") and ref["home_id"] != home_id(home):
            return result
        reader = codex_receipt if spec.vendor == "codex" else dsh_usage
        attempt = dict(
            usage=usage, session_ref=ref, started_at=last.get("started_at") or row["started_at"],
            ended_at=last.get("ended_at") or row["ended_at"])
        if spec.vendor == "opencode":
            from . import opencode_receipt
            evidence = opencode_receipt.for_attempt(attempt)
        else:
            evidence = reader.for_attempt(home, attempt)
        if evidence:
            result.update(receipt=evidence, source="native_replay")
            if evidence.get("turn_tokens") and evidence["turn_tokens"] != result["tokens"]:
                result["recorded_tokens"] = result["tokens"]
                result["tokens"] = evidence["turn_tokens"]
            if evidence.get("reported_model"):
                result["reported_model"] = evidence["reported_model"]
                if result.get("sent_model"):
                    result["model_status"] = ("matched" if result["reported_model"]==result["sent_model"]
                                              else "mismatch")
    return result


def describe(route_name: str = "", run_id: str = "") -> dict:
    # Existing clients already understand /capabilities, even before sodus_context.
    advertised = dict(version=config.VERSION, tool_catalog=catalog_digest(TOOLS),
                      fallbacks=dict(FALLBACKS))
    if run_id:
        if route_name:
            raise ValueError("choose either route or run_id")
        return {"capability_version": 1, "sodus": advertised, "routes": [], "observed": _observed(run_id)}
    names = [route_name] if route_name else list(routes.load()) + [
        "native-" + vendor for vendor in config.native_vendors()
    ]
    result = []
    for name in dict.fromkeys(names):
        route = routes.resolve(name)
        if not route:
            raise KeyError(name)
        spec = agents.get(route.agent)
        if not spec or not route.providers:
            result.append(dict(route=name, installed=False, reason="missing adapter or provider"))
            continue
        home = effective_home(spec, route.primary)
        result.append(dict(
            route=name, agent=spec.name, harness=spec.vendor, version=local_version(spec),
            installed=not agents.unavailable(spec), model=route.model, provider=route.primary,
            model_required=spec.model_required,
            billing=routes.billing_source(route.primary), permitted=routes.permitted(route.primary),
            configuration=_inventory(spec, home),
            capabilities=dict(resume=bool(spec.resume_mode), fork=bool(spec.fork_mode),
                              model=spec.vendor in ("codex", "claude", "opencode", "pi", "agy"),
                              effort=spec.supports_effort, input_kinds=list(spec.input_kinds)),
            observed=None,
        ))
    from . import discovery
    return {"capability_version": 1, "sodus": advertised, "routes": result,
            "model_catalog": discovery.summary()}
