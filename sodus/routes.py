"""Routes: one agent, an ordered list of providers.

A route is the unit a caller names. It exists because "claude" was doing three
jobs: the CLI, the endpoint behind it, and the name a task asked for. Splitting
them leaves a gap — something has to say *this CLI, through these endpoints, in
this order* — and that is a route.

The order is a fallback chain, not a preference list. A failed attempt falls
through only when it provably did nothing (see runner.py); a route is not a way
to race two providers and keep the cheaper answer.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from . import agents, config, providers


@dataclass(frozen=True)
class Route:
    name: str
    agent: str
    #: ordered; the first is the primary and the rest are fallbacks
    providers: tuple[str, ...]
    model: str | None = None
    effort: str | None = None

    @property
    def primary(self) -> str:
        return self.providers[0] if self.providers else ""

    def to_json(self) -> dict:
        return {
            "agent": self.agent,
            "providers": list(self.providers),
            **({"model": self.model} if self.model else {}),
            **({"effort": self.effort} if self.effort else {}),
        }


def _builtin() -> dict[str, Route]:
    return {
        # Relay is the account's normal path; MiniMax is the same protocol and
        # a different vendor, so it can absorb a relay outage. It is a strictly
        # weaker model, which is why a fallback is announced and recorded
        # rather than quietly succeeding.
        "claude": Route("claude", "claude", ("relay", "minimax")),
        "minimax": Route("minimax", "claude", ("minimax",)),
        "codex": Route("codex", "codex", ("relay-openai",)),
        "dsh": Route("dsh", "dsh", ("deepseek",)),
        # opencode is the one agent whose endpoint Sodus does not choose: it
        # reads `~/.config/opencode/opencode.json` itself, and *that* file is
        # what dials https://9527.codes/v1. The `relay-openai` provider below
        # is the same relay and the same key, so it is still the right pairing
        # — but for metering and readiness, not for injection. Setting
        # OPENAI_BASE_URL/OPENAI_API_KEY on this process changes nothing about
        # where the CLI goes; edit opencode's own config to move it.
        #
        # `model` is `provider/model` in opencode's namespace, so it names both
        # the CLI's provider block and the model, and it is what the run record
        # stores as the model that actually ran.
        "opencode-glm": Route(
            "opencode-glm",
            "opencode-glm",
            ("relay-openai",),
            model="codes9527/glm-5.3-flash",
        ),
        "opencode-gemini": Route(
            "opencode-gemini",
            "opencode-gemini",
            ("relay-openai",),
            model="codes9527/gemini-3.8-flash",
        ),
    }


def path():
    return config.HOME / "routes.json"


def load() -> dict[str, Route]:
    """Built-ins merged with `routes.json`. Pure: never writes."""
    out = _builtin()
    try:
        raw = json.loads(path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return out
    if not isinstance(raw, dict):
        return out
    removed = set(raw.pop("_removed", []) or [])
    for name, data in raw.items():
        if not isinstance(data, dict):
            continue
        chain = tuple(data.get("providers") or ())
        if not chain or not data.get("agent"):
            continue
        out[name] = Route(
            name=name,
            agent=str(data["agent"]),
            providers=chain,
            model=data.get("model") or None,
            effort=data.get("effort") or None,
        )
    for name in removed:
        out.pop(name, None)
    return out


def save(routes: dict[str, Route]) -> None:
    base = _builtin()
    data: dict = {}
    removed: list[str] = []
    for name, route in routes.items():
        if name in base:
            if route != base[name]:
                data[name] = route.to_json()
        else:
            data[name] = route.to_json()
    for name in base:
        if name not in routes:
            removed.append(name)
    if removed:
        data["_removed"] = removed
    config.ensure_dirs()
    path().write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def upsert(route: Route) -> None:
    table = load()
    table[route.name] = route
    save(table)


def remove(name: str) -> bool:
    table = load()
    if name not in table:
        return False
    table.pop(name)
    save(table)
    return True


def resolve(name: str) -> Route | None:
    """A route by name, falling back to a bare agent name.

    `--agent claude` predates routes and must keep working; every agent has a
    same-named built-in route, so the fallback only matters for a new agent
    whose route has not been written yet.
    """
    if name.startswith("native-") and name[7:] in config.native_vendors():
        return Route(name, name, (name,), model=config.harness_model(name[7:]))
    table = load()
    if name in table:
        return table[name]
    spec = agents.get(name)
    if spec is None:
        return None
    return Route(name=name, agent=name, providers=("",))


def problems(route: Route) -> list[str]:
    """Why this route cannot run, in the caller's language."""
    out: list[str] = []
    spec = agents.get(route.agent)
    table = providers.load()
    if spec is None:
        out.append(f"unknown agent: {route.agent}")
    if not route.providers or not route.primary:
        out.append("no providers")
        return out
    primary = table.get(route.primary)
    for name in route.providers:
        if spec and spec.native and (name != spec.name or route.name != spec.name):
            out.append("native profiles require their own explicit route")
        if name.startswith("native-") and (not spec or not spec.native):
            out.append("native provider requires an enabled native profile")
        provider = table.get(name)
        if provider is None:
            out.append(f"unknown provider: {name}")
            continue
        if spec and spec.native and not providers.is_native(provider, spec.vendor):
            out.append("native profile cannot use a custom provider")
        if spec is not None and not spec.accepts_protocol(provider.protocol):
            out.append(f"{spec.name} cannot speak {provider.protocol} ({name})")
        if primary is not None and provider.protocol != primary.protocol:
            out.append(
                f"{name} speaks {provider.protocol}, but the chain starts with"
                f" {primary.protocol}"
            )
    return out


