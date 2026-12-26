"""Agents: the CLI that runs, not the API it reaches.

An `AgentSpec` answers three questions and nothing else:

    which executable do I start   command
    how do I speak to it          dialect (argument flags) + parser (adapters.py)
    what can it do                resume a session, be priced by the gateway

It does **not** know URLs, tokens or prices. Those belong to a provider
(providers.py), and the pairing of one agent with an ordered list of providers
is a route (routes.py). Adding a vendor touches this file and `adapters.py`;
adding a backend touches neither.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tomllib
import urllib.parse
from dataclasses import dataclass, replace
from pathlib import Path

from . import config, providers

#: Claude Code's headless contract. MiniMax serves the same stream format, and
#: so does anything else that implements the Anthropic protocol.
CLAUDE_ARGS = [
    "claude",
    "-p",
    "--output-format",
    "stream-json",
    "--verbose",
    "--permission-mode",
    "dontAsk",
]

# Keep host approval policies intact, including in non-interactive runs.
OPENCODE_ARGS = ("opencode", "run", "--format", "json")


@dataclass(frozen=True)
class AgentSpec:
    name: str
    #: stream parser + argument dialect, i.e. "which CLI contract is this"
    vendor: str
    command: tuple[str, ...]
    #: protocols this CLI can be pointed at
    accepts: tuple[str, ...]
    #: extra secrets beyond the provider's own key, by name in secrets.json
    secrets: tuple[str, ...] = ()
    #: how this CLI continues an existing conversation: "" | "flag" | "subcommand"
    resume_mode: str = ""
    #: how it branches one; empty means the vendor has no native fork
    fork_mode: str = ""
    #: a local gateway tails this CLI's session files and can price each call
    gateway_sessions: bool = False
    #: does this CLI read the project's instruction files itself?
    #: Claude Code reads CLAUDE.md, Codex/DSH/opencode read AGENTS.md, so the
    #: brief does not need to repeat the project's confirmed facts — that is
    #: paid prompt on every attempt. A harness that ignores those files sets
    #: this to False and the runner injects `## 已验证事实` instead.
    reads_memory_files: bool = True
    native: bool = False
    input_kinds: tuple[str, ...] = ("text",)

    @property
    def model_required(self) -> bool:
        return self.vendor in config.EXPLICIT_MODEL_VENDORS

    @property
    def supports_effort(self) -> bool:
        return self.vendor in ("codex", "claude", "pi", "agy")

    def accepts_protocol(self, protocol: str) -> bool:
        return protocol in self.accepts


def _dsh_command() -> tuple[str, ...]:
    entry = os.environ.get("SODUS_DSH_BIN") or "dsh"
    if Path(entry).suffix.lower() in (".js", ".mjs", ".cjs"):
        return (os.environ.get("SODUS_NODE") or "node", entry, "headless", "--json", "-")
    return (entry, "headless", "--json", "-")


def _specs() -> dict[str, AgentSpec]:
    return {
        "claude": AgentSpec(
            name="claude",
            vendor="claude",
            command=tuple(CLAUDE_ARGS),
            accepts=(providers.ANTHROPIC,),
            resume_mode="flag",
            fork_mode="flag",
        ),
        "codex": AgentSpec(
            name="codex",
            vendor="codex",
            command=(
                "codex",
                "exec",
                "--json",
                "--skip-git-repo-check",
                "--sandbox", "workspace-write",
            ),
            accepts=(providers.OPENAI,),
            resume_mode="subcommand",
            fork_mode="subcommand",
        ),
        "dsh": AgentSpec(
            name="dsh",
            vendor="dsh",
            command=_dsh_command(),
            accepts=(providers.DEEPSEEK,),
            resume_mode="flag",
            fork_mode="",  # no native fork; `branch` seeds a new session instead
            # DSH keeps its sessions in a location the gateway already tails.
            # Claude Code runs from an isolated config dir it does not scan.
            gateway_sessions=True,
        ),
        # One spec per model rather than one per CLI: opencode has no per-run
        # default worth trusting, and the spec name is what a task asks for.
        **{
            name: AgentSpec(
                name=name,
                vendor="opencode",
                command=OPENCODE_ARGS,
                # Managed launches bind the account in a standalone process.
                accepts=((providers.OPENAI, providers.GEMINI) if name == "opencode-gemini"
                         else (providers.OPENAI,)),
                resume_mode="flag",
                fork_mode="flag",
            )
            for name in ("opencode-glm", "opencode-gemini")
        },
    }


SPECS = _specs()


def registry() -> dict[str, AgentSpec]:
    """Pure lookup. Bootstrapping belongs to `profiles.materialize`."""
    return SPECS


def _native_command(vendor: str) -> tuple[str, ...]:
    if vendor == "pi":
        return ("pi", "--print", "--mode", "json", "--offline")
    exe = shutil.which("agy")
    if not exe and os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        # An already-running terminal may predate the installer's PATH update.
        candidate = Path(os.environ["LOCALAPPDATA"]) / "agy" / "bin" / "agy.exe"
        if candidate.is_file():
            exe = str(candidate)
    return (exe or "agy",)


def get(name: str) -> AgentSpec | None:
    if name in SPECS:
        return SPECS[name]
    vendor = name.removeprefix("native-") if name.startswith("native-") else None
    if not vendor or vendor not in config.native_vendors():
        return None
    if vendor in config.EXPLICIT_MODEL_VENDORS:
        return AgentSpec(name=name, vendor=vendor, command=_native_command(vendor),
                         accepts=(providers.NATIVE,), resume_mode="flag", native=True)
    base = SPECS["opencode-glm" if vendor == "opencode" else vendor]
    command = {
        "codex": ("codex", "exec", "--json", "--skip-git-repo-check"),
        "claude": ("claude", "-p", "--output-format", "stream-json", "--verbose"),
        "dsh": _dsh_command(),
        "opencode": ("opencode", "run", "--format", "json"),
    }[vendor]
    if vendor == "codex":
        excluded = config.harness_options(vendor).get("worker_disabled_mcp", [])
        if not isinstance(excluded, list) or any(
            not isinstance(k, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,96}", k) for k in excluded
        ):
            raise ValueError("worker_disabled_mcp requires a list of server names")
        # CLI overrides are local to this worker and part of the route fingerprint.
        for name_id in sorted(set(excluded)):
            command += ("-c", f"mcp_servers.{name_id}.enabled=false")
    return AgentSpec(name=name, vendor=vendor, command=command, accepts=base.accepts,
                     resume_mode=base.resume_mode, fork_mode=base.fork_mode, native=True)


def unavailable(spec: AgentSpec) -> list[str]:
    """Reasons this CLI cannot run at all, independent of any endpoint."""
    out: list[str] = []
    exe = spec.command[0]
    if spec.vendor == "agy" and config.harness_options("agy").get("home"):
        out.append("agy does not support a custom home")
    if spec.native and config.harness_options(spec.vendor).get("home"):
        if not config.harness_home(spec.vendor).is_dir():
            out.append(f"harnesses.{spec.vendor}.home is not an existing directory")
    if spec.vendor == "dsh" and spec.command[1] != "headless":
        if not shutil.which(exe):
            out.append(f"command not found: {exe}")
        elif not Path(spec.command[1]).is_file():
            out.append(f"dsh entrypoint not found: {spec.command[1]}")
        return out
    if not shutil.which(exe):
        out.append(f"command not found: {exe}")
    return out


def missing(spec: AgentSpec, provider: providers.Provider, secrets: dict[str, str]) -> list[str]:
    out = unavailable(spec)
    if spec.model_required and not model_argument(spec, config.harness_model(spec.vendor)):
        out.append(f"harnesses.{spec.vendor}.model not selected or invalid")
    out.extend(providers.missing(provider, secrets))
    out.extend(name for name in spec.secrets if not secrets.get(name))
    if not spec.accepts_protocol(provider.protocol):
        out.append(f"{spec.name} cannot speak {provider.protocol}")
    return out


def _managed_chat(spec: AgentSpec, provider: providers.Provider) -> bool:
    """Opt in only with a provider-level sodus-<name>/<model> chat binding."""
    return (spec.vendor == "opencode" and (provider.wire_api == "chat" or provider.protocol == providers.GEMINI)
            and (provider.model or "").startswith(f"sodus-{provider.name}/"))


def worker_endpoint(spec: AgentSpec, provider: providers.Provider, model: str) -> providers.Provider:
    """Resolve a legacy OpenCode namespace against Sodus's chosen endpoint."""
    if spec.native or spec.vendor != "opencode":
        return provider
    if _managed_chat(spec, provider):
        if model and model != provider.model:
            raise ValueError("model does not match the selected endpoint")
        return provider
    namespace, _, wire = (model or "").partition("/")
    if not model or (namespace.startswith("sodus-") and namespace != "sodus-" + provider.name):
        raise ValueError("missing or mismatched OpenCode model")
    return replace(provider, model=f"sodus-{provider.name}/{wire if '/' in model else model}",
                   wire_api="gemini" if provider.protocol == providers.GEMINI else "chat")


