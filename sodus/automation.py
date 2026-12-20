"""Operator-defined ceilings for MCP actions and the daemon's run admission path."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from . import config, routes

_READ = {"sodus_context", "sodus_work", "sodus_task_context", "sodus_capabilities",
         "sodus_dispatch_preview", "sodus_run_status", "sodus_proposals", "sodus_cost_today",
         "sodus_memory_candidates", "sodus_ask_status", "sodus_handoff_show", "sodus_handoff_list",
         "sodus_handoff_check", "sodus_handoff_decisions", "sodus_plan", "sodus_queue"}
_RECORD = {"sodus_task_create", "sodus_task_revise"}


def settings():
    """Missing policy retains legacy behavior. Malformed policy never enables work."""
    path = config.config_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (ValueError, OSError):
        return {"level": 0, "invalid": True}
    if isinstance(data, dict) and "automation" not in data:
        return None
    raw = data.get("automation") if isinstance(data, dict) else None
    if (not isinstance(raw, dict) or type(raw.get("level")) is not int
            or raw["level"] not in range(4) or raw.keys() - {"level", "roots", "routes", "billing"}
            or any(not isinstance(raw.get(k, []), list)
                   or any(not isinstance(s, str) or not s.strip() for s in raw[k])
                   for k in ("roots","routes","billing") if k in raw)):
        return {"level": 0, "invalid": True}
    return raw


def public():
    policy = settings()
    if policy is None:
        return dict(level=None, mode="legacy")
    return dict(level=policy["level"], mode="restricted", invalid=bool(policy.get("invalid")),
                grant_configured=all(policy.get(k) for k in ("roots","routes","billing")),
                continuous=policy["level"] == 3)


def allowed(name, args, policy):
    if policy is None:
        return True
    if name == "sodus_queue":
        return args.get("action", "list") == "list"
    if name == "sodus_plan":
        action = args.get("action", "status")
        return action in ("status", "schedule", "inbox") or (
            policy["level"] == 3 and action in ("execute", "pause", "cancel", "resume"))
    if name in _READ:
        return True
    if name in _RECORD:
        return policy["level"] >= 1
    return name == "sodus_run" and policy["level"] >= 2


def guard_request(path, body, depth):
    """Protect the HTTP path too, including clients that cache an earlier tool list."""
    policy = settings()
    if path == "/runs" and depth != "0":
        raise ValueError("recursion_denied")
    if policy is None or path == "/dispatch/preview" or (
        path.startswith("/plans/") and path.endswith(("/schedule","/cancel","/pause"))
    ):
        return
    if policy["level"] == 3 and path.startswith("/plans/") and path.endswith(("/execute", "/resume")):
        return  # The plan must carry reviewed limits and pass a fresh per-node grant check.
    if policy["level"] >= 1 and (path == "/tasks" or
            (path.startswith("/tasks/") and path.endswith("/revisions"))):
        return
    if (path.startswith("/runs/") and path.endswith("/stop")) or (path.startswith("/queue/") and path.endswith("/cancel")):
        return  # The local operator must always be able to stop work.
    if path != "/runs" or policy["level"] < 2:
        raise ValueError("automation forbids this action")
    if isinstance(body, dict):
        # The CLI serializes neutral defaults that MCP normally leaves out.
        neutral = {"profile":"","parent_run_id":None,"effort":"","model":"","wait":0.0,
                   "verify":True,"propose":False,"no_memory":False,"allow_expensive":False,
                   "force_review":False,"skip_review":False,"clarify_first":False}
        body = {k:v for k,v in body.items() if k not in neutral or v != neutral[k]}
    fields = {"request_id","task_id","dispatch","route","cwd","queue","note","first_revision"}
    if isinstance(body, dict) and body.get("continue_run"):
        fields.update(("continue_run","session_mode"))
    if (not isinstance(body, dict) or not isinstance(body.get("request_id"), str)
            or not body["request_id"].strip() or not isinstance(body.get("dispatch"), dict)
            or not body["dispatch"].get("expected") or not body.get("cwd")
            or body.keys() - fields
            or body.get("route")):
        raise ValueError("automation requires pinned dispatch, cwd and request_id")
    _scope(body["cwd"], policy)


def _scope(cwd, policy):
    if not isinstance(cwd,(str,Path)):
        raise ValueError("automation workspace denied")
    path = Path(cwd)
    if not path.is_absolute() or not path.is_dir() or not any(
        Path(root).is_absolute() and Path(root).is_dir() and path.resolve().is_relative_to(Path(root).resolve())
        for root in policy.get("roots", [])
    ):
        raise ValueError("automation workspace denied")


def authorize(cwd, selected):
    """Validate the chosen endpoint, not just the caller's suggested candidates."""
    policy = settings()
    if policy is None:
        return None
    if policy["level"] < 2 or not selected:
        raise ValueError("automation requires a permitted dispatch")
    _scope(cwd, policy)
    billing = selected.get("billing")
    provider = selected.get("provider")
    if not provider or routes.billing_source(provider) != billing or not routes.background_allowed(provider):
        raise ValueError("automation background use denied; confirm provider usage and remaining quota")
    if (selected["route"] not in policy.get("routes", [])
            or billing not in policy.get("billing", []) or billing in (None,"unknown")
            or billing == "subscription" and not selected.get("included")):
        raise ValueError("automation route or billing denied")
    return hashlib.sha256(json.dumps(policy, sort_keys=True).encode()).hexdigest()



def notices(sent, now):
    """Only caller-configured, time-limited notes. State lasts for one stdio connection."""
    items = config.load_config().get("notices", [])
    active, fresh = {}, []
    for note in items if isinstance(items, list) else []:
        if not isinstance(note, dict):
            continue
        key, text, expiry = (note.get(k) for k in ("id", "message", "expires_at"))
        if (not isinstance(key, str) or not 0 < len(key) <= 64
                or not isinstance(text, str) or not 0 < len(text) <= 500
                or type(expiry) not in (float, int) or not now < expiry < 253402214400):
            continue
        active[key] = text
    for key, text in active.items():
        if text != sent.get(key):
            fresh.append(dict(id=key, message=text))
    sent.clear()
    sent.update(active)
    return fresh
