"""Providers: the endpoint a request is actually sent to.

Three things used to live in one object: which CLI runs, which API it talks to,
and what that API charges. They change for different reasons — a CLI upgrade, a
provider outage, a price change — so they are three objects now:

    providers.py   the endpoint: URL, credential, protocol, price
    agents.py      the CLI: executable, argument dialect, stream format
    routes.py      the pairing: one agent, an ordered list of providers

A provider is data. The defaults below are just defaults: `providers.json` in
the Sodus home overrides a built-in by name, or adds a new one, without a code
change. Anything a user can only express by editing Python is a bug here.

The `protocol` field is not decoration: it decides which environment variables
materialise the endpoint, and a route is only valid if every provider in it
speaks the same protocol as the agent it drives.
"""

from __future__ import annotations

import hmac
import json
import os
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import config

#: Protocols an agent can speak. A provider declares one; an agent accepts some.
ANTHROPIC = "anthropic"
OPENAI = "openai"
GEMINI = "gemini"
CATALOG = "catalog"  # Model discovery only. No worker accepts this protocol.
DEEPSEEK = "deepseek"
NATIVE = "native"  # The CLI owns authentication and the model API.


@dataclass(frozen=True)
class Pricing:
    """List price per million tokens, in `currency`.

    A vendor that resells another vendor's CLI reports the *host* vendor's
    price. When we know the real list price, we compute instead of believe.
    """

    input: float
    output: float
    cache_read: float = 0.0
    currency: str = "USD"

    def cost(self, usage: dict) -> float:
        return round(
            (
                int(usage.get("input_tokens") or 0) * self.input
                + int(usage.get("output_tokens") or 0) * self.output
                + int(usage.get("cache_read") or 0) * self.cache_read
            )
            / 1_000_000,
            6,
        )


@dataclass(frozen=True)
class Calibration:
    """What one token costs on a specific relay, measured rather than published.

    The relay's own price table (`/api/pricing`) turned out to be shaped
    differently from the classic ratio formula: fitting a linear model to six
    controlled runs with that table produced a negative cache coefficient. So
    these coefficients come from an experiment — vary output, cache read and
    cache write separately, read the account meter around each run, solve.
    Residual on the fit was 0.1%, and a held-out run landed within 0.3%.

    Values are in the relay's balance unit; `config.cost_rate("relay_unit")`
    converts to CNY. A model without a calibration falls back to the meter
    delta, which is account-wide and therefore an upper bound under concurrency.
    """

    model: str
    per_output: float
    per_cache_read: float
    per_cache_write: float
    per_call: float
    measured: str  # date the experiment ran

    def cost(self, usage: dict) -> float:
        return round(
            self.per_call
            + int(usage.get("output_tokens") or 0) * self.per_output
            + int(usage.get("cache_read") or 0) * self.per_cache_read
            + int(usage.get("cache_write") or 0) * self.per_cache_write,
            6,
        )

    def as_json(self) -> dict:
        return {
            "per_output": self.per_output,
            "per_cache_read": self.per_cache_read,
            "per_cache_write": self.per_cache_write,
            "per_call": self.per_call,
            "measured": self.measured,
        }


#: Measured 2026-10-21 on the 9527 relay, claude-opus-5-5[1M].
#: `sodus cost` prints these; `scripts/calibrate_relay.py` re-measures them.
DEFAULT_CALIBRATIONS = {
    "claude-opus-5-5[1M]": Calibration(
        model="claude-opus-5-5[1M]",
        per_output=3.6728e-05,
        per_cache_read=9.6206e-08,
        per_cache_write=2.9769e-06,
        per_call=1.0350e-03,
        measured="2026-10-21",
    ),
}


def calibration_for(model: str) -> Calibration | None:
    """A measured cost model for this endpoint's model, if there is one.

    `config.json` wins: the relay can reprice at any time, and the answer to
    that is a fresh measurement, not a code change.
    """
    raw = (config.load_config().get("cost_models") or {}).get(model)
    if isinstance(raw, dict):
        try:
            return Calibration(
                model=model,
                per_output=float(raw["per_output"]),
                per_cache_read=float(raw.get("per_cache_read") or 0.0),
                per_cache_write=float(raw.get("per_cache_write") or 0.0),
                per_call=float(raw.get("per_call") or 0.0),
                measured=str(raw.get("measured") or "config"),
            )
        except (KeyError, TypeError, ValueError):
            pass
    return DEFAULT_CALIBRATIONS.get(model)


