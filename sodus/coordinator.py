"""A-plane coordinator: plan the full execution pipeline for one task.

The coordinator answers one question before anything runs:
  "Given this task, which route executes it, which route reviews it,
   how hard should it work, and when is a review mandatory?"

It wraps policy.assess + policy.recommend and adds:
- Review gating  : difficulty drives none / advisory / blocking
- Reviewer route : prefer a distinct model family
- Effort         : bumped for hard tasks, reduced for trivial ones
- A-plane bundle : ephemeral context for executor→reviewer handoff

This module has no I/O side effects. It never reads the DB, never writes
files, never dispatches a run. The caller (runner.py) owns that.
"""

from __future__ import annotations

import json
import re
import time
import tomllib
from dataclasses import asdict, dataclass, field
from typing import NamedTuple

from . import agents, config, policy, routes

# ---------------------------------------------------------------------------
# Review policy
# ---------------------------------------------------------------------------

#: difficulty threshold at which a review becomes non-optional
BLOCKING_THRESHOLD = 4

#: difficulty threshold at which advisory review is added
ADVISORY_THRESHOLD = 3

#: For high-difficulty tasks, prefer stronger/more capable reviewers
#: For low-difficulty tasks, prefer cheaper/faster reviewers
#: These are agent preferences, not route names (routes are resolved dynamically)
_HIGH_REVIEW_AGENT_PREFERENCE = ("claude", "codex", "dsh", "opencode-gemini", "opencode-glm")
_LOW_REVIEW_AGENT_PREFERENCE = ("dsh", "codex", "opencode-glm", "claude", "opencode-gemini")

# Legacy defaults only when no model was specified.
_AGENT_FAMILIES: dict[str, str] = {
    "claude": "anthropic",
    "minimax": "minimax",
    "codex": "openai",
    "dsh": "deepseek",
    "opencode-glm": "glm",
    "opencode-gemini": "gemini",
}


def _family(route: str) -> str:
    """Declared model first. A CLI can host several different families."""
    resolved = routes.resolve(route)
    if resolved is None:
        return "unknown"
    if resolved.model:
        return routes.model_family(resolved.model)
    if resolved.agent == "native-codex":
        try:
            path = config.harness_home("codex") / "config.toml"
            data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
            profile = data.get("profile")
            model = data.get("model")
            if profile:
                model = data.get("profiles", {}).get(profile, {}).get("model", model)
            # Launch still verifies login and pins the official endpoint.
            # This identifies a family, never an exact model receipt.
            if (model is None and routes.billing_source(route) == "subscription"
                    and agents.uses_openai_endpoint(data)):
                return "openai"
            return routes.model_family(model) if isinstance(model,str) else "unknown"
        except (ValueError, TypeError, OSError, AttributeError):
            return "unknown"
    return _AGENT_FAMILIES.get(route, _AGENT_FAMILIES.get(resolved.agent, "unknown"))


def _routes_by_agent_preference(agent_preference: tuple[str, ...]) -> list[str]:
    """Return present routes sorted by agent preference order.

    Routes with agents earlier in the preference list come first.
    Within same agent group, routes appear in present_routes() order.
    Agents not in the preference list are appended as fallback.
    """
    present = policy.present_routes()
    # Group routes by their agent
    by_agent: dict[str, list[str]] = {}
    for route_name in present:
        resolved = routes.resolve(route_name)
        if resolved is None:
            continue
        agent = resolved.agent
        if agent not in by_agent:
            by_agent[agent] = []
        by_agent[agent].append(route_name)

    # Build ordered list following agent preference
    result = []
    for agent in agent_preference:
        if agent in by_agent:
            result.extend(by_agent[agent])
    # Append any agents not in preference (as fallback)
    for agent, routes_list in by_agent.items():
        if agent not in agent_preference:
            result.extend(routes_list)
    return result


def _pick_reviewer(executor: str, difficulty: int) -> str | None:
    """Choose a reviewer route that is from a different family than executor.

    Returns None when no suitable reviewer is available (graceful degradation).
    Hard tasks prefer a stronger reviewer (high_preference list); easy ones
    prefer a cheap one.

    Uses dynamic route discovery from present_routes() instead of hardcoded
    route names, so new routes are automatically available as reviewers.
    """
    executor_family = _family(executor)
    if executor_family == "unknown":
        return None
    agent_pref = _HIGH_REVIEW_AGENT_PREFERENCE if difficulty >= BLOCKING_THRESHOLD else _LOW_REVIEW_AGENT_PREFERENCE
    candidates = _routes_by_agent_preference(agent_pref)

    # First pass: find different family
    impl = routes.resolve(executor)
    for candidate in candidates:
        target = routes.resolve(candidate)
        if candidate == executor or not target or (impl and target.agent == impl.agent):
            continue
        family = _family(candidate)
        if family != "unknown" and family != executor_family:
            return candidate

    # A second session or an alias cannot establish cross-family independence.
    return None


def _review_kind(difficulty: int, needs: list[str]) -> str:
    """'none' | 'advisory' | 'blocking'."""
    if difficulty >= BLOCKING_THRESHOLD:
        return "blocking"
    if difficulty >= ADVISORY_THRESHOLD or "reasoning" in needs:
        return "advisory"
    return "none"


# ---------------------------------------------------------------------------
# CoordinatorPlan
# ---------------------------------------------------------------------------


