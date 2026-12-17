"""Settings: where state lives, who we are, what secrets we have.

Agent definitions and argv live in `agents.py`; this module must not import it
(agents is the higher layer).
"""

from __future__ import annotations

import json
import os
import secrets
from pathlib import Path

from . import __version__ as VERSION

#: The one state directory. ~/.nodus (old implementation name) and
#: ~/.workbench (pre-rename) are migration sources only -- never read
#: implicitly. sodus migrate-home --apply copies ~/.nodus over;
#: _absorb_legacy_home handles the pre-0.4 rename.
HOME_DEFAULT = Path.home() / '.sodus'
LEGACY_IMPL_HOME = Path.home() / '.nodus'
LEGACY_HOME = Path.home() / '.workbench'


def _resolve_home() -> Path:
    """SODUS_HOME wins; otherwise ~/.sodus. Nothing else is read."""
    override = os.environ.get('SODUS_HOME')
    if override:
        return Path(override).expanduser()
    return HOME_DEFAULT


HOME = _resolve_home()
#: Pre-0.4 per-agent config dirs. Read once by the provider/profile migration.
LEGACY_AGENTS_DIR = HOME / "agents"


#: Pass to every subprocess so a console-less daemon does not flash a black
#: window on the desktop each time it shells out. `netstat` runs on every pet
#: lookup, so without this the desktop blinks every couple of minutes.
NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def home_id() -> str:
    """A short, stable fingerprint of this state directory.

    Two `sodus` processes can listen on the same loopback port while reading
    different databases — a verification run with its own SODUS_HOME is enough.
    The board then shows somebody else's work and every decision made from it is
    wrong. `sodus up` compares this fingerprint before claiming "already up".
    """
    import hashlib

    return hashlib.sha256(str(HOME.resolve()).encode("utf-8")).hexdigest()[:12]


def _absorb_legacy_home() -> None:
    """Move a pre-rename state directory instead of silently starting empty.

    Only when the caller did not pick a home explicitly: an operator who sets
    SODUS_HOME is pointing at a specific place on purpose.
    """
    if (
        os.environ.get('SODUS_HOME')
        or HOME.exists()
        or not LEGACY_HOME.exists()
    ):
        return
    try:
        LEGACY_HOME.rename(HOME)
    except OSError:
        return
    legacy_db = HOME / "wb.sqlite3"
    if legacy_db.exists() and not (HOME / "sodus.sqlite3").exists():
        legacy_db.rename(HOME / "sodus.sqlite3")
    for suffix in ("-wal", "-shm"):
        old = HOME / f"wb.sqlite3{suffix}"
        if old.exists():
            old.rename(HOME / f"sodus.sqlite3{suffix}")


_absorb_legacy_home()


def workspace_id() -> str:
    return os.environ.get("SODUS_WORKSPACE", "ws-default")


def state_dir(ws: str | None = None) -> Path:
    return HOME / "workspaces" / (ws or workspace_id())


