"""Resolve execution policy separately from process ownership and scheduling."""
from __future__ import annotations

from . import clarify, config, coordinator, policy, routes


def task_brief(task: dict) -> str:
    """The text `policy.assess` judges: what to do and how it will be accepted."""
    parts: list[str] = []
    for key in ("title", "goal", "acceptance"):
        value = str(task.get(key) or "").strip()
        if value and value not in parts:
            parts.append(value)
    return "\n".join(parts)


def decide(task: dict, requested: str, force_review: bool = False, skip_review: bool = False, *,
           clarify_first: bool = False, preview: bool = False,
           machine_check: bool = False, model_override: bool = False) -> dict:
    """Pick the route to run, and remember who picked it.

    For ``auto`` the task text goes through coordinator.plan(); the
    recommended executor route is used only if it can run, otherwise
    the first ready alternative does.

    For explicit routes with ``force_review=True``, coordinator.plan()
    is still called to pick a reviewer, but the requested route is used
    as the executor (decoupling "who executes" from "should we review").

    For explicit routes without force_review, assessment is recorded
    with ``review=False`` to skip the expensive review planning.

    Returns a dict with the chosen route and enough evidence for
    `_record_policy`. It raises when an explicit review cannot be planned.
    """
    requested = (requested or "").strip() or config.default_route()
    auto = requested.lower() == "auto"
    if auto and not config.role_defaults()["executor"][0]:
        if preview:
            return dict(route=None, fallback={"reason":"no_default_route"})
        raise ValueError("no default route for automatic selection; run sodus setup")
    decision: dict = {
        "requested": requested,
        "chosen_by": "policy" if auto else "operator",
        "route": requested,
        "assessment": {},
        "recommendation": {},
        "fallback": None,
        "error": "",
    }
    if not auto and routes.resolve(requested) is None:
        # Let resolve_for_run raise its usual "unknown route" error; there
        # is no point assessing a task for a route that cannot exist.
        return decision

    try:
        # Call coordinator.plan() when auto=True OR force_review=True
        should_plan = auto or force_review
        if should_plan:
            rules_only = preview or (auto and protects_native_default())
            coord_plan = coordinator.plan(task_brief(task), force_review=force_review,
                                          skip_review=skip_review, executor="" if auto else requested,
                                          **({"machine_check": True} if machine_check else {}),
                                          **({"model_override": True} if model_override else {}),
                                          **({"rules_only": True} if rules_only else {}))
            decision["assessment"] = coord_plan.assessment
            decision["recommendation"] = {
                "route": coord_plan.executor_route,
                "rationale": coord_plan.rationale,
                "confidence": coord_plan.confidence,
                "effort": coord_plan.effort,
                "scoring": coord_plan.scoring,
            }
            decision["coordinator_plan"] = coord_plan.to_json()

            # L1 Intake: opt-in only (--clarify flag). Never runs automatically.
            # When enabled, calls Sonnet 5.5 to identify under-specified scope
            # and writes refined_spec.md alongside the run. The spec is for
            # human review — it does NOT change how the executor sees the task.
            # TODO(D-001): implement answer-injection state machine to make
            # the spec actually affect execution.
            if not preview and clarify_first and coord_plan.needs_clarification and not routes.restricted():
                _cr = clarify.run(task_brief(task), coord_plan.assessment)
                decision["clarification"] = _cr.to_dict()

            if auto:
                # Use coordinator's executor recommendation
                decision["route"] = coord_plan.executor_route
                usable = ready_route(decision["recommendation"])
                if not usable and protects_native_default():
                    raise ValueError("no authorized automatic route")
                decision["route"] = usable or coord_plan.executor_route
                if usable and usable != coord_plan.executor_route:
                    # F1 fix: re-pick reviewer for the actual (fallback'd) executor
                    # to prevent executor == reviewer (same-agent self-review).
                    actual_reviewer = (coordinator._pick_reviewer(usable, coord_plan.difficulty)
                                       if coord_plan.review_kind != "none" else None)
                    coord_plan_dict = decision["coordinator_plan"]
                    # Update both reviewer and executor in the plan to reflect actual routes used
                    coord_plan_dict["executor_route"] = usable
                    coord_plan_dict["reviewer_route"] = actual_reviewer
                    decision["fallback"] = {
                        "reason": "recommended route is not ready",
                        "fallback_route": usable,
                        "recommended": coord_plan.executor_route,
                        "error": "",
                        "reviewer_updated": actual_reviewer,
                    }
            else:
                # Reviewer selection already used the explicit executor.
                decision["route"] = requested
            return decision
        # Non-auto, no force_review: assess for context, skip review planning
        assessment = policy.assess(task_brief(task), review=False)
        recommendation = {"skipped": "explicit_route"}
    except Exception as exc:  # noqa: BLE001 - dispatch must survive policy
        decision["error"] = f"{type(exc).__name__}: {exc}"
        if auto and protects_native_default():
            if preview:
                return dict(route=None, assessment=decision["assessment"],
                            fallback={"reason":"automatic_selection_blocked"})
            raise ValueError("no authorized automatic route") from exc
        if force_review or (decision.get("coordinator_plan") or {}).get("review_kind") == "blocking":
            raise RuntimeError(f"review planning failed: {exc}") from exc
        if not auto:
            return decision
        fallback = ready_route({"route": config.default_route()}) or config.default_route()
        decision["route"] = fallback
        decision["fallback"] = {
            "reason": "policy_error",
            "fallback_route": fallback,
            "recommended": "",
            "error": decision["error"],
        }
        return decision

    decision["assessment"] = assessment
    decision["recommendation"] = recommendation
    decision["route"] = requested
    return decision

