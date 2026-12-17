"""Offline paired benchmark. Run as a standalone script, not against a user daemon."""

import argparse
from contextlib import redirect_stdout
from http.server import ThreadingHTTPServer
import gc
import io
import json
import math
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import threading
import time


WORKER = """
import sys, time, json
sys.stdin.read()
def say(text):
    print(json.dumps({"type":"assistant", "message":{"content":[{"type":"text","text":text}]}}), flush=True)
say("ready=" + str(time.time()))
for i in range(int(sys.argv[2])):
    say("progress " + str(i))
if sys.argv[3] == "overlap":
    print(json.dumps({"type": "user", "message": {"content": [{
        "type": "tool_result", "is_error": True, "content": "fixture"}]}}), flush=True)
time.sleep(float(sys.argv[1]))
print(json.dumps({"type":"result","result":"done","usage":{"input_tokens":4,"output_tokens":2}}), flush=True)
"""


class Output(io.StringIO):
    first_ms = None

    def write(self, value):
        if value.startswith("ready=") and self.first_ms is None:
            self.first_ms = (time.time() - float(value[6:])) * 1000
        return super().write(value)


def run(root, args):
    # Isolate before the first import. The fixture never launches a real assistant.
    os.environ.update(SODUS_HOME=str(root / "state"), SODUS_WORKSPACE="bench",
                      HOME=str(root), USERPROFILE=str(root), SODUS_OBSERVE_SYNC="0")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from sodus import agents, config, db, mcp, providers, routes, runner, server
    from sodus.cli import client
    if config.HOME != root / "state":
        raise RuntimeError("state directory not isolated")
    work = root / "work"
    work.mkdir()
    worker = root / "worker.py"
    worker.write_text(WORKER, encoding="utf8")
    cmd = (sys.executable, "-I", "-B", "-S", str(worker), str(args.seconds), str(args.events), args.client)
    agents.SPECS["fixture"] = agents.AgentSpec(
        name="fixture", vendor="claude", command=cmd, accepts=(providers.ANTHROPIC,))
    config.load_secrets = lambda ws=None: {"LOCAL_FIXTURE_KEY": "dummy"}
    providers.upsert(providers.Provider(name="fixture", protocol=providers.ANTHROPIC,
                     base_url="https://example.invalid", key_secret="LOCAL_FIXTURE_KEY"))
    routes.upsert(routes.Route(name="fixture", agent="fixture", providers=("fixture",)))
    config.token()

    prompt = runner.build_prompt({"goal": "benchmark"}, "", "fixture", str(work))

    def direct():
        start = time.perf_counter()
        result = subprocess.run(cmd, cwd=work, input=prompt, text=True, capture_output=True,
                                check=True, timeout=args.seconds + 30)
        elapsed = time.perf_counter() - start
        if json.loads(result.stdout.splitlines()[-1])["result"] != "done":
            raise RuntimeError("unexpected direct result")
        return 1000 * elapsed

    def invoke(tool, **params):
        reply = mcp.call_tool(tool, params)
        if reply["isError"]:
            raise RuntimeError(reply["content"][0]["text"])
        return json.loads(reply["content"][0]["text"])

    def via(overlap=False):
        tid = db.create_task("benchmark")["id"]
        output = Output()
        start = time.perf_counter()
        lead_ms = None
        if args.client in ("mcp", "overlap"):
            result = invoke("sodus_run", task_id=tid, route="fixture", cwd=str(work),
                            wait=args.client == "mcp")
            rid = result["run_id"]
            if args.client == "overlap":
                # Same failed tool call, same simulated independent, read-only work.
                # The only difference is whether the latter starts before worker exit.
                cursor = 0
                triggered = None
                while True:
                    result = invoke("sodus_run_status", run_id=rid, after=cursor, wait_ms=5000)
                    progress = result["progress"]
                    cursor = progress["cursor"]
                    if any(s["type"] == "tool_result" for s in progress["signals"]):
                        if triggered is not None:
                            raise RuntimeError("duplicate signal")
                        triggered = time.time()
                        if overlap:
                            time.sleep(args.prepare)
                    if result["status"] not in ("queued", "running") and not progress["more"]:
                        break
                    if time.perf_counter() - start > args.seconds + args.prepare + 30:
                        raise RuntimeError("fixture deadline")
                if triggered is None:
                    raise RuntimeError("missing tool signal")
                if not overlap:
                    time.sleep(args.prepare)
                lead_ms = 1000 * (result["ended_at"] - triggered)
        else:
            rid = client.call("POST", "/runs", dict(task_id=tid, route="fixture", cwd=str(work)))["id"]
            with redirect_stdout(output):
                client.watch(rid)
        elapsed = 1000 * (time.perf_counter() - start)
        seen_at = time.time()
        record = db.get_run(rid)
        if record["status"] != "completed" or (config.HOME / "runs" / rid / "final.md").read_text() != "done":
            raise RuntimeError("unexpected Sodus result: " + str(record.get("error")))
        if db.write_holder(str(work)) or runner.read_handoff(tid, rid)["integrity"] != "ok":
            raise RuntimeError("lock or handoff failure")
        if lead_ms is not None:
            return elapsed, lead_ms
        result = {"sodus_ms": elapsed, "return_ms": (seen_at - record["ended_at"]) * 1000}
        timing = json.loads(record["usage_json"]).get("timing")
        if timing:
            result["control_pct"] = timing["control_pct"]
            result["total_ms"] = 1000 * timing["total_s"]
        if args.client == "cli":
            if output.first_ms is None or output.getvalue().count("progress ") != args.events:
                raise RuntimeError("missing streamed progress")
            result["first_output_lag_ms"] = output.first_ms
        return result

    samples = []
    with ThreadingHTTPServer(("127.0.0.1", 0), server.Handler) as http:
        client.BASE = f"http://127.0.0.1:{http.server_port}"
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        try:
            for i in range(args.pairs + 1):
                if args.client == "overlap":
                    times = {early: via(early) for early in ([False, True] if i % 2 else [True, False])}
                    serial, early = times[False][0], times[True][0]
                    if i:
                        samples.append(dict(serial_ms=serial, overlap_ms=early,
                                            signal_lead_ms=times[True][1],
                                            saved_pct=100 * (serial - early) / serial))
                    continue
                if i % 2:
                    routed = via()
                    control = direct()
                else:
                    control = direct()
                    routed = via()
                if i:
                    delta = routed["sodus_ms"] - control
                    samples.append(dict(direct_ms=control, **routed, delta_ms=delta,
                                        share_pct=100 * delta / routed["sodus_ms"]))
        finally:
            http.shutdown()
            thread.join()
    # Do not tear down the isolated home while the terminal event is being written.
    end = time.monotonic() + 5
    while time.monotonic() < end:
        if db.events_filtered(db.list_runs(limit=1)[0]["id"], ("run.completed",)):
            break
        time.sleep(0.02)
    def summary(values):
        return dict(median=round(statistics.median(values), 2),
                    p95=round(sorted(values)[math.ceil(len(values) * .95) - 1], 2))
    print(json.dumps(dict(version=config.VERSION, **vars(args),
          stats={k:summary([s[k] for s in samples]) for k in samples[0]})))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client", choices=["cli", "mcp", "overlap"], default="mcp")
    parser.add_argument("--pairs", type=int, default=7)
    parser.add_argument("--seconds", type=float, default=1)
    parser.add_argument("--events", type=int, default=0)
    parser.add_argument("--prepare", type=float, default=.6,
                        help="seconds of synthetic independent work in the overlap experiment")
    args = parser.parse_args()
    if not 0 <= args.prepare <= 120:
        parser.error("expected 0..120 seconds of preparation")
    if not 1 <= args.pairs <= 100 or not 0 <= args.seconds <= 120 or not 0 <= args.events <= 10000:
        parser.error("expected 1..100 pairs, 0..120 seconds and 0..10000 events")
    with tempfile.TemporaryDirectory(prefix="sodus-overhead-") as folder:
        try:
            run(Path(folder).resolve(), args)
        finally:
            gc.collect()  # Release SQLite cycles before Windows removes the fixture.