def build_env(
    spec: AgentSpec,
    provider: providers.Provider,
    secrets: dict[str, str],
    home: Path | None = None,
) -> dict[str, str]:
    """Process environment for one run.

    Least privilege: the provider's own credential plus whatever the agent
    declares it needs — not every secret on the machine. Before the split there
    was no way to answer "which keys does this agent need", so everything was
    injected and every worker could read every key.
    """
    base_keys = """PATH PATHEXT SystemRoot WINDIR COMSPEC TEMP TMP USERPROFILE HOMEDRIVE HOMEPATH HOME APPDATA LOCALAPPDATA ProgramData ProgramFiles ProgramFiles(x86) NUMBER_OF_PROCESSORS PROCESSOR_ARCHITECTURE OS LANG LC_ALL TZ HTTP_PROXY HTTPS_PROXY ALL_PROXY NO_PROXY http_proxy https_proxy all_proxy no_proxy SODUS_DSH_BIN SODUS_NODE""".split()
    env = {key: os.environ[key] for key in base_keys if key in os.environ}
    for name in spec.secrets:
        value = secrets.get(name)
        if value:
            env[name] = value
    if spec.native and not providers.is_native(provider, spec.vendor):
        raise ValueError("native profile cannot use a custom provider")
    env.update(providers.env(provider, secrets))
    if _managed_chat(spec, provider):
        alias, model = provider.model.split("/", 1)
        key = providers.secret_value(provider, secrets)
        url = (provider.base_url or "").rstrip("/")
        if provider.key_secret is None and not key and url:
            from . import routes
            target = urllib.parse.urlsplit(url)
            if (routes.billing_source(provider.name) == "local" and target.scheme in ("http","https")
                    and target.hostname in ("localhost", "127.0.0.1", "::1")):
                # Explicit placeholder keeps a keyless local endpoint from
                # inheriting credentials from another OpenCode profile.
                key = "sodus-local"
        env.pop("OPENAI_API_KEY", None)
        env.pop("OPENAI_BASE_URL", None)
        if not key or not url:
            raise ValueError("managed OpenCode requires an endpoint and credential")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", alias) or not re.fullmatch(r"[A-Za-z0-9_.:/+-]+", model):
            raise ValueError("invalid managed OpenCode provider or model")
        env["SODUS_OPENCODE_KEY"] = key
        google = provider.protocol == providers.GEMINI
        if google and not url.endswith("/v1beta"):
            url = url.removesuffix("/v1") + "/v1beta"
        entry = {
            "npm": "@ai-sdk/google" if google else "@ai-sdk/openai-compatible",
            "options": {"baseURL": url, "apiKey": "{env:SODUS_OPENCODE_KEY}"},
            "models": {model: {"name": model}},
        }
        limits = provider.limits
        if limits is not None:
            if (not isinstance(limits, dict) or set(limits) != {"context", "output"}
                    or any(type(v) is not int or v <= 0 for v in limits.values())
                    or limits["output"] >= limits["context"]):
                raise ValueError("invalid OpenCode model limits")
            entry["models"][model]["limit"] = limits
        env["OPENCODE_CONFIG_CONTENT"] = json.dumps({
            "provider": {alias: entry},
            # Skip the separate inference for a session title.
            "agent": {"title": {"disable": True}},
        })
    if "ANTHROPIC_AUTH_TOKEN" in env:
        # Claude Code prefers x-api-key when an Anthropic key is inherited;
        # that would quietly outrank the token the provider just supplied.
        env.pop("ANTHROPIC_API_KEY", None)
    if spec.native and spec.vendor != "agy":
        key = {"claude": "CLAUDE_CONFIG_DIR", "codex": "CODEX_HOME", "pi": "PI_CODING_AGENT_DIR",
               "dsh": "DSH_HOME", "opencode": "OPENCODE_CONFIG_DIR"}[spec.vendor]
        if spec.vendor != "claude" or config.harness_options("claude").get("home") or os.environ.get(key):
            env[key] = str(config.harness_home(spec.vendor))
    elif home is not None:
        if spec.vendor == "claude":
            env["CLAUDE_CONFIG_DIR"] = str(home)
        elif spec.vendor == "codex":
            env["CODEX_HOME"] = str(home)
    # A nested Sodus MCP must point to the same data directory and workspace.
    env["SODUS_HOME"] = str(config.HOME.resolve())
    env["SODUS_WORKSPACE"] = config.workspace_id()
    env["SODUS_RUN"] = "1"
    env["SODUS_ROLE"] = "worker"
    try:
        depth = max(0, int(os.environ.get("SODUS_DEPTH", "0")))
    except ValueError:
        depth = 0
    env["SODUS_DEPTH"] = str(depth + 1)
    return env


