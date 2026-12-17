"""Bounded autonomous execution of an approved plan. All receipts live in its existing journal."""
from __future__ import annotations

import json
import os
from pathlib import Path

from . import automation, config, db, dispatch

LIMITS = {"max_runs", "seconds", "idle_seconds", "resume_on_restart"}


def valid(limits):
    return (isinstance(limits, dict) and limits.keys() == LIMITS
            and type(limits["resume_on_restart"]) is bool
            and all(type(limits[k]) is int and 0 < limits[k] <= 2147483647
                    for k in ("max_runs", "seconds", "idle_seconds")))


def _directory(root):
    path = Path(root).resolve(strict=True)
    info = path.stat()
    return [str(path), info.st_dev, info.st_ino]


def binding(root, route, expected=None):
    policy = automation.settings()
    if not policy or policy["level"] != 3:
        raise ValueError("a bounded plan requires L3")
    request = {"candidates": [route], "billing": ["local", "subscription"]}
    body, selection = dispatch.bind({"dispatch": {**request, "expected": expected}})
    choice = selection["selected"]
    selection["grant"] = automation.authorize(root, choice)
    return dict(provider=body["provider"], profile=body["profile"], model=body["model"],
                effort=body["effort"], dispatch_selection=selection)


def start(row, manifest):
    limits = row["plan_json"].get("run_limits")
    if limits is None and automation.settings() is None:
        return
    if not valid(limits) or row.get("approved_by") != "human":
        raise ValueError("L3 requires reviewed run_limits and human approval")
    if any(n.get("readonly_inputs") for n in manifest["nodes"]):
        raise ValueError("bounded plans currently require serial project nodes")
    now = db.now()
    bounds = dict(**limits, started_at=now, deadline=now + limits["seconds"],
                  directory=_directory(row["cwd"]), routes={})
    for n in manifest["nodes"]:
        route = n["route"]
        if route not in bounds["routes"]:
            selected = binding(row["cwd"], route)["dispatch_selection"]
            bounds["routes"][route] = [selected["selected"]["fingerprint"], selected["grant"]]
    manifest["bounds"] = bounds


def check(bounds, root, route):
    if not bounds:
        if automation.settings() is not None:
            raise ValueError("restricted automation requires a bounded schedule")
        return {}
    if db.now() >= bounds["deadline"]:
        raise ValueError("goal deadline reached")
    if _directory(root) != bounds["directory"]:
        raise ValueError("goal directory identity changed")
    fingerprint, grant = bounds["routes"][route]
    selected = binding(root, route, fingerprint)
    if selected["dispatch_selection"]["grant"] != grant:
        raise ValueError("goal authorization changed")
    return selected


def stop_reason(bounds, rid, started):
    if not bounds:
        return None
    now = db.now()
    if now >= bounds["deadline"]:
        return "goal deadline reached"
    if (automation.settings() or {}).get("level") != 3:
        return "L3 permission withdrawn"
    with db.connect() as c:
        last = c.execute("SELECT MAX(ts) FROM event WHERE run_id=?"
                         " AND type IN ('message','tool_call','tool_result','verify.green')", (rid,)).fetchone()[0]
    if now - (last or started) >= bounds["idle_seconds"]:
        return "no progress within idle limit"
    return None


def progress(row):
    nodes = row["nodes"]
    done = {n["node_id"] for n in nodes if n["status"] == "done"}
    saved = row["schedule"]
    waiting = {n["node_id"]: sorted(set(n["deps"]) - done) for n in saved["nodes"]
               if set(n["deps"]) - done and n["node_id"] not in done}
    return dict(completed=len(done), total=len(nodes), waiting=waiting,
                started=sum(bool(n["run_id"]) for n in nodes),
                runs={n["node_id"]: n["run_id"] for n in nodes if n["run_id"]})


def signal(c, pid, state):
    """Persist one state change in the same transaction as the plan, never on a read."""
    c.execute("INSERT INTO event(run_id,seq,type,payload_json,ts)"
              " SELECT ?,COALESCE(MAX(seq),0)+1,'plan.signal',?,? FROM event WHERE run_id=?",
              (pid, json.dumps({"state": state}), db.now(), pid))


def inbox(ack=None):
    """One current decision per plan, shared by clients of the workspace. Reads do not consume it."""
    with db.connect() as c:
        if ack is not None:
            if os.environ.get("SODUS_ROLE") == "worker" or os.environ.get("SODUS_RUN") == "1":
                raise ValueError("workers cannot acknowledge notices")
            c.execute("BEGIN IMMEDIATE")
        rows = c.execute(
            "SELECT p.id,p.status,e.seq,e.ts,e.type,e.payload_json FROM plan p JOIN event e ON e.run_id=p.id"
            " WHERE p.workspace_id=? AND p.status IN ('failed','review_failed','done','cancelled','paused')"
            " AND e.id=(SELECT MAX(id) FROM event WHERE run_id=p.id AND type IN ('plan.signal','plan.ack'))"
            " AND e.ts>? ORDER BY e.ts DESC", (config.workspace_id(), db.now()-7*86400)).fetchall()
        out = []
        for row in rows:
            if row["type"] != "plan.signal" or json.loads(row["payload_json"])["state"] != row["status"]:
                continue
            pid, status = row["id"], row["status"]
            token = f"{pid}.{row['seq']}"
            if ack == token:
                c.execute("INSERT INTO event(run_id,seq,type,payload_json,ts)"
                          " SELECT ?,COALESCE(MAX(seq),0)+1,'plan.ack','{}',? FROM event WHERE run_id=?",
                          (pid, db.now(), pid))
                continue
            out.append(dict(id=token, plan_id=pid, state=status, at=row["ts"],
                            priority="decision" if status in ("failed","review_failed") else "info",
                            inspect=f"sodus plan show {pid}"))
    return sorted(out, key=lambda item: item["priority"])
