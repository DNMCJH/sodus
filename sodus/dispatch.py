"""Deterministic preflight for explicitly listed harnesses. No model calls."""
from __future__ import annotations

import hashlib
import hmac
import json

from . import agents, budget, capabilities, config, profiles, providers, routes, scheduler


def _names(value, field):
    if not isinstance(value, list) or not value or not all(
        isinstance(x, str) and x.strip() == x and x for x in value
    ):
        raise ValueError(f"dispatch {field} requires a non-empty list of names")
    return list(dict.fromkeys(value))


def _fingerprint(row, provider, spec):
    # The binding covers the route, provider address, model flags and profile
    # location. No endpoint URL or secret is returned or written to the event.
    data = [row, provider.base_url, provider.protocol, provider.wire_api,
            provider.key_secret, spec.command, capabilities.local_version(spec)]
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def _profile_files(spec) -> list:
    """Detect provider switches without opening credentials or exporting paths."""
    if not spec.native:
        return []
    home = config.harness_home(spec.vendor)
    tracked = {
        "codex": ("config.toml","auth.json"),
        "claude": ("settings.json",".credentials.json"),
        "opencode": ("opencode.json","opencode.jsonc"),
        "dsh": ("cordis.patch.yml",),
        "pi": ("settings.json","models.json","mcp.json","auth.json"),
        "agy": ("antigravity-cli/settings.json","config/mcp_config.json"),
    }
    result = []
    for name in tracked.get(spec.vendor, ()):
        try:
            stat = (home / name).stat()
            result.append((name, stat.st_size, stat.st_mtime_ns, stat.st_ino))
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise ValueError("cannot inspect harness configuration") from exc
    return result


def credential_stamp(provider, secrets=None):
    """Bind to one managed credential, not to the whole secrets file.

    Do not create a daemon token during an offline preview. Once a service
    is available, offline approvals must be refreshed before use.
    """
    if not provider.key_secret:
        return None
    value = providers.secret_value(provider, config.load_secrets() if secrets is None else secrets)
    if not value:
        return None
    try:
        local = (config.HOME / "token").read_bytes().strip()
    except FileNotFoundError:
        return "offline"
    return hmac.digest(local, b"sodus:account:v1\0" + value.encode(), "sha256").hex()


def session_identity(spec, provider, profile, directory, *, secrets=None):
    """Pin non-secret endpoint, home and filesystem identity across native continuations."""
    from pathlib import Path
    folder = Path(directory).resolve(strict=True)
    stat = folder.stat()
    home = capabilities.effective_home(spec, provider.name, profile)
    data = [str(folder), stat.st_dev, stat.st_ino, spec.name, spec.command, profile,
            capabilities.home_id(home), provider.name, provider.protocol, provider.base_url,
            provider.model, provider.wire_api, provider.key_secret, _profile_files(spec)]
    stamp = credential_stamp(provider,secrets)
    if stamp:
        data.append(stamp)
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def route_id(name: str) -> str | None:
    """Fingerprint the current routing configuration, excluding credentials."""
    route = routes.resolve(name)
    spec = route and agents.get(route.agent)
    if not spec or not route:
        return None
    cfg = profiles.read()
    table = providers.load()
    data = [route.to_json(), spec.command, capabilities.local_version(spec), config.active_profile()]
    if spec.native:
        data.extend(_profile_files(spec))
    else:
        data.extend([cfg.model, cfg.effort])
    for key in route.providers:
        provider = table.get(key)
        if not provider:
            return None
        binding = [provider.base_url, provider.protocol, provider.wire_api, provider.model,
                   provider.key_secret, routes.billing_source(key), routes.usage_scope(key),
                   capabilities.home_id(capabilities.effective_home(spec,key))]
        stamp = credential_stamp(provider)
        if stamp:
            binding.append(stamp)
        if provider.limits is not None:
            binding.append(provider.limits)
        data.append(binding)
    return hashlib.sha256(json.dumps(data,sort_keys=True).encode()).hexdigest()


def compare(request):
    """Compare the first named route, rules-only auto and a constrained selection."""
    from .routing import decide
    args = dict(request)
    goal = args.pop("compare")
    if not isinstance(goal, str) or not goal.strip():
        raise ValueError("compare requires a goal")
    result = preview(args)
    first = args["candidates"][0]
    auto = decide({"goal":goal}, "auto", preview=True)
    def explain(name):
        if not name:
            return dict(route=None, reasons=["no_available_route"])
        rows = [r for r in result["options"] if r["route"] == name]
        if not rows:
            rows = preview({"candidates":[name]})["options"]
        return next((r for r in rows if not r["reasons"]), rows[0])
    result["comparison"] = dict(explicit=explain(first), auto=explain(auto["route"]),
                                auto_basis="rules_only", candidates=result["selected"],
                                fallback=(auto.get("fallback") or {}).get("reason"))
    scoring = (auto.get("recommendation") or {}).get("scoring") or {}
    result["comparison"]["verification"] = (auto.get("assessment") or {}).get("verification", "unknown")
    if scoring:
        selected = next((row for row in scoring["candidates"] if row["route"] == auto["route"]), {})
        result["comparison"]["verification"] = scoring["verification"]
        result["comparison"]["knowledge"] = selected.get("knowledge")
        result["comparison"]["knowledge_delta"] = selected.get("knowledge_delta", 0.0)
    return result