def uses_openai_endpoint(settings: dict) -> bool:
    profile = settings.get("profiles", {}).get(settings.get("profile"), {})
    return all(data.get("model_provider", "openai") == "openai"
               and not data.get("openai_base_url") and not data.get("chatgpt_base_url")
               and "openai" not in data.get("model_providers", {})
               for data in (settings, profile))


def check_chatgpt(env: dict[str, str]) -> None:
    """An on-request subscription must not quietly use a custom API profile."""
    home = Path(env["CODEX_HOME"])
    if (home / "config.toml").is_file():
        settings = tomllib.loads((home / "config.toml").read_text("utf-8-sig"))
        if not uses_openai_endpoint(settings):
            raise ValueError("custom Codex provider")
    status = subprocess.run([shutil.which("codex") or "codex", "login", "status"],
                            cwd=home, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, timeout=10, creationflags=config.NO_WINDOW)
    if status.returncode or b"logged in using chatgpt" not in status.stdout.lower():
        raise ValueError("no ChatGPT session")


def model_argument(spec: AgentSpec, requested: str | None) -> str | None:
    if spec.model_required:
        if not isinstance(requested, str) or not requested or requested.startswith("-"):
            return None
        if spec.vendor == "pi":
            # Pi accepts fuzzy names. Only send provider-qualified IDs.
            if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.:/+-]+", requested):
                return None
        elif any(not ch.isprintable() for ch in requested):
            return None
        return requested
    if requested and (spec.vendor in ("codex", "claude") or
                      (spec.vendor == "opencode" and "/" in requested)):
        return requested
    return None


