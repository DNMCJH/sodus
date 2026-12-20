"""Optional AA-Omniscience snapshots. No prompts, routes or user data leave the host."""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
import urllib.request

from . import config

DAY = 86400
URL = "https://artificialanalysis.ai/api/v2/language/models"
SOURCE = "AA-Omniscience"
LIMIT = 16 * 1024 * 1024
_EFFORT = re.compile(r"\((minimal|low|medium|high|xhigh|max|none)\)$", re.I)
_FACTS = re.compile(
    r"事实|核实|核查|查证|史实|考证|文献|论文|引用来源|出处|官方文档|最新版本|"
    r"\b(fact[- ]?check|citations?|references?|literature|papers?|official docs|verify claims)\b", re.I
)


def needs_sources(text):
    return bool(_FACTS.search(text))


def _fraction(value):
    return type(value) in (float, int) and 0 <= value <= 1


def _normalize(payload):
    scores = {}
    ambiguous = set()
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise ValueError("missing benchmark data")
    for item in payload["data"]:
        if not isinstance(item, dict) or item.get("trusted_access"):
            continue
        ev = item.get("evaluations")
        slug = item.get("slug")
        if not isinstance(ev, dict) or not isinstance(slug, str) or not slug:
            continue
        acc = ev.get("aa_omniscience_accuracy")
        abstain = ev.get("aa_omniscience_non_hallucination_rate")
        if not (_fraction(acc) and _fraction(abstain)):
            continue
        suffix = _EFFORT.search(str(item.get("name")))
        if not suffix and item.get("reasoning_model") is not False:
            continue
        effort = suffix[1].lower() if suffix else "default"
        key = (slug.lower(), effort)
        if key in scores:
            ambiguous.add(key)
        scores[key] = {"accuracy": acc, "hallucination": round(1 - abstain, 6)}
    return {k: v for k, v in scores.items() if k not in ambiguous}


def _path():
    return config.HOME / "omniscience.json"


def store(payload):
    if not _normalize(payload):
        raise ValueError("no comparable AA-Omniscience results")
    snapshot = {"fetched_at": time.time(), "data": []}
    for item in payload["data"]:
        if not isinstance(item, dict) or not isinstance(item.get("evaluations"), dict):
            continue
        fields = ("slug", "name", "reasoning_model", "trusted_access")
        row = {k: item.get(k) for k in fields}
        row["evaluations"] = {k: item["evaluations"].get(k) for k in (
            "aa_omniscience_accuracy", "aa_omniscience_non_hallucination_rate")}
        snapshot["data"].append(row)
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(snapshot, allow_nan=False).encode()
    if len(serialized) > LIMIT:
        raise ValueError("oversized benchmark snapshot")
    fd, temp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(serialized)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def read(now=None, ttl=14 * DAY):
    try:
        path = _path()
        if path.stat().st_size > LIMIT:
            return {}
        payload = json.loads(path.read_text("utf8"))
        stamp = payload["fetched_at"]
        if not 0 <= (time.time() if now is None else now) - stamp < ttl:
            return {}
        return {k: dict(v, fetched_at=stamp, source=SOURCE) for k, v in _normalize(payload).items()}
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return {}


def match(scores, model, effort):
    # No family, fuzzy alias or best-effort substitution.
    return scores.get(((model or "").lower(), (effort or "default").lower()))


def local_results():
    """One independently graded suite per file. Never pool different test sets."""
    path = config.HOME / "factual-checks.json"
    try:
        if path.stat().st_size > LIMIT:
            return {}
        batch = json.loads(path.read_text("utf8"))
        stamp = batch["tested_at"]
        if not 0 <= time.time() - stamp < 14 * DAY or not isinstance(batch["suite"], str) or not batch["suite"]:
            return {}
        scores = {}
        for row in batch["results"]:
            key = (row["model"].lower(), row["effort"].lower())
            correct, wrong, skipped = counts = [row[k] for k in ("correct", "wrong", "abstained")]
            if key in scores or any(type(n) is not int or n < 0 for n in counts):
                return {}
            if sum(counts) < 30 or wrong + skipped < 5:
                continue
            scores[key] = dict(accuracy=correct / sum(counts), hallucination=wrong / (wrong + skipped),
                               source="local", suite=batch["suite"], samples=sum(counts), tested_at=stamp)
        return scores
    except (OSError, AttributeError, KeyError, ValueError, TypeError, RecursionError):
        return {}


def adjust(measures, verification, effort_for):
    if verification != "sources":
        return
    from . import agents, routes
    targets = {}
    public_targets = {}
    for name, measure in measures.items():
        route = routes.resolve(name)
        if not route or not route.model or measure.get("status") == "unsupported":
            continue
        spec = agents.get(route.agent)
        if not spec or not agents.model_argument(spec, route.model):
            continue
        effort = (route.effort or effort_for(name)) if spec.supports_effort else "default"
        targets[name] = (route.model, effort)
        # OpenCode prefixes its wire model ID with a local provider name.
        wire = route.model.partition("/")[2] if spec.vendor == "opencode" else route.model
        public_targets[name] = (wire, effort)
    scores = local_results()
    if sum(bool(match(scores, *pair)) for pair in set(targets.values())) < 2:
        scores = read()
        targets = public_targets
    known = {}
    for name, pair in targets.items():
        hit = match(scores, *pair)
        if hit:
            measures[name]["knowledge"] = dict(hit, model=pair[0], effort=pair[1])
            known[pair] = hit
    if len(known) < 2:
        return
    # Compare expected correct minus wrong answers. Hallucination is conditional
    # on *not* answering correctly. A missing observation gets no adjustment.
    def quality(row):
        return row["accuracy"] - (1 - row["accuracy"]) * row["hallucination"]

    mean = sum(map(quality, known.values())) / len(known)
    for measure in measures.values():
        if measure.get("knowledge"):
            measure["knowledge_delta"] = round(max(-.06, min(.06, .1 * (quality(measure["knowledge"]) - mean))), 4)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def refresh():
    if read(ttl=DAY):
        return "current"
    key = os.getenv("SODUS_AA_API_KEY")
    if not key:
        return "offline"
    request = urllib.request.Request(URL, headers={"x-api-key": key})
    with urllib.request.build_opener(_NoRedirect()).open(request, timeout=15) as response:
        raw = response.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError("oversized benchmark response")
    store(json.loads(raw))
    return "updated"


def start(log):
    if not os.getenv("SODUS_AA_API_KEY"):
        return

    def loop():
        while True:
            try:
                status = refresh()
                if status == "updated":
                    log("AA-Omniscience snapshot updated")
            except Exception as exc:
                log(f"AA-Omniscience update failed: {type(exc).__name__}")
            time.sleep(6 * 3600)

    threading.Thread(target=loop, name="omniscience", daemon=True).start()