def all_calibrations() -> dict[str, Calibration]:
    out = dict(DEFAULT_CALIBRATIONS)
    for model in (config.load_config().get("cost_models") or {}):
        found = calibration_for(model)
        if found:
            out[model] = found
    return out


@dataclass(frozen=True)
class Provider:
    name: str
    protocol: str
    base_url: str | None = None
    #: name of the secret in secrets.json (never the value)
    key_secret: str | None = None
    #: model used when neither the run nor the route pins one
    model: str | None = None
    #: tier alias -> concrete model, materialised as ANTHROPIC_DEFAULT_*_MODEL
    tiers: dict[str, str] = field(default_factory=dict)
    pricing: Pricing | None = None
    #: which billing meter this endpoint exposes: "relay" / "deepseek" / None
    meter: str | None = None
    #: codex dialects: "responses" or "chat"
    wire_api: str = "responses"
    #: free-form note shown by `sodus provider list`
    note: str = ""
    #: Optional host metadata for the provider's pinned model.
    limits: dict[str, int] | None = None

    # ---- serialisation -------------------------------------------------

    def to_json(self) -> dict:
        data = asdict(self)
        if self.pricing is not None:
            data["pricing"] = asdict(self.pricing)
        return {k: v for k, v in data.items() if v not in (None, "", {}, {})}

    @staticmethod
    def from_json(name: str, data: dict) -> "Provider":
        pricing = data.get("pricing")
        return Provider(
            name=name,
            protocol=str(data.get("protocol") or ANTHROPIC),
            base_url=(data.get("base_url") or None),
            key_secret=(data.get("key_secret") or None),
            model=(data.get("model") or None),
            tiers=dict(data.get("tiers") or {}),
            pricing=Pricing(**pricing) if isinstance(pricing, dict) else None,
            meter=(data.get("meter") or None),
            wire_api=str(data.get("wire_api") or "responses"),
            note=str(data.get("note") or ""),
            limits=data.get("limits"),
        )


#: The relay this account uses. Kept as a default, not a hard-coded truth:
#: a different account overrides it in providers.json.
RELAY_BASE = os.environ.get("SODUS_RELAY_BASE", "https://9527.codes")
MINIMAX_BASE = os.environ.get("SODUS_MINIMAX_BASE", "https://api.minimax.cn/anthropic")
MINIMAX_MODEL = os.environ.get("SODUS_MINIMAX_MODEL", "MiniMax-M3.1-Flash")


def _builtin() -> dict[str, Provider]:
    protocols = {"codex": OPENAI, "opencode": OPENAI, "claude": ANTHROPIC, "dsh": DEEPSEEK,
                 "pi": NATIVE, "agy": NATIVE}
    native = {f"native-{v}": Provider(name=f"native-{v}", protocol=protocols[v],
                                      key_secret="DEEPSEEK_API_KEY" if v == "dsh" else None,
                                      note="Explicit user harness profile")
              for v in config.native_vendors()}
    return {
        **native,
        # The relay speaks two protocols because it fronts several vendors.
        # Two names, one key: sharing a credential is the interesting fact and
        # it should be visible, not implied by a shared config file.
        "relay": Provider(
            name="relay",
            protocol=ANTHROPIC,
            base_url=RELAY_BASE,
            key_secret="RELAY_API_KEY",
            model="claude-opus-5-5[1M]",
            tiers={
                "opus": "claude-opus-5-5[1M]",
                "sonnet": "claude-sonnet-5-5[1M]",
                "haiku": "claude-haiku-5-5",
                "fable": "claude-fable-5-2",
            },
            meter="relay",
            note="9527 中转，站内余额计价",
        ),
        "relay-openai": Provider(
            name="relay-openai",
            protocol=OPENAI,
            base_url=f"{RELAY_BASE}/v1",
            key_secret="RELAY_API_KEY",
            model="gpt-6.1-sol",
            meter="relay",
            note="同一个中转的 OpenAI 协议入口",
        ),
        "minimax": Provider(
            name="minimax",
            protocol=ANTHROPIC,
            base_url=MINIMAX_BASE,
            key_secret="MINIMAX_API_KEY",
            model=MINIMAX_MODEL,
            tiers={
                "opus": MINIMAX_MODEL,
                "sonnet": MINIMAX_MODEL,
                "haiku": MINIMAX_MODEL,
            },
            pricing=Pricing(input=1.0, output=4.0, cache_read=0.1, currency="CNY"),
            note="官方 Anthropic 兼容端点，按价目表计费",
        ),
        "deepseek": Provider(
            name="deepseek",
            protocol=DEEPSEEK,
            base_url=None,  # the DSH CLI has its own default endpoint
            key_secret="DEEPSEEK_API_KEY",
            meter="deepseek",
            note="DSH 的官方端点",
        ),
    }