def preview(request: dict) -> dict:
    if not isinstance(request, dict) or request.keys() - {"candidates", "billing", "harness", "model", "input_kinds"}:
        raise ValueError("invalid dispatch fields")
    names = _names(request.get("candidates"), "candidates")
    inputs = _names(request.get("input_kinds", ["text"]), "input_kinds")
    if "auto" in (name.lower() for name in names):
        raise ValueError("dispatch requires concrete routes")
    billing = _names(request["billing"], "billing") if "billing" in request else None
    if billing and set(billing) - {"subscription","local","api","credits","relay","unknown"}:
        raise ValueError("invalid dispatch billing")
    for key in ("harness", "model"):
        if key in request and (not isinstance(request[key], str) or not request[key].strip()):
            raise ValueError(f"invalid dispatch {key}")
    profile = config.active_profile()
    cfg = profiles.read(profile)
    table, secrets = providers.load(), config.load_secrets()
    options = []
    for name in names:
        route = routes.resolve(name)
        if not route:
            options.append(dict(route=name, reasons=["unknown_route"]))
            continue
        spec = agents.get(route.agent)
        if not spec or routes.problems(route):
            options.append(dict(route=name, reasons=["invalid_route"]))
            continue
        for endpoint in route.providers:
            provider = table[endpoint]
            source = routes.billing_source(endpoint)
            reasons = []
            model = route.model or (cfg.model if not spec.native and spec.vendor != "dsh" else None)
            sent = agents.model_argument(spec, model or provider.model)
            effort = (route.effort or (cfg.effort if not spec.native else None)) if spec.supports_effort else None
            if not routes.permitted(endpoint):
                reasons.append("billing_policy")
            if billing and source not in billing:
                reasons.append("billing_mismatch")
            if request.get("harness") and spec.vendor != request["harness"]:
                reasons.append("harness_mismatch")
            if request.get("model") and sent != request["model"]:
                reasons.append("model_not_pinned")
            if not set(inputs).issubset(spec.input_kinds):
                reasons.append("unsupported_input")
            if spec.model_required and not sent:
                reasons.append("model_not_selected")
            elif agents.missing(spec, provider, secrets):
                reasons.append("not_configured")
            if not reasons:
                limit = budget.check(route=name, model=sent or "", agent=spec.name)
                if limit["over"] or limit["gated"]:
                    reasons.append("budget")
            row = dict(route=name, agent=spec.name, harness=spec.vendor, provider=endpoint,
                       billing=source, included=routes.included(endpoint), model=sent, effort=effort,
                       usage_scope=routes.usage_scope(endpoint), background_allowed=routes.background_allowed(endpoint),
                       profile=profile, home_id=capabilities.home_id(
                           capabilities.effective_home(spec, endpoint, profile)),
                       mode="native" if spec.native else "managed", reasons=reasons)
            row["route_id"] = route_id(name)
            row["fingerprint"] = _fingerprint(row, provider, spec)
            # Queue pressure is transient, never a reason to switch paid channels.
            row["capacity_blocker"] = scheduler.blocker(spec.vendor,endpoint)
            options.append(row)
    eligible = [o for o in options if not o["reasons"]]
    # Stable order breaks ties. A subscription without confirmed availability
    # remains a candidate only if explicitly named and permitted by policy.
    routing = config.load_config().get("routing") or {}
    preferences = routing.get("priority", {}) if isinstance(routing, dict) else {}
    if not isinstance(preferences, dict) or any(type(v) is not int for v in preferences.values()):
        raise ValueError("routing.priority requires integer values")
    selected = max(eligible, key=lambda o: (
        preferences.get(o["route"], 0), o["included"], o["billing"] != "unknown"
    ), default=None)
    return dict(dispatch_version=1, selected=selected, options=options)


def bind(body: dict) -> tuple[dict, dict]:
    if any(body.get(k) for k in ("route", "agent", "provider", "profile", "model", "effort",
                                 "session_id", "parent_run_id", "force_review", "clarify_first")):
        raise ValueError("dispatch conflicts with explicit route, session or model overrides")
    if not isinstance(body.get("dispatch"), dict):
        raise ValueError("dispatch must be an object")
    request = dict(body["dispatch"])
    expected = request.pop("expected", None)
    if body.get("session_mode") and not body.get("continue_run"):
        raise ValueError("dispatch session mode requires continue_run")
    if "continue_run" in body and not (expected and body.get("request_id") and body.get("cwd")):
        raise ValueError("dispatch continuation requires expected fingerprint, cwd and request_id")
    result = preview(request)
    choice = result["selected"]
    if expected is not None and (not choice or choice["fingerprint"] != expected):
        raise ValueError("dispatch_changed: refresh preview")
    if not choice:
        raise ValueError("dispatch: no eligible provider")
    return {**body, "route":choice["route"], "provider":choice["provider"], "profile":choice["profile"],
            "model":choice["model"] or "", "effort":choice["effort"] or ""}, result
