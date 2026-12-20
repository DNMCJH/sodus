"""Read host inventory and explicitly selected model-list endpoints off the dispatch path."""
from __future__ import annotations

import hashlib
import json
import math
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

import yaml

from . import config, handoff, providers, routes

DAY = 86400
LIMIT = 8 * 1024 * 1024
LOCAL = {"codex": "models_cache.json", "opencode": "opencode.json",
         "dsh": "cordis.patch.yml", "pi": "models.json"}
_LOCK = threading.Lock()


def _id(s):
    return (isinstance(s, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/+@-]{0,159}", s)
            and not s.lower().startswith(("sk-", "aiza", "ghp_", "http:", "https:")))


def _path():
    return config.state_dir() / "model-catalog.json"


def _object(path):
    if path.stat().st_size > LIMIT:
        raise ValueError("catalog size")
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("catalog shape")
    return data


def _sources():
    settings = config.load_config().get("model_discovery", {})
    if not isinstance(settings, dict):
        return {}
    hosts = settings.get("harnesses", config.native_vendors())
    # A query-only first connection has no execution profile. Check the live
    # MCP registration rather than treating an old setup receipt as consent.
    if "harnesses" not in settings and (config.HOME / "setup-history").is_dir():
        from . import onboarding
        hosts = [*hosts, *(h for h in LOCAL if h not in hosts and
                          onboarding.host_info(h)["connection"] == "configured")]
    remote = settings.get("providers", [])
    out = {}
    for name in hosts if isinstance(hosts, list) else []:
        if not isinstance(name, str) or name not in LOCAL:
            continue
        try:
            path = config.harness_home(name) / LOCAL[name]
        except ValueError:
            continue
        if path.is_file() or name in ("codex", "opencode", "dsh"):
            out[name] = path
    if isinstance(remote, list) and remote:
        table = providers.load()
        for name in remote:
            p = table.get(name) if _id(name) else None
            if p and not name.startswith("native-") and routes.permitted(name):
                out["provider:" + name] = p
    return out


def _identity(source, secrets=None):
    if isinstance(source, providers.Provider):
        key = (providers._probe_url(source), source.key_secret, source.protocol,
               providers.credential_stamp(source, secrets))
    else:
        key = str(source)
    return hashlib.sha256(json.dumps(key).encode()).hexdigest()[:24]


def _summary(item):
    out = {}
    limit = item.get("limit")
    context = item.get("context_window", item.get("contextWindow"))
    if not context and isinstance(limit, dict):
        context = limit.get("context")
    if type(context) is int and 0 < context <= 10**9:
        out["context"] = context
    levels = item.get("supported_reasoning_levels")
    if isinstance(levels, list):
        out["efforts"] = sorted({v["effort"] for v in levels
                                 if isinstance(v, dict) and _id(v.get("effort"))})
    inputs = item.get("input_modalities", item.get("inputModalities"))
    if isinstance(inputs, list):
        out["inputs"] = sorted({v for v in inputs if v in ("text", "image", "audio", "video")})
    # Advertised prices are change signals, never evidence of a charge.
    pricing = item.get("pricing")
    if isinstance(pricing, dict):
        rates = {}
        for key in ("prompt", "completion", "input", "output"):
            try:
                value = float(pricing[key])
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            if math.isfinite(value) and value >= 0:
                rates[key] = value
        if rates:
            out["advertised_rates"] = rates
    return out


def _models(rows):
    if not isinstance(rows, list):
        raise ValueError("missing model list")
    out = {}
    for item in rows:
        if not isinstance(item, dict):
            continue
        model = item.get("slug") or item.get("id")
        if _id(model) and item.get("visibility", "list") == "list":
            out[model] = _summary(item)
    if not out or len(out) > 4096:
        raise ValueError("invalid model count")
    return out


def _local(name, path):
    stamp = path.stat().st_mtime
    if name == "dsh":
        if path.stat().st_size > LIMIT:
            raise ValueError("configuration size")
        parts = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
        rows = []
        for part in parts if isinstance(parts, list) else []:
            cfg = part.get("config") if isinstance(part, dict) else None
            if isinstance(cfg, dict) and isinstance(cfg.get("models"), list):
                rows.extend(cfg["models"])
        return _models(rows), stamp
    data = _object(path)
    if name == "codex":
        if data.get("fetched_at"):
            stamp = datetime.fromisoformat(data["fetched_at"]).timestamp()
        return _models(data.get("models")), stamp
    groups = data.get("provider" if name == "opencode" else "providers")
    rows = []
    if isinstance(groups, dict):
        for alias, info in groups.items():
            if not _id(alias) or not isinstance(info, dict):
                continue
            entries = info.get("models")
            if isinstance(entries, dict):
                entries = [dict(v, id=k) for k, v in entries.items() if isinstance(v, dict)]
            for entry in entries if isinstance(entries, list) else []:
                if isinstance(entry, dict) and _id(entry.get("id")):
                    rows.append({**entry, "id": alias + "/" + entry["id"], "slug": None})
    return _models(rows), stamp