def is_native(provider: Provider, vendor: str) -> bool:
    return provider == _builtin().get(f"native-{vendor}")


def path() -> Path:
    return config.HOME / "providers.json"


def load() -> dict[str, Provider]:
    """Built-ins merged with the user's file. Pure: never writes."""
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
        try:
            out[name] = Provider.from_json(name, data)
        except TypeError:
            continue
    for name in removed:
        out.pop(name, None)
    return out


def save(providers: dict[str, Provider]) -> None:
    """Persist only what differs from the built-ins.

    A full dump would freeze today's defaults into the user's file, and the
    next version could never improve them.
    """
    base = _builtin()
    data: dict = {}
    removed: list[str] = []
    for name, provider in providers.items():
        if name in base:
            if provider != base[name]:
                data[name] = provider.to_json()
        else:
            data[name] = provider.to_json()
    for name in base:
        if name not in providers:
            removed.append(name)
    if removed:
        data["_removed"] = removed
    config.ensure_dirs()
    path().write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def get(name: str) -> Provider | None:
    return load().get(name)


def upsert(provider: Provider) -> None:
    table = load()
    table[provider.name] = provider
    save(table)


def remove(name: str) -> bool:
    table = load()
    if name not in table:
        return False
    table.pop(name)
    save(table)
    return True


# ---- requirements ------------------------------------------------------


def missing(provider: Provider, secrets: dict[str, str]) -> list[str]:
    out: list[str] = []
    if provider.key_secret and not secrets.get(provider.key_secret):
        out.append(provider.key_secret)
    return out


def secret_value(provider: Provider, secrets: dict[str, str]) -> str:
    if not provider.key_secret:
        return ""
    return secrets.get(provider.key_secret) or ""


def credential_stamp(provider, secrets=None):
    """Bind to one managed credential, not to the whole secrets file.

    Do not create a daemon token during an offline preview. Once a service
    is available, offline approvals must be refreshed before use.
    """
    if not provider.key_secret:
        return None
    value = secret_value(provider, config.load_secrets() if secrets is None else secrets)
    if not value:
        return None
    if not isinstance(value, str):
        raise ValueError("invalid provider credential")
    try:
        local = (config.HOME / "token").read_bytes().strip()
    except FileNotFoundError:
        return "offline"
    return hmac.digest(local, b"sodus:account:v1\0" + value.encode(), "sha256").hex()


# ---- materialisation ---------------------------------------------------
#
# One place turns a provider into environment variables. Every CLI-specific
# quirk lives here or in agents.py, never in the runner.


def env(provider: Provider, secrets: dict[str, str]) -> dict[str, str]:
    value = secret_value(provider, secrets)
    out: dict[str, str] = {}
    if provider.protocol == ANTHROPIC:
        if provider.base_url:
            out["ANTHROPIC_BASE_URL"] = provider.base_url
        if value:
            out["ANTHROPIC_AUTH_TOKEN"] = value
        if provider.model:
            out["ANTHROPIC_MODEL"] = provider.model
        for tier, model in provider.tiers.items():
            out[f"ANTHROPIC_DEFAULT_{tier.upper()}_MODEL"] = model
    elif provider.protocol == OPENAI:
        if provider.base_url:
            out["OPENAI_BASE_URL"] = provider.base_url
        if value:
            out["OPENAI_API_KEY"] = value
    elif provider.protocol == DEEPSEEK:
        if provider.base_url:
            out["DEEPSEEK_BASE_URL"] = provider.base_url
        if value:
            out["DEEPSEEK_API_KEY"] = value
    return out