def stdin_message(spec: AgentSpec, prompt: str) -> str:
    if spec.vendor == "agy":
        return json.dumps({"event":"user","message":{"content":prompt}}, ensure_ascii=False) + "\n"
    return prompt


def argv(
    spec: AgentSpec,
    provider: providers.Provider,
    effort: str | None = None,
    session_id: str = "",
    model: str | None = None,
    session_mode: str = "resume",
    prompt: str = "",
    readonly: bool = False,
) -> list[str]:
    """Build the command line for one attempt.

    The model is pinned on the command line rather than left to a config file,
    so the run record names what actually ran instead of what was configured.

    `prompt` is only used by a CLI that takes its message positionally; the
    others read it from stdin and would see a stray argument.
    """
    cmd = list(spec.command)
    if spec.name == "native-codex":
        from . import routes
        if routes.billing_source(provider.name) == "subscription":
            cmd += ["-c", "model_provider=openai", "-c", "forced_login_method=chatgpt"]
    if _managed_chat(spec, provider):
        if model and model != provider.model:
            raise ValueError("model must match the managed OpenCode provider")
        cmd.append("--standalone")
    if spec.model_required:
        configured = config.harness_model(spec.vendor)
        if not model_argument(spec, configured) or (model and configured != model):
            raise ValueError(f"{spec.vendor} model is unset or changed")
        model = configured
    if spec.vendor == "agy":
        cmd += ["--input-format","stream-json","--output-format","stream-json",
                "--sandbox","--disable-slash-commands"]
    if readonly:
        if spec.vendor == "pi":
            cmd += ["--no-extensions", "--no-mcp", "--tools", "read,grep,find,ls"]
        elif spec.vendor == "agy":
            cmd += ["--mode", "plan"]
        elif spec.vendor in ("codex", "claude"):
            flag, value = (("--sandbox", "read-only") if spec.vendor == "codex"
                           else ("--permission-mode", "plan"))
            if flag in cmd:
                cmd[cmd.index(flag) + 1] = value
            else:
                cmd += [flag, value]
        else:
            raise ValueError(f"{spec.vendor} cannot enforce read-only execution")
    chosen = model_argument(spec, model or provider.model)
    if chosen:
        if spec.vendor == "codex":
            cmd += ["-c", f'model="{chosen}"']
        elif spec.vendor in ("claude", "pi", "agy"):
            cmd += ["--model", chosen]
        elif spec.vendor == "opencode":
            cmd += ["-m", chosen]
    if effort:
        if spec.model_required and not re.fullmatch(r"[a-z]+",effort):
            raise ValueError("invalid effort")
        if spec.vendor == "pi":
            cmd += ["--thinking", effort]
        elif spec.vendor in ("claude", "agy"):
            cmd += ["--effort", effort]
        elif spec.vendor == "codex":
            cmd += ["-c", f'model_reasoning_effort="{effort}"']
        # dsh and opencode keep effort in their own config (`--variant` for
        # opencode is model-specific and would fail on a model that has none).
    if session_id:
        cmd = _with_session(cmd, spec, session_id, session_mode)
    if prompt and spec.vendor == "opencode":
        # `opencode run "<message>"`: positional and last, because the CLI
        # collects every trailing argument into `message` before parsing flags.
        cmd = [*cmd, prompt]
    exe = shutil.which(cmd[0])
    if not exe:
        return cmd
    if exe.lower().endswith((".cmd", ".bat")):
        # cmd.exe stops reading its command at the first newline. A positional
        # message therefore arrived truncated to line one: opencode answered
        # "no task given" and exited 0, so the run looked completed while doing
        # nothing. Cmd shims cannot receive a line break at all, so flatten the
        # prose rather than silently drop every section after the first.
        flat = [
            re.sub(r"\s*\n\s*", "  ", arg) if "\n" in arg or "\r" in arg else arg
            for arg in cmd[1:]
        ]
        return ["cmd.exe", "/c", exe, *flat]
    return [exe, *cmd[1:]]