def token() -> str:
    """Local API token. Generated once, readable only by the user."""
    path = HOME / "token"
    try:
        return path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        ensure_dirs()
    value = secrets.token_hex(24)
    path.write_text(value, encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return value


def active_profile() -> str:
    """Which profile new runs use. Stored here because it is a setting, not a
    capability: `profiles` owns the contents, `config` owns the pointer."""
    return str(load_config().get("profile") or "default")


def ensure_dirs() -> None:
    for d in (HOME, HOME / "profiles", HOME / "tasks", HOME / "runs", HOME / "briefs", state_dir()):
        d.mkdir(parents=True, exist_ok=True)


def config_path() -> Path:
    return HOME / "config.json"


def load_config() -> dict:
    """User settings. Unknown keys are ignored so old files keep working."""
    path = config_path()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def session_roots() -> list[Path]:
    """Optional read whitelist for DSH sessions. Empty means "no restriction"."""
    raw = load_config().get("session_roots") or []
    if isinstance(raw, str):
        raw = [raw]
    roots = []
    for item in raw:
        try:
            roots.append(Path(item).expanduser().resolve())
        except (OSError, ValueError):
            continue
    return roots


def gateway_currency() -> str:
    """Currency the local gateway's `cost` column is denominated in.

    Verified by reading the gateway's own report (`magpie usage` prints `≈$`),
    not assumed: a wrong unit here is a silent 7x error. Configurable because
    the gateway can be pointed at any provider set.
    """
    raw = os.environ.get("SODUS_MAGPIE_CURRENCY") or load_config().get("magpie_currency")
    return str(raw or "USD").upper()


def cost_rate(unit: str) -> float:
    """CNY per meter unit.

    A relay bills in its own balance unit, which its docs say is not USD: the
    displayed price is "site balance" = official price x group multiplier, and
    on this account one balance unit is bought with one yuan. That exchange
    rate is an account fact the API never states, so it is configuration, not
    a constant.
    """
    defaults = {"cny": 1.0, "relay_unit": 1.0}
    raw = (load_config().get("cost_rates") or {}).get(unit)
    try:
        return float(raw) if raw is not None else defaults.get(unit, 1.0)
    except (TypeError, ValueError):
        return defaults.get(unit, 1.0)


def auto_verify() -> bool:
    """Whether a run that changed files should run the project's tests.

    On by default: an acceptance layer that reports "completed" without ever
    executing anything is the thing this project exists to fix. Off is one
    config key away, and `sodus run --no-verify` covers the single case.
    """
    raw = load_config().get("auto_verify")
    return True if raw is None else bool(raw)


def load_secrets(ws: str | None = None) -> dict[str, str]:
    """Secrets are per-workspace, falling back to the shared file."""
    secrets_map: dict[str, str] = {}
    candidates = [HOME / "secrets.json"]
    per_ws = state_dir(ws) / "secrets.json"
    if per_ws not in candidates:
        candidates.append(per_ws)  # per-workspace wins
    for path in candidates:
        if not path.exists():
            continue
        try:
            secrets_map.update(json.loads(path.read_text(encoding="utf-8")))
        except json.JSONDecodeError:
            continue
    for key in ("DEEPSEEK_API_KEY", "TYPESAFE_API_KEY"):
        if os.environ.get(key):
            secrets_map[key] = os.environ[key]
    return secrets_map


def _route_setting(routing: dict, key: str) -> tuple[str | None, str]:
    if key not in routing:
        return None, "unset"
    value = routing[key]
    if isinstance(value, str) and value.strip() and (key == "default" or value.strip().lower() != "auto"):
        return value.strip(), f"routing.{key}"
    return None, "invalid"


def _review_setting(routing: dict) -> tuple[str | None, str]:
    # An invalid explicit choice must not silently select a different reviewer.
    for key in ("plan_review", "planner", "default"):
        if key in routing:
            value = routing[key]
            if isinstance(value, str) and value.strip() and value.strip().lower() != "auto":
                return value.strip(), f"routing.{key}"
            return None, "invalid"
    return None, "unset"


def role_defaults() -> dict[str, tuple[str | None, str]]:
    """Report the actual selection and its source from a single settings read."""
    raw = load_config().get("routing") or {}
    routing = raw if isinstance(raw, dict) else {}
    executor = _route_setting(routing, "default")
    planner = _route_setting(routing, "planner")
    if planner[1] == "unset" and executor[0] and executor[0].lower() != "auto":
        planner = executor
    return {"executor": executor, "planner": planner, "plan_review": _review_setting(raw)}


def _required_route(role: str) -> str:
    name, source = role_defaults()[role]
    if not name:
        raise ValueError(f"{role} route {source}; run sodus setup or choose an explicit route")
    return name


def default_route() -> str:
    return _required_route("executor")


def planner_route() -> str:
    return _required_route("planner")


def plan_review_route(override: str | None = None) -> str:
    """Never introduce an unconfigured review endpoint on behalf of a caller."""
    routing = load_config().get("routing") or {}
    if not isinstance(routing, dict):
        raise ValueError("invalid routing settings")
    choice, _ = _review_setting(routing if override is None else {"plan_review": override})
    if choice is None:
        raise ValueError("set routing.plan_review or choose a concrete review route")
    return choice


def dream_route() -> str:
    value = (load_config().get("routing") or {}).get("dream")
    return value.strip() if isinstance(value, str) and value.strip() else default_route()


def dream_daily_tokens() -> int:
    return max(0, int((load_config().get("memory") or {}).get("dream_daily_tokens", 100000)))


def plan_timeout() -> float:
    """Total planning wait budget; environment overrides config, default 1800s."""
    import math
    raw = os.environ.get('SODUS_PLAN_TIMEOUT', load_config().get('plan_timeout', 1800))
    try:
        value = float(raw)
        return value if math.isfinite(value) and value > 0 else 1800.0
    except (TypeError, ValueError):
        return 1800.0


def review_timeout() -> float:
    """Total plan review wait budget; environment overrides config, default 900s."""
    import math
    raw = os.environ.get('SODUS_REVIEW_TIMEOUT', load_config().get('review_timeout', 900))
    try:
        value = float(raw)
        return value if math.isfinite(value) and value > 0 else 900.0
    except (TypeError, ValueError):
        return 900.0


HARNESS_VENDORS = ("codex", "claude", "dsh", "opencode", "pi", "agy")
EXPLICIT_MODEL_VENDORS = ("pi", "agy")


def harness_options(vendor: str) -> dict:
    entries = load_config().get("harnesses", {})
    opts = entries.get(vendor) if isinstance(entries, dict) else None
    return opts if isinstance(opts, dict) else {}


def harness_model(vendor: str) -> str | None:
    """New adapters remain in standby until an operator selects an exact model."""
    if vendor not in EXPLICIT_MODEL_VENDORS:
        return None
    value = harness_options(vendor).get("model")
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip()


def native_vendors() -> list[str]:
    options = load_config().get("harnesses", {})
    if not isinstance(options, dict):
        return []
    return [name for name in HARNESS_VENDORS
            if isinstance(options.get(name), dict) and options[name].get("native") is True]


def harness_home(vendor: str, *, user_home: Path | None = None) -> Path:
    user = user_home or Path.home()
    if vendor == "agy":
        # The CLI uses both .gemini/config and .gemini/antigravity-cli.
        # It does not expose a verified config-root override.
        return user / ".gemini"
    default = {
        "pi": ("PI_CODING_AGENT_DIR", user / ".pi" / "agent"),
        "codex": ("CODEX_HOME", user / ".codex"),
        "claude": ("CLAUDE_CONFIG_DIR", user / ".claude"),
        "dsh": ("DSH_HOME", user / ".dsh"),
        "opencode": ("OPENCODE_CONFIG_DIR", Path(os.environ.get("XDG_CONFIG_HOME") or user / ".config") / "opencode"),
    }
    key, fallback = default[vendor]
    raw = harness_options(vendor).get("home") or os.environ.get(key) or fallback
    if not isinstance(raw, (str, Path)):
        raise ValueError(f"harnesses.{vendor}.home must be a path")
    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise ValueError(f"harnesses.{vendor}.home must be absolute")
    return path


def claude_mcp_path() -> Path:
    if harness_options("claude").get("home") or os.environ.get("CLAUDE_CONFIG_DIR"):
        return harness_home("claude") / ".claude.json"
    return Path.home() / ".claude.json"


def json_mcp_path(vendor: str) -> Path:
    if vendor == "pi":
        return harness_home("pi") / "mcp.json"
    if vendor == "agy":
        return harness_home("agy") / "config" / "mcp_config.json"
    if vendor == "claude":
        return claude_mcp_path()
    raise ValueError(f"unknown MCP host: {vendor}")