def cli_settings(provider: Provider) -> dict:
    """The non-env part of a Claude Code settings.json for this endpoint.

    `env` is deliberately absent. Claude Code's settings.json `env` block
    outranks the process environment, so a stale copy there would silently
    outvote whatever provider the run chose — the bug that cost 190s of retries
    the first time this was wired up.
    """
    settings: dict = {}
    if provider.model:
        settings["model"] = provider.model
    return settings


# ---- liveness ----------------------------------------------------------


#: An endpoint that keeps its URL in the CLI's own config still needs a probe.
DEFAULT_PROBE = {"deepseek": "https://api.deepseek.com/models"}


def proxy_for(url: str) -> dict:
    """Use the worker's HTTPS proxy only for hosts selected by the operator."""
    target = urllib.parse.urlsplit(url)
    policy = config.load_config().get("routing", {})
    hosts = policy.get("system_proxy_hosts", []) if isinstance(policy, dict) else []
    if (target.scheme != "https" or not target.hostname or target.hostname in ("localhost", "127.0.0.1", "::1")
            or not isinstance(hosts, list) or target.hostname not in hosts):
        return {}
    proxy = urllib.request.getproxies_environment().get("https")
    return {"https": proxy} if proxy else {}


class _DirectOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def endpoint_opener(url, override=None):
    proxies = {"http": override, "https": override} if override else proxy_for(url)
    return urllib.request.build_opener(_DirectOnly(), urllib.request.ProxyHandler(proxies))


def _probe_url(provider: Provider) -> str:
    """Where the model list lives, for the three shapes this account has.

    All of them are OpenAI-compatible model listings; only the prefix differs.
    A base that already ends in /v1 must not get a second one.
    """
    base = (provider.base_url or "").rstrip("/")
    if not base:
        return DEFAULT_PROBE.get(provider.protocol, "")
    return f"{base}/models" if base.endswith("/v1") else f"{base}/v1/models"


def probe(provider: Provider, secrets: dict[str, str], proxy: str | None = None) -> dict:
    """Ask the endpoint for its model list. Free: no generation tokens."""
    import time
    from . import routes

    result = {"provider": provider.name, "protocol": provider.protocol, "url": ""}
    if not routes.permitted(provider.name):
        return dict(result, ok=False, status=0, error="blocked by routing policy")
    url = _probe_url(provider)
    if missing(provider, secrets):
        return dict(result, ok=False, status=0, error="missing provider credential")
    if not url:
        result.update({"ok": False, "status": 0, "error": "no endpoint to probe"})
        return result
    result["url"] = url
    headers = {"User-Agent": "sodus/0.4"}
    value = secret_value(provider, secrets)
    req = urllib.request.Request(url, headers=headers)
    if value:
        req.add_unredirected_header("Authorization", f"Bearer {value}")
    opener = endpoint_opener(url, proxy)
    started = time.time()
    try:
        with opener.open(req, timeout=20) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        models = body.get("data") or body.get("models") or []
        result.update(
            {
                "ok": True,
                "status": resp.status,
                "models": len(models),
                "latency_ms": int((time.time() - started) * 1000),
            }
        )
    except urllib.error.HTTPError as exc:
        result.update({"ok": False, "status": exc.code, "error": str(exc.reason)})
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        result.update({"ok": False, "status": 0, "error": str(exc)})
    return result


# ---- one-time import of pre-provider config ----------------------------