def resolve_for_run(name: str) -> Route:
    route = resolve(name)
    if route is None:
        known = ", ".join(sorted(load()))
        raise ValueError(f"unknown route: {name} (known: {known})")
    return route


def billing_source(provider: str) -> str:
    """Operator declaration, never inferred from the CLI name or token cost."""
    policy = config.load_config().get("routing") or {}
    mapping = policy.get("billing", {}) if isinstance(policy, dict) else {}
    source = mapping.get(provider) if isinstance(mapping, dict) else None
    return source if source in ("subscription", "api", "relay", "credits", "local") else "unknown"


def included(provider: str) -> bool:
    policy = config.load_config().get("routing") or {}
    confirmed = policy.get("included_available", []) if isinstance(policy, dict) else []
    source = billing_source(provider)
    return source == "local" or (source == "subscription" and isinstance(confirmed, list)
                                 and provider in confirmed)


def usage_scope(provider: str) -> str:
    """How the operator allows this account to be used, independent of its balance."""
    policy = config.load_config().get("routing") or {}
    usage = policy.get("usage", {}) if isinstance(policy, dict) else None
    if not isinstance(usage, dict):
        return "invalid"
    value = usage.get(provider, "unconfirmed")
    return value if value in ("interactive", "manual", "on_request", "background", "unconfirmed") else "invalid"


def background_allowed(provider: str) -> bool:
    if not permitted(provider):
        return False
    scope = usage_scope(provider)
    if billing_source(provider) == "subscription":
        return scope == "background" and included(provider)
    return scope in ("background", "unconfirmed")


def native_auto(name: str) -> bool:
    """Only the selected host may opt into automatic work. Never infer remaining quota."""
    if not name.startswith("native-") or config.role_defaults()["executor"][0] != name:
        return False
    if name[7:] not in config.native_vendors() or not permitted(name):
        return False
    if usage_scope(name) == "on_request":
        return name == "native-codex" and billing_source(name) == "subscription"
    policy = config.load_config().get("routing") or {}
    return (name in (policy.get("allowed_providers") or []) and usage_scope(name) == "background"
            and background_allowed(name))


def automatic_candidates() -> dict[str, Route]:
    """Apply the runner's background rule before scoring, including fallbacks."""
    table = load()
    endpoints = {p for r in table.values() for p in r.providers}
    allowed = {p for p in endpoints if background_allowed(p)}
    default = config.role_defaults()["executor"][0] or ""
    if default.startswith("native-"):
        options = config.load_config().get("routing") or {}
        approved = options.get("allowed_providers") or []
        allowed = {p for p in allowed if p in approved or included(p)}
    result = {name: r for name, r in table.items()
              if not name.startswith("native-") and allowed.issuperset(r.providers)}
    if native_auto(default):
        result[default] = resolve(default)
    return result


def permitted(provider: str) -> bool:
    if provider == "native-dsh" and billing_source(provider) in ("subscription", "local"):
        return False
    policy = config.load_config().get("routing") or {}
    if not isinstance(policy, dict):
        return False
    if usage_scope(provider) in ("interactive", "invalid"):
        return False
    if "allowed_providers" in policy:
        allowed = policy["allowed_providers"]
        if not isinstance(allowed, list) or provider not in allowed:
            return False
    if policy.get("included_only"):
        # A subscription label alone does not confirm remaining included usage.
        return included(provider)
    return True


def restricted() -> bool:
    policy = config.load_config().get("routing") or {}
    return not isinstance(policy, dict) or bool(policy.get("included_only") or "allowed_providers" in policy)


def model_family(model: str) -> str:
    name = (model or "").lower().rsplit("/", 1)[-1]
    for prefix, family in (("gemini", "gemini"), ("claude", "anthropic"), ("gpt", "openai"),
                           ("minimax", "minimax"), ("deepseek", "deepseek"), ("glm", "glm"),
                           ("qwen", "qwen"), ("kimi", "kimi"), ("step-", "stepfun")):
        if name.startswith(prefix):
            return family
    return "unknown"


def ready(name: str, secrets: dict[str, str] | None = None) -> bool:
    """Can this route run right now, with the secrets on this machine?

    The one question the pipeline code asks ("is there another agent I can hand
    this to"). It used to be `agents.ready`, which stopped meaning anything once
    an agent could be reached through more than one endpoint.
    """
    route = resolve(name)
    if route is None:
        return False
    if problems(route):
        return False
    spec = agents.get(route.agent)
    if spec is None:
        return False
    table = providers.load()
    secrets = secrets if secrets is not None else config.load_secrets()
    return any(
        not agents.missing(spec, table[provider], secrets)
        for provider in route.providers
        if provider in table and permitted(provider)
    )