def protects_native_default():
    name = config.role_defaults()["executor"][0]
    return not name or name.startswith("native-")


def auto_authorized(name):
    """A personal subscription is not permission to use an unrelated managed account."""
    if name.startswith("native-"):
        return routes.native_auto(name)
    route = routes.resolve(name)
    if not route or not all(routes.background_allowed(p) for p in route.providers):
        return False
    if not protects_native_default():
        return True
    policy = config.load_config().get("routing") or {}
    allowed = policy.get("allowed_providers") or []
    return bool(route and route.providers and all(
        routes.permitted(p) and (routes.included(p) or p in allowed) for p in route.providers
    ))


def review_pin(plan, cwd) -> str:
    """Recheck a planned reviewer at submission, admission and before use."""
    from . import agents, dispatch
    name = plan.reviewer_route
    route = routes.resolve(name) if name else None
    spec = agents.get(route.agent) if route else None
    if (not route or not spec or spec.vendor not in ("claude", "codex", "pi", "agy")
            or not auto_authorized(name) or not routes.ready(name)
            or not all(routes.background_allowed(p) for p in route.providers)):
        raise ValueError("reviewer not available for background review")
    pin = dispatch.route_id(name, cwd=cwd)
    if not pin or (plan.reviewer_pin and pin != plan.reviewer_pin):
        raise ValueError("dispatch_changed: reviewer changed")
    return pin


def ready_route(recommendation: dict) -> str:
    """The recommended route if it can run right now, else the first usable peer.

    "Ready" is the same test `start` applies later: agent present, no
    provider gap, at least one provider with its secret. Picking a route
    the machine cannot reach would turn a policy suggestion into a failed
    dispatch.
    """
    table = routes.load()
    candidates = [str(recommendation.get("route") or "")]
    candidates += [
        str(alt.get("route") or "")
        for alt in (recommendation.get("alternatives") or [])
    ]
    candidates.append(config.role_defaults()["executor"][0])
    candidates += list(table)
    seen: set[str] = set()
    for name in candidates:
        if not name or name in seen or not auto_authorized(name):
            continue
        seen.add(name)
        if name not in table and routes.resolve(name) is None:
            continue
        try:
            if routes.ready(name):
                return name
        except Exception:  # noqa: BLE001 - a readiness probe must not block dispatch
            continue
    return ""