def fetch(provider, key):
    url = providers._probe_url(provider)
    target = urllib.parse.urlsplit(url)
    local = target.hostname in ("localhost", "127.0.0.1", "::1")
    if (not target.hostname or target.username is not None or target.query or target.fragment
            or not (target.scheme == "https" or local and target.scheme == "http")
            or routes.billing_source(provider.name) == "local" and not local):
        raise ValueError("invalid catalog endpoint")
    headers = {"Accept": "application/json", "User-Agent": "Sodus/" + config.VERSION}
    if key:
        headers["Authorization"] = "Bearer " + key
    req = urllib.request.Request(url, headers=headers)
    opener = providers.endpoint_opener(url)
    with opener.open(req, timeout=8) as reply:
        raw = reply.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError("catalog size")
    body = json.loads(raw)
    if not isinstance(body, dict) or body.get("has_more") or body.get("next_page_token"):
        raise ValueError("incomplete catalog")
    return body.get("data") or body.get("models")


def _cached(sources):
    try:
        data = _object(_path())
    except (OSError, ValueError, RecursionError):
        return {}
    rows = {}
    secrets = None
    for name, source in sources.items():
        row = data.get(name)
        if not isinstance(row, dict):
            continue
        try:
            if isinstance(source, providers.Provider) and source.key_secret and secrets is None:
                secrets = config.load_secrets()
            identity = _identity(source, secrets)
        except (OSError, TypeError, ValueError):
            continue
        if (row.get("identity") == identity
                and row.get("kind") in ("configuration", "host_cache", "endpoint", "catalog")
                and isinstance(row.get("models"), dict)
                and all(_id(k) for k in row["models"])
                and all(isinstance(row.get(k, []), list) and all(_id(i) for i in row.get(k, []))
                        for k in ("added", "missing", "changed"))
                and all(type(row.get(k)) in (int, float) and math.isfinite(row[k]) for k in ("updated", "checked"))):
            rows[name] = row
    return rows


def view(now=None):
    now = time.time() if now is None else now
    return {name: dict(r, stale=not 0 <= now-r["updated"] < 7*DAY)
            for name, r in _cached(_sources()).items()}


def refresh(*, force=False):
    """Retain the last good list on failure; revocation removes a source from view."""
    with _LOCK:
        now = time.time()
        sources = _sources()
        saved = _cached(sources)
        changed = False
        for name, source in sources.items():
            remote = isinstance(source, providers.Provider)
            kind = "endpoint" if remote else ("host_cache" if name == "codex" else "configuration")
            if remote and source.protocol == providers.CATALOG:
                kind = "catalog"
            old = saved.get(name, {})
            if (remote and old and not force
                    and 0 <= now-old["checked"] < (3600 if old.get("error") else DAY)):
                continue
            # Use the credential sent with this request even if the operator
            # changes accounts before the response arrives.
            try:
                secrets = config.load_secrets() if remote and source.key_secret else {}
                if remote and providers.secret_value(source, secrets):
                    config.token()  # Bootstrap only on an opted-in refresh, never on view.
                identity = _identity(source, secrets)
            except (OSError, TypeError, ValueError):
                continue
            if old.get("identity") != identity:
                old = {}
            previous = old.get("models", {})
            try:
                if remote:
                    if providers.missing(source, secrets):
                        raise PermissionError("missing credential")
                    key = providers.secret_value(source, secrets)
                    items = _models(fetch(source, key))
                    if key and key in json.dumps(items):
                        raise ValueError("unsafe model-list response")
                    updated = now
                else:
                    items, updated = _local(name, source)
                row = dict(old, updated=updated, models=items, error=None)
                if items != previous:
                    row.update(added=sorted(items.keys()-previous.keys()) if previous else [],
                               missing=sorted(previous.keys()-items.keys()),
                               changed=sorted(k for k in items.keys() & previous.keys() if items[k] != previous[k]))
                elif not old.get("error") and updated == old.get("updated"):
                    continue
            except (OSError, ValueError, TypeError, RecursionError, yaml.YAMLError, OverflowError) as exc:
                error = f"HTTP {exc.code}" if isinstance(exc, urllib.error.HTTPError) else type(exc).__name__
                row = dict(old, updated=old.get("updated", 0), models=previous, error=error)
            saved[name] = dict(row, checked=now, identity=identity, kind=kind)
            changed = True
        if changed:
            raw = json.dumps(saved, ensure_ascii=False, sort_keys=True)
            if len(raw.encode()) > LIMIT:
                raise ValueError("combined catalog too large")
            handoff.atomic_write(_path(), raw)
    return view()


def summary():
    return {name: dict(kind=row["kind"], count=len(row["models"]), updated=row["updated"],
                       error=row.get("error"), stale=row["stale"],
                       **{key: row.get(key, [])[:10] for key in ("added","missing","changed")})
            for name, row in view().items()}


def start(log, stop):
    def worker():
        while not stop.is_set():
            try:
                refresh()
            except Exception as exc:
                log("model discovery: " + type(exc).__name__)
            stop.wait(300)
    threading.Thread(target=worker, name="model-discovery", daemon=True).start()