@dataclass
class CoordinatorPlan:
    # Execution
    executor_route: str
    effort: str                 # "low" | "medium" | "high" | "xhigh" | "default"
    # Review
    reviewer_route: str | None  # None → skip review
    review_kind: str            # "none" | "advisory" | "blocking"
    # Evidence
    difficulty: int
    kind: str
    needs: list[str] = field(default_factory=list)
    confidence: float = 0.5
    basis: str = "rules-only"
    rationale: str = ""
    # Gating flags
    needs_clarification: bool = False   # True → trigger grill-me before dispatch
    # Raw outputs for debugging / tracing
    assessment: dict = field(default_factory=dict)
    scoring: dict = field(default_factory=dict)
    reviewer_pin: str = ""

    def to_json(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------------------
# plan()
# ---------------------------------------------------------------------------


def plan(
    task_text: str,
    context: str = "",
    cwd: str | None = None,          # noqa: ARG001  reserved for future locality scoring
    *,
    executor: str = "",
    force_review: bool = False,       # e.g. --verify flag
    skip_review: bool = False,        # e.g. --no-review flag
    rules_only: bool = False,
    machine_check: bool = False,
    model_override: bool = False,
) -> CoordinatorPlan:
    """Full coordinator plan: executor, reviewer, effort, review policy.

    Args:
        task_text:    The task goal/brief text.
        context:      Any extra context (cwd path, previous notes, etc.).
        cwd:          Working directory, reserved for future locality scoring.
        force_review: Treat review_kind as at least "advisory" even for easy tasks.
        skip_review:  Override all gating and produce reviewer_route=None.

    The plan is intentionally simple and purely derived from task content
    and route availability. It does not check the DB, does not read files.
    """
    text = (task_text or "").strip()
    if not text:
        return CoordinatorPlan(
            executor_route="claude",
            effort="default",
            reviewer_route=None,
            review_kind="none",
            difficulty=1,
            kind="code",
            rationale="empty task text — using defaults",
        )

    assessment = policy.assess(text, context=context, review=not rules_only and not executor and not routes.restricted())
    if machine_check and assessment.get("verification") == "unknown" and assessment["kind"] in ("ops", "code"):
        assessment["verification"] = "machine"
    if model_override:
        assessment["model_override"] = True
    recommendation = {"route": executor} if executor else policy.recommend(assessment)

    difficulty = assessment["difficulty"]
    kind = assessment.get("kind") or "code"
    needs = list(assessment.get("needs") or [])
    executor_route = str(recommendation.get("route") or "").strip()
    if not executor_route:
        raise ValueError("recommend() returned no route")
    effort = str(recommendation.get("effort") or "default").strip() or "default"
    basis = assessment.get("basis") or "rules-only"
    confidence = assessment.get("confidence") or 0.5
    # Use rules-layer confidence for clarification gating (not the composite
    # confidence that includes Jev). This avoids the "Jev boosts confidence →
    # never clarifies" inversion. When Jev is unavailable the two values are
    # the same; when Jev is healthy, we use the rules' own certainty.
    rules_conf = (assessment.get("rules") or {}).get("confidence", confidence)

    # Detect tasks that need scope clarification (opt-in; flag only, never auto-triggers).
    # Both triggers use rules_conf so the flag is independent of Jev availability.
    # Trigger 1 (blind): rules have no structural signals at all AND are low-confidence.
    # Trigger 2 (scope): broad scope keywords present AND rules are still uncertain.
    _SCOPE_RE = re.compile(
        r"全套|所有(?!权)|任何(?!情况)|整套|全部|一整|全面|全量|每一(?!\d)|全站|全库",
        re.IGNORECASE,
    )
    rules_blind = not assessment.get("signals") and rules_conf < 0.5
    ambiguous_blind = rules_blind and difficulty >= 3
    scope_ambiguous = bool(_SCOPE_RE.search(text)) and rules_conf < 0.65 and difficulty >= 3
    needs_clarification = ambiguous_blind or scope_ambiguous

    # Review gating
    if skip_review:
        review_kind = "none"
        reviewer_route = None
    else:
        review_kind = _review_kind(difficulty, needs)
        if force_review and review_kind == "none":
            review_kind = "advisory"
        reviewer_route = (
            _pick_reviewer(executor_route, difficulty)
            if review_kind != "none"
            else None
        )

    rationale = _build_rationale(
        difficulty, kind, needs, executor_route, effort,
        reviewer_route, review_kind, basis, recommendation,
    )

    return CoordinatorPlan(
        executor_route=executor_route,
        effort=effort,
        reviewer_route=reviewer_route,
        review_kind=review_kind,
        difficulty=difficulty,
        kind=kind,
        needs=needs,
        confidence=confidence,
        basis=basis,
        rationale=rationale,
        needs_clarification=needs_clarification,
        assessment=assessment,
        scoring=recommendation.get("scoring") or {},
    )


def _build_rationale(
    difficulty: int,
    kind: str,
    needs: list[str],
    executor: str,
    effort: str,
    reviewer: str | None,
    review_kind: str,
    basis: str,
    recommendation: dict,
) -> str:
    need_text = ", ".join(needs) if needs else "无特殊能力"
    r = (
        f"难度 {difficulty}/5，类型 {kind}，需要 {need_text}。"
        f"执行路由 {executor}（effort {effort}），基于 {basis}。"
        f"置信度 {recommendation.get('confidence', 0):.2f}。"
    )
    if reviewer:
        r += f" 审查路由 {reviewer}（{review_kind}）。"
    else:
        r += " 跳过审查。"
    r += f" {recommendation.get('rationale') or ''}"
    return r.strip()