def _with_session(cmd: list[str], spec: AgentSpec, session_id: str, mode: str) -> list[str]:
    """Splice the vendor's own continue/branch syntax into an argv.

    Four shapes, and they are not interchangeable: a flag, a subcommand, a flag
    that has to sit before the stdin marker, and a flag pair before a
    positional prompt.
    """
    if mode == "fork" and not spec.fork_mode:
        raise ValueError(f"{spec.vendor} has no native fork; seed a new session instead")
    if not spec.resume_mode:
        raise ValueError(f"{spec.vendor} cannot continue a session")
    if spec.vendor in ("pi","agy"):
        if mode != "resume" or not re.fullmatch(r"[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}", session_id):
            raise ValueError("full native session UUID required")
        return [*cmd, "--session" if spec.vendor == "pi" else "--conversation", session_id]
    if spec.vendor == "dsh":
        # dsh reads the prompt from "-", so the flag must come before it
        return cmd[:-1] + ["--session-id", session_id, cmd[-1]]
    if spec.vendor == "claude":
        out = [*cmd, "--resume", session_id]
        if mode == "fork":
            out.append("--fork-session")
        return out
    if spec.vendor == "codex":
        verb = "fork" if mode == "fork" else "resume"
        # Sandbox belongs to exec, not the resume/fork subcommand.
        if "--sandbox" in cmd:
            pos = cmd.index("--sandbox")
            return [*cmd[:2], *cmd[pos:pos+2], verb, session_id, *cmd[2:pos], *cmd[pos+2:]]
        return [*cmd[:2], verb, session_id, *cmd[2:]]
    if spec.vendor == "opencode":
        # `opencode run -s <id> [--fork] "<prompt>"`; the prompt is appended
        # after this, so the flags stay ahead of the positional message.
        out = [*cmd, "-s", session_id]
        if mode == "fork":
            out.append("--fork")
        return out
    raise ValueError(f"{spec.vendor} cannot continue a session")
