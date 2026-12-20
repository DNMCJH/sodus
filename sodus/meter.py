"""Billing meters.

A vendor's own meter is the only cost number that is not somebody's estimate.
Two shapes exist:

    usage    cumulative amount charged so far    (relay: /v1/dashboard/billing/usage)
    balance  prepaid balance remaining           (DeepSeek: /user/balance)

We read the meter immediately before and after a run and record the delta.
A CLI's local price book is a guess about somebody else's bill: Claude Code
prices whatever backend it reaches with Anthropic's rates, and a relay adds its
own multiplier on top. Reading the meter skips both problems.

A meter belongs to an endpoint, so this module takes a `Provider` and reads the
URL and key from it. It used to reverse-engineer them out of a Claude settings
file, which meant the same fact had two homes and could disagree with itself.

Meters fail open: a run must never be lost because billing was unreachable.
"""

from __future__ import annotations

import http.client
import json
import urllib.parse
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

from . import config, providers, routes

DEEPSEEK_BALANCE = "https://api.deepseek.com/user/balance"
GATEWAY_DEFAULT = "http://127.0.0.1:3425"


@dataclass(frozen=True)
class Reading:
    value: float
    unit: str  # "relay_unit" | "cny"
    kind: str  # "usage" | "balance"


def _get_json(url: str, token: str | None = None, timeout: float = 15.0):
    headers = {"User-Agent": "sodus/0.4"}
    target = urllib.parse.urlsplit(url)
    if (not token and target.scheme == "http" and target.hostname in ("127.0.0.1", "::1")
            and target.path == "/v1/magpie/usage/requests"):
        # Windows may take seconds to refuse a closed loopback port. Bound only
        # the connect phase; a working gateway still gets its normal read timeout.
        conn = http.client.HTTPConnection(target.hostname, target.port, timeout=min(.25, timeout))
        try:
            conn.connect()
            conn.sock.settimeout(timeout)
            conn.request("GET", target.path + "?" + target.query, headers=headers)
            with conn.getresponse() as response:
                if response.status != 200:
                    raise OSError("gateway unavailable")
                return json.loads(response.read().decode("utf-8"))
        finally:
            conn.close()
    req = urllib.request.Request(url, headers=headers)
    if token:
        req.add_unredirected_header("Authorization", f"Bearer {token}")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _relay(provider: providers.Provider, secrets: dict[str, str]) -> Reading | None:
    # The billing endpoint hangs off the account root, not the protocol root:
    # the OpenAI face of the same relay has base_url ".../v1" and would
    # otherwise be asked for ".../v1/v1/dashboard/billing/usage".
    base = (provider.base_url or "").rstrip("/")
    if base.endswith("/v1"):
        base = base[:-3]
    token = providers.secret_value(provider, secrets)
    if not base.startswith("http") or not token:
        return None
    try:
        body = _get_json(f"{base}/v1/dashboard/billing/usage", token)
        # OpenAI-compatible: total_usage is in cents of the site's own unit.
        return Reading(value=float(body["total_usage"]) / 100.0, unit="relay_unit", kind="usage")
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError, KeyError):
        return None


def _deepseek(provider: providers.Provider, secrets: dict[str, str]) -> Reading | None:
    # The DeepSeek protocol alone does not identify the account's billing origin.
    if provider.base_url:
        try:
            endpoint = urllib.parse.urlsplit(provider.base_url)
        except ValueError:
            return None
        if endpoint.scheme != "https" or endpoint.netloc.lower() not in ("api.deepseek.com", "api.deepseek.com:443"):
            return None
    elif (provider.name, provider.protocol, provider.key_secret) != ("deepseek", providers.DEEPSEEK, "DEEPSEEK_API_KEY"):
        return None
    token = providers.secret_value(provider, secrets)
    if not token:
        return None
    try:
        body = _get_json(DEEPSEEK_BALANCE, token)
        info = next((item for item in body.get("balance_infos", []) if item.get("currency") == "CNY"), None)
        return Reading(value=float(info["total_balance"]), unit="cny", kind="balance") if info else None
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError, KeyError):
        return None


READERS = {"relay": _relay, "deepseek": _deepseek}


def read(
    provider: providers.Provider,
    secrets: dict[str, str],
    settle_from: Reading | None = None,
    settle: float = 4.0,
) -> Reading | None:
    """Read this endpoint's meter. With `settle_from`, wait for billing to land."""
    reader = READERS.get(provider.meter or "")
    if reader is None or not routes.permitted(provider.name):
        return None
    if routes.billing_source(provider.name) == "local":
        try:
            host = urllib.parse.urlsplit(provider.base_url or "").hostname
        except ValueError:
            return None
        if host not in ("localhost", "127.0.0.1", "::1"):
            return None
    deadline = time.time() + (settle if settle_from is not None else 0)
    first = reader(provider, secrets)
    if first is None:
        return None
    if settle_from is None:
        return first
    while time.time() < deadline and delta(settle_from, first) == 0:
        time.sleep(0.8)
        again = reader(provider, secrets)
        if again is None:
            return first
        first = again
    return first


def delta(before: Reading | None, after: Reading | None) -> float | None:
    """What this run cost, in the meter's own unit. None when unmeasurable."""
    if before is None or after is None or before.kind != after.kind:
        return None
    raw = after.value - before.value if before.kind == "usage" else before.value - after.value
    if raw < 0:  # balance topped up mid-run, or a meter glitch
        return None
    return raw


def _gateway_base() -> str:
    raw = os.environ.get("SODUS_MAGPIE_URL") or config.load_config().get("magpie_url")
    return str(raw or GATEWAY_DEFAULT).rstrip("/")


def request_cost(
    session_id: str, base: str | None = None, settle: float = 0.0
) -> tuple[float, int] | None:
    """Exact cost of one agent session, read from a gateway's request log.

    A gateway that parses each agent's local session log knows the cost of
    every single call, keyed by the session it belongs to. That is strictly
    better than a balance delta: exact, and immune to whatever else was
    spending on the same key at the same time.

    `settle` retries while the gateway has not caught up yet — it tails session
    files, so the row can land seconds after the run exits.

    Returns (cost, requests) or None. Never raises — this is enrichment.
    """
    if not session_id:
        return None
    deadline = time.monotonic() + max(0.0, settle)
    while True:
        try:
            result = _request_cost_once(session_id, base)
        except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError, TypeError, AttributeError):
            # Only an available gateway can settle a pending receipt. Keep the
            # account meter / native receipt fallback when the gateway is down.
            return None
        remaining = deadline - time.monotonic()
        if result is not None or remaining <= 0:
            return result
        time.sleep(min(1.5, remaining))


def _request_cost_once(session_id: str, base: str | None = None) -> tuple[float, int] | None:
    url = f"{base or _gateway_base()}/v1/magpie/usage/requests?period=7d&limit=5000"
    body = _get_json(url, timeout=8.0)
    rows = [
        row
        for row in body.get("rows") or []
        if row.get("session") == session_id and row.get("priced")
    ]
    if not rows:
        return None
    total = sum(float(row.get("cost") or 0) for row in rows)
    return round(total, 6), len(rows)