def _read_json(path_: Path) -> dict:
    try:
        return json.loads(path_.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _read_toml(path_: Path) -> dict:
    try:
        return tomllib.loads(path_.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def _legacy_file(agent: str, name: str) -> Path:
    """Only the current Sodus installation's pre-0.4 files are migration sources."""
    source = config.HOME.resolve() / "agents" / agent / name
    if source.resolve() != source or (source.exists() and source.stat().st_nlink != 1):
        raise ValueError("linked legacy agent settings cannot be imported")
    return source


def bootstrap() -> None:
    """Seed providers.json from whatever config the old layout implied.

    Idempotent: once the file exists this does nothing, so a later hand edit is
    never overwritten. Without it, upgrading would leave every agent without an
    endpoint — the tokens only existed inside the per-agent config directories
    that this refactor removes.
    """
    if path().exists():
        return
    from . import setup_changes

    claude_env = _read_json(_legacy_file("claude", "settings.json")).get("env") or {}
    settings = _read_toml(_legacy_file("codex", "config.toml"))
    codex = (settings.get("model_providers") or {}).get(settings.get("model_provider")) or {}
    claude_url = (claude_env.get("ANTHROPIC_BASE_URL") or "").rstrip("/")
    codex_url = (codex.get("base_url") or "").rstrip("/")
    if not claude_url and not codex_url:
        from . import routes
        default = config.role_defaults()["executor"][0] or ""
        if (not routes.path().exists() and not (config.HOME / "agents").exists()
                and (not default or default.startswith("native-") or default == "auto")):
            # Old installations store only differences from six built-in
            # routes. For a new installation explicitly start with none.
            disabled = sorted(n for n in _builtin() if not n.startswith("native-"))
            changes = [
                (routes.path().absolute(), None, json.dumps({"_removed": sorted(routes._builtin())}) + "\n"),
                (path().absolute(), None, json.dumps({"_removed": disabled}) + "\n"),
            ]
            config.ensure_dirs()
            setup_changes._write(changes)
            return
        save(_builtin())
        return

    # Keep account-specific keys separate even on the same service. Only an
    # explicitly migrated URL pair may share a credential across protocols.
    claude_key = claude_env.get("ANTHROPIC_AUTH_TOKEN") or ""
    codex_key = codex.get("experimental_bearer_token") or codex.get("api_key") or ""
    shared = (claude_url and codex_url in (claude_url, claude_url + "/v1")
              and not (claude_key and codex_key and claude_key != codex_key))
    secret_path = config.HOME.resolve() / "secrets.json"
    before = setup_changes.read(secret_path)
    original = json.loads(before) if before is not None else {}
    secrets = original.copy()
    effective = config.load_secrets()

    def bind(slot: str, token: str) -> str:
        # Do not repurpose an existing key or let a missing token inherit it.
        while any(slot in data and data[slot] != token for data in (secrets, effective)):
            slot += "_MIGRATED"
        if token:
            secrets[slot] = token
        return slot

    imported = {}
    if claude_url:
        tiers = {}
        for tier in ("opus", "sonnet", "haiku", "fable"):
            value = claude_env.get(f"ANTHROPIC_DEFAULT_{tier.upper()}_MODEL")
            if value:
                tiers[tier] = value
        imported["relay"] = Provider(
            name="relay",
            protocol=ANTHROPIC,
            base_url=claude_url,
            key_secret=bind("RELAY_API_KEY", (claude_key or codex_key) if shared else claude_key),
            model=claude_env.get("ANTHROPIC_MODEL") or None,
            tiers=tiers,
            meter="relay",
        ).to_json()
    if codex_url:
        imported["relay-openai"] = Provider(
            name="relay-openai",
            protocol=OPENAI,
            base_url=codex_url,
            key_secret=imported["relay"]["key_secret"] if shared else bind("RELAY_OPENAI_API_KEY", codex_key),
            model=settings.get("model") or None,
            wire_api=str(codex.get("wire_api") or "responses"),
            meter="relay",
        ).to_json()
    else:
        # A built-in OpenAI relay would otherwise use the Claude key.
        imported["_removed"] = ["relay-openai"]

    config.ensure_dirs()
    changes = [(path().absolute(), None, json.dumps(imported, indent=2, ensure_ascii=False) + "\n")]
    if secrets != original:
        changes.append((secret_path, before, json.dumps(secrets, indent=2) + "\n"))
    setup_changes._write(changes)


def _add_secret(name: str, value: str) -> None:
    path_ = config.HOME / "secrets.json"
    data = _read_json(path_)
    data[name] = value
    config.ensure_dirs()
    path_.write_text(json.dumps(data, indent=2), encoding="utf-8")
    try:
        path_.chmod(0o600)
    except OSError:
        pass
