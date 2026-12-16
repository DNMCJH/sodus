"""Read only Codex turn metadata. This is context identity, not an API invoice."""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import re


def _tag(value):
    return value if isinstance(value, str) and re.fullmatch(r"[\w./:+-]{1,128}", value) else None


def _tokens(raw):
    if not isinstance(raw, dict):
        return None
    values = (raw.get("input_tokens"), raw.get("cached_input_tokens", 0),
              raw.get("cache_write_input_tokens", 0), raw.get("output_tokens"))
    if any(type(n) is not int or n < 0 for n in values):
        return None
    total, hit, write, output = values
    if hit + write > total:
        return None
    return dict(input_tokens=total-hit-write, cache_read=hit, cache_write=write, output_tokens=output)


def _turn_usage(baseline, steps, observed):
    """Accept a delta only if every change matches its independent last-call counters."""
    if not baseline or not steps:
        return {}
    current = baseline
    for total, last in steps:
        if total == current:
            continue  # quota refresh without a new model call
        if not total or not last or any(total[k] - current[k] != last[k] for k in baseline):
            return {}
        current = total
    delta = {k: current[k] - baseline[k] for k in current}
    cli = {k: observed.get(k, 0) for k in current}
    if not any(delta.values()) or (cli != current and cli != delta):
        return {}
    return dict(turn_tokens=delta, session_tokens=current,
                usage_scope="session_delta" if cli == current else "turn")


def for_attempt(home: Path, attempt: dict) -> dict | None:
    ref = attempt.get("session_ref") or {}
    sid = ref.get("session_id")
    if (not ref.get("cwd") or not isinstance(sid, str)
            or not re.fullmatch(r"[0-9a-fA-F-]{32,36}", sid) or ref.get("continuation") == "unconfirmed"):
        return None
    try:
        cwd = Path(ref["cwd"]).resolve()
        root = (home/"sessions").resolve()
        paths = list(root.glob(f"*/*/*/rollout-*-{sid}.jsonl"))
        if len(paths) != 1 or not paths[0].resolve().is_relative_to(root):
            return None
        start, end = attempt["started_at"], attempt["ended_at"]
        with paths[0].open(encoding="utf-8") as stream:
            header = json.loads(next(stream, "{}"))
            info = header.get("payload", {})
            if (header.get("type") != "session_meta" or (info.get("session_id") or info.get("id")) != sid
                    or not info.get("cwd") or Path(info["cwd"]).resolve() != cwd):
                return None
            current = complete = context = plan_type = None
            baseline, steps = None, []
            for line in stream:
                if not line.strip():
                    continue
                item = json.loads(line)
                if item.get("type") not in ("event_msg", "turn_context"):
                    continue
                at = datetime.fromisoformat(item["timestamp"])
                if not at.tzinfo:
                    continue
                stamp = int(at.timestamp()*1000)
                payload = item.get("payload", {})
                kind = payload.get("type")
                if stamp < int(start*1000):
                    if kind == "token_count" and payload.get("info"):
                        baseline = _tokens(payload["info"].get("total_token_usage"))
                    continue
                if stamp > int(end*1000):
                    continue
                if item["type"] == "turn_context":
                    if (not current or payload.get("turn_id") != current or not payload.get("cwd")
                            or Path(payload["cwd"]).resolve() != cwd):
                        return None
                    selection = (_tag(payload.get("model")), _tag(payload.get("effort")))
                    if context and context != selection:
                        return None
                    context = selection
                elif kind == "task_started":
                    if current or not payload.get("turn_id"):
                        return None
                    current = payload["turn_id"]
                elif kind == "task_complete":
                    if complete or not current or payload.get("turn_id") != current:
                        return None
                    complete = True
                elif kind == "token_count" and current and not complete:
                    plan_type = _tag((payload.get("rate_limits") or {}).get("plan_type")) or plan_type
                    counters = payload.get("info") or {}
                    if counters:
                        steps.append((_tokens(counters.get("total_token_usage")),
                                      _tokens(counters.get("last_token_usage"))))
        if not complete or not context or not context[0]:
            return None
        accounting = {}
        if ref.get("continuation") in ("resumed", "forked"):
            accounting = _turn_usage(baseline, steps, attempt.get("usage") or {})
            if not accounting:
                accounting["usage_scope"] = "unconfirmed"
        return dict(source="codex_turn_context", context_model=context[0], effort=context[1],
                    provider=_tag(info.get("model_provider")), cli_version=_tag(info.get("cli_version")),
                    plan_type=plan_type, **accounting)
    except (ValueError, OSError, KeyError, TypeError, OverflowError, AttributeError, RuntimeError):
        return None
