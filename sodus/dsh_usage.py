"""DSH v4 receipts, scoped to one attempt. Never persist prompts or tool arguments."""
from __future__ import annotations

import io
import json
from pathlib import Path
import re

import zstandard

from . import pricing

_TOKEN_KEYS = dict(input_tokens="inputTokens", output_tokens="outputTokens",
                   cache_read="cacheReadTokens", cache_write="cacheWriteTokens")


def _rows(path: Path):
    with path.open("rb") as f, zstandard.ZstdDecompressor().stream_reader(f, read_across_frames=True) as reader:
        for line in io.TextIOWrapper(reader, encoding="utf-8"):
            if line.strip():
                yield json.loads(line)


def receipt(home: Path, session: str, cwd: Path, start: float, end: float) -> dict | None:
    if not isinstance(session, str) or not re.fullmatch(r"session-[A-Za-z0-9-]+", session):
        return None
    try:
        root = (home / "sessions").resolve()
        paths = list(root.glob(f"*/{session}/session.v4.jsonl.zstd"))
        if len(paths) != 1 or not paths[0].resolve().is_relative_to(root):
            return None
        return _read(paths[0], session, Path(cwd), start, end)
    except (OSError, ValueError, TypeError, AttributeError, RuntimeError, OverflowError, zstandard.ZstdError):
        # An optional receipt must not break an otherwise successful worker.
        return None


def _read(path: Path, session: str, cwd: Path, start: float, end: float) -> dict | None:
    stream = _rows(path)
    header = next(stream, {})
    if (header.get("type") != "session" or header.get("id") != session or not header.get("cwd")
            or Path(header["cwd"]).resolve() != cwd.resolve()):
        return None
    total = dict.fromkeys(_TOKEN_KEYS, 0)
    amounts, models, sources, tiers = [], set(), set(), set()
    tools = skills = window = effort = None
    extras = 0
    selected = 0
    requested = provider = None
    for row in stream:
        # DSH records epoch milliseconds. Scope both configuration and usage
        # to this invocation, even when the file also contains older turns.
        if not int(start * 1000) <= row.get("time", -1) <= int(end * 1000):
            continue
        data = row.get("data") or {}
        typ = row.get("type")
        if typ == "request/header":
            head = data.get("header") or {}
            cfg = head.get("config") or {}
            requested, provider = cfg.get("model"), cfg.get("provider")
            effort = cfg.get("reasoningEffort") if isinstance(cfg.get("reasoningEffort"), str) else None
            tools = len(head["tools"]) if isinstance(head.get("tools"), list) else None
        elif typ == "request/context":
            window = data.get("contextWindow") if type(data.get("contextWindow")) is int else None
            requested, provider = data.get("model") or requested, data.get("provider") or provider
        elif typ == "user/message":
            source = data.get("source") or {}
            if source.get("kind") == "skill-catalog" and isinstance(source.get("entries"), list):
                skills = len(source["entries"])
        elif typ == "session/title-llm-request":
            extras += 1
        elif typ == "assistant/message":
            selected += 1
            usage = data.get("usage") or {}
            source = (data.get("message") or {}).get("source") or {}
            model = source.get("model")
            vendor = source.get("provider") or provider
            models.add(model if isinstance(model, str) and model else None)
            sources.add(vendor if isinstance(vendor, str) else None)
            tokens = {k: int(usage.get(field) or 0) for k, field in _TOKEN_KEYS.items()}
            if any(v < 0 for v in tokens.values()) or not sum(tokens.values()):
                return None
            for key, value in tokens.items():
                total[key] += value
            if vendor == "deepseek-official" and model == "deepseek-flash":
                price, _, _, detail = pricing.price(model, None, tokens, row["time"]/1000)
                amounts.append(price)
                tiers.add(detail["tier"])
    if not selected:
        return None
    return dict(source="dsh_session_v4", requests=selected, auxiliary_requests=extras,
                reported_model=next(iter(models)) if len(models) == 1 else None,
                provider=next(iter(sources)) if len(sources) == 1 else None,
                selected_model=requested if isinstance(requested, str) else None,
                effort=effort, context_window=window,
                tools=tools, skills=skills, tokens=total, tiers=sorted(tiers),
                estimate_cny=round(sum(amounts), 8) if len(amounts) == selected else None)


def for_attempt(home: Path, attempt: dict) -> dict | None:
    ref = attempt.get("session_ref") or {}
    if not ref.get("cwd") or not ref.get("session_id"):
        return None
    evidence = receipt(home, ref["session_id"], Path(ref["cwd"]),
                       attempt["started_at"], attempt["ended_at"])
    if evidence and any(attempt["usage"].get(k, 0) != v for k, v in evidence["tokens"].items()):
        # Never silently re-price a full session or an ambiguous partial turn.
        return None
    return evidence
