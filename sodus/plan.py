"""Versioned plan contract, mechanical validation, and SQLite storage."""

from __future__ import annotations
import time
import threading
import shutil, tempfile
import hashlib, json, logging, math, os, re, shlex, subprocess
from pathlib import PureWindowsPath
from pathlib import Path
from . import db, config, plan_goal

PLAN_CONTRACT = """JSON 契约

顶层对象字段：schema_version（整数 1）、goal（非空字符串）、non_goals（字符串数组）、
base_sha（目标仓库可解析的 40 位十六进制 commit）、recon（对象）、milestones（非空数组）、
nodes（数组）、risks（非空字符串数组）、rollback（非空字符串）、review_points（非空字符串数组）。
recon 包含 files（相对路径数组）、tests（命令数组）、agents_md（sha256 或 null）。
milestone 包含 id（唯一非空字符串）、title（非空字符串）、exit_criteria（非空字符串数组）。
node 包含 id（唯一非空字符串）、milestone（已定义的 milestone id）、title、description（非空字符串）、
deps（node id 数组）、可选 verified_deps（deps 中必须通过验收的子集）、file_scope（相对路径数组）、acceptance（非空命令数组）、
difficulty（整数 1–5）、route_hint（非空字符串，例如 sol）、budget_cny（有限非负数字）。

路径必须已存在于 cwd 内，允许目录，禁止绝对路径、上级逃逸和指向外部的符号链接。
新文件应把已存在的父目录列入 file_scope；校验不会创建文件。
deps 必须构成 DAG，每个 milestone 必须有节点。
acceptance 只做命令语法检查，拒绝“完成即可”等自然语言；不会执行，也不代表验收已通过。
可接受 python/pytest/npm 等常见命令或显式相对/绝对可执行路径及 shell 命令。
不检查命令是否安装、不调用模型、不执行 acceptance。

"""


def _plan_contract():
    return PLAN_CONTRACT

HEX40 = re.compile(r"^[0-9a-fA-F]{40}$")
COMMANDS = {"python", "python3", "pytest", "pnpm", "npm", "node", "go", "cargo", "dotnet", "make", "bash", "pwsh", "powershell"}


def is_command(value):
    if not isinstance(value, str) or "\n" in value or "\r" in value:
        return False
    try:
        tokens = shlex.split(value, posix=False)
    except ValueError:
        return False
    if not tokens:
        return False
    executable = tokens[0].strip('"')
    if not re.fullmatch(r"[A-Za-z0-9_./:\\-]+", executable) or executable.startswith("-"):
        return False
    return Path(executable).is_absolute() or "/" in executable or "\\" in executable or executable.lower() in COMMANDS


def _validate_plan(plan: dict, cwd: str | os.PathLike = ".", warnings=None) -> list[dict]:
    errors = []
    root = Path(cwd).resolve()
    if not isinstance(plan, dict):
        return [{"kind": "schema", "path": "$", "message": "must be an object"}]

    def err(kind, path, message):
        errors.append({"kind": kind, "path": path, "message": message})

    def warn(kind, path, message):
        if warnings is not None:
            warnings.append({"kind": kind, "path": path, "message": message})

    if type(plan.get("schema_version")) is not int or plan.get("schema_version") != 1:
        err("schema", "schema_version", "must be 1")
    if not isinstance(plan.get("goal"), str) or not plan["goal"].strip():
        err("goal", "goal", "must be non-empty")
    sha = plan.get("base_sha", "")
    if not isinstance(sha, str) or not HEX40.fullmatch(sha):
        err("base_sha", "base_sha", "must be 40 hex characters")
    else:
        try:
            result = subprocess.run(
                ["git", "cat-file", "-e", sha + "^{commit}"],
                cwd=root,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
                creationflags=config.NO_WINDOW,
            )
            if result.returncode:
                err("base_sha", "base_sha", "commit is not resolvable")
            else:
                head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True,
                                      text=True, timeout=10, check=False, creationflags=config.NO_WINDOW)
                if head.returncode == 0 and head.stdout.strip().lower() != sha.lower():
                    warn("base_sha", "base_sha", "differs from target repository HEAD")
        except (OSError, subprocess.TimeoutExpired):
            err("base_sha", "base_sha", "repository unavailable")

    def text(value):
        return isinstance(value, str) and bool(value.strip())

    def strings(value, nonempty=False):
        return (
            isinstance(value, list)
            and (bool(value) or not nonempty)
            and all(text(x) for x in value)
        )

    if "run_limits" in plan and not plan_goal.valid(plan["run_limits"]):
        err("schema", "run_limits", "need positive max_runs, seconds, idle_seconds and boolean resume_on_restart")
    width = plan.get("parallel_reads",1)
    if type(width) is not int or not 1 <= width <= 16:
        err("parallel_reads","parallel_reads","must be an integer between 1 and 16")
    for key in ("non_goals", "risks", "review_points"):
        if not strings(plan.get(key), key != "non_goals"):
            err("schema", key, "must be a string array")
    if not text(plan.get("rollback")):
        err("schema", "rollback", "must be non-empty text")
    for key in ("nodes", "milestones"):
        if not isinstance(plan.get(key), list):
            err("schema", key, "must be an array")
    recon = plan.get("recon") if isinstance(plan.get("recon"), dict) else {}
    if not isinstance(plan.get("recon"), dict):
        err("schema", "recon", "must be an object")
    for key in ("files", "tests"):
        if not strings(recon.get(key)):
            err("schema", "recon." + key, "must be a string array")
    agent_hash = recon.get("agents_md")
    if "agents_md" not in recon or (
        agent_hash is not None
        and (
            not isinstance(agent_hash, str)
            or not re.fullmatch(r"[0-9a-fA-F]{64}", agent_hash)
        )
    ):
        err("schema", "recon.agents_md", "must be sha256 or null")
    elif agent_hash is not None:
        agents_path = recon.get("agents_md_path", "AGENTS.md")
        if not isinstance(agents_path, str) or not agents_path.strip() or Path(agents_path).is_absolute() or ".." in Path(agents_path).parts:
            err("path", "recon.agents_md_path", "must be a relative repository path")
        else:
            target = root / agents_path
            if not target.resolve().is_relative_to(root):
                err("path", "recon.agents_md_path", "must remain inside repository")
            elif not target.is_file():
                warn("agents_md", "recon.agents_md", f"{agents_path} is missing")
            elif hashlib.sha256(target.read_bytes()).hexdigest().lower() != agent_hash.lower():
                warn("agents_md", "recon.agents_md", f"{agents_path} sha256 mismatch")
    scopes = list(recon.get("files", []) or [])
    nodes = plan.get("nodes", []) or []
    for i, n in enumerate(nodes):
        scopes += list(n.get("file_scope", []) or [])
    for p in scopes:
        if (
            not isinstance(p, str)
            or not p
            or PureWindowsPath(p).drive
            or Path(p).is_absolute()
            or ".." in PureWindowsPath(p).parts
            or not (root / p).resolve().is_relative_to(root)
            or not (root / p).exists()
        ):
            err("path", str(p), "relative path does not exist")
    milestones = plan.get("milestones", []) or []
    mids = {m.get("id") for m in milestones}
    seen = set()
    for m in milestones:
        if not text(m.get("id")) or m["id"] in seen:
            err("milestone", "milestones", "ids must be unique non-empty strings")
        seen.add(m.get("id"))
        if not text(m.get("title")) or not strings(m.get("exit_criteria"), True):
            err("milestone", str(m.get("id")), "title and exit criteria required")
    ids = [n.get("id") for n in nodes]
    for x in ids:
        if ids.count(x) > 1:
            err("duplicate_id", str(x), "node id is duplicated")
    graph = {x: [] for x in ids}
    for n in nodes:
        if "readonly_inputs" in n:
            from . import plan_snapshot
            try:
                plan_snapshot.validate(root,n)
            except (ValueError,OSError) as exc:
                err("snapshot",str(n.get("id")),str(exc))
        for key in ("id", "title", "description", "route_hint"):
            if not text(n.get(key)):
                err("schema", key, "must be non-empty text")
        for key in ("deps", "file_scope"):
            if not strings(n.get(key)):
                err("schema", key, "must be a string array")
        if n.get("milestone") not in mids:
            err("milestone", str(n.get("id")), "milestone reference is missing")
        required = n.get("verified_deps", [])
        if not strings(required) or not set(required).issubset(n.get("deps") or []):
            err("dependency", str(n.get("id")), "verified_deps must be a subset of deps")
        for d in n.get("deps", []) or []:
            if d not in graph:
                err("dependency", str(n.get("id")), "dependency reference is missing")
            else:
                graph[n["id"]].append(d)
        acc = n.get("acceptance", []) or []
        if (
            not isinstance(acc, list)
            or not acc
            or not all(isinstance(a, str) and a.strip() and is_command(a) for a in acc)
        ):
            err(
                "acceptance",
                str(n.get("id")),
                "acceptance must contain executable commands",
            )
        if type(n.get("difficulty")) is not int or not 1 <= n["difficulty"] <= 5:
            err("difficulty", str(n.get("id")), "difficulty must be 1..5")
        if (
            type(n.get("budget_cny")) not in (int, float)
            or not math.isfinite(n["budget_cny"])
            or n["budget_cny"] < 0
        ):
            err("budget", str(n.get("id")), "budget_cny must be non-negative")
    state = {}

    def visit(x):
        if state.get(x) == 1:
            return True
        if state.get(x) == 2:
            return False
        state[x] = 1
        cyc = any(visit(y) for y in graph.get(x, []))
        state[x] = 2
        return cyc

    if any(visit(x) for x in graph):
        err("cycle", "nodes", "dependencies contain a cycle")
    if not milestones:
        err("milestone", "milestones", "at least one milestone required")
    for m in milestones:
        if not any(n.get("milestone") == m.get("id") for n in nodes):
            err("milestone", str(m.get("id")), "milestone has no nodes")
    for key in ("risks", "review_points", "rollback"):
        if not plan.get(key):
            err("metadata", key, "must be non-empty")
    return errors


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def import_plan(value, cwd="."):
    plan = load(value) if isinstance(value, (str, Path)) else value
    warnings = []
    errors = validate_plan(plan, cwd, warnings)
    if errors:
        raise ValueError(json.dumps(errors, ensure_ascii=False))
    raw = json.dumps(plan, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    pid = db.new_id("plan")
    now = db.now()
    with _connect_meta() as c:
        c.execute(
            "INSERT INTO plan (id,workspace_id,task_id,version,parent_id,status,base_sha,plan_json,hash,errors_json,created_at,validated_at,approved_by,approved_at,warnings_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                pid,
                config.workspace_id(),
                None,
                1,
                None,
                "validated",
                plan["base_sha"],
                raw,
                hashlib.sha256(raw.encode()).hexdigest(),
                "[]",
                now,
                now,
                None,
                None,
                json.dumps(warnings),
            ),
        )
        c.execute('INSERT INTO plan_execution(plan_id,cwd) VALUES(?,?)', (pid, str(Path(cwd).resolve())))
        for n in plan["nodes"]:
            c.execute(
                "INSERT INTO plan_node(plan_id,node_id,title,status,task_id) VALUES(?,?,?,?,?)",
                (pid, n["id"], n.get("title", ""), "pending", None),
            )
    return pid


def get_plan(pid):
    with _connect_meta() as c:
        p = c.execute(
            "SELECT * FROM plan WHERE id=? AND workspace_id=?",
            (pid, config.workspace_id()),
        ).fetchone()
        if not p:
            return None
        out = dict(p)
        out["plan_json"] = json.loads(out["plan_json"])
        meta = c.execute('SELECT * FROM plan_execution WHERE plan_id=?', (pid,)).fetchone()
        out.update(dict(meta) if meta else dict(run_id=None, review_run_id=None, review_json=None, cwd=None))
        if out.get('review_json'):
            out['review_json'] = json.loads(out['review_json'])
        saved = c.execute("SELECT payload_json FROM event WHERE run_id=? AND type='plan.schedule'"
                          " ORDER BY id DESC LIMIT 1", (pid,)).fetchone()
        out["schedule"] = json.loads(saved[0]) if saved else None
        out["nodes"] = [
            dict(x)
            for x in c.execute("SELECT * FROM plan_node WHERE plan_id=?", (pid,))
        ]
        if out["schedule"] and out["schedule"].get("bounds"):
            out["progress"] = plan_goal.progress(out)
        return out


def list_plans():
    with _connect_meta() as c:
        return [
            dict(x)
            for x in c.execute(
                "SELECT p.id,p.status,p.version,p.created_at,e.run_id,e.review_json FROM plan p LEFT JOIN plan_execution e ON e.plan_id=p.id WHERE workspace_id=? ORDER BY created_at DESC",
                (config.workspace_id(),),
            )
        ]


def validate_plan(plan, cwd=".", warnings=None):
    """Return structured errors; never execute acceptance or mutate repository."""
    try:
        return _validate_plan(plan, cwd, warnings)
    except (
        TypeError,
        ValueError,
        AttributeError,
        KeyError,
        OSError,
        RecursionError,
    ) as exc:
        return [
            {"kind": "schema", "path": "$", "message": f"invalid plan structure: {exc}"}
        ]

# Additive execution metadata keeps the c1 plan contract and schema version intact.
def _connect_meta():
    return db.connect()


def _update(pid, **fields):
    with db.connect() as c:
        c.execute('UPDATE plan SET ' + ','.join(k + '=?' for k in fields) + ' WHERE id=?',
                  (*fields.values(), pid))


_planner_workspaces = {}


def _isolated_cwd(cwd):
    root = Path(tempfile.mkdtemp(prefix='sodus-plan-'))
    target = root / 'workspace'
    git = False

    def cleanup():
        try:
            if git:
                subprocess.run(['git', 'worktree', 'remove', '--force', str(target)],
                    cwd=cwd, capture_output=True, timeout=30, creationflags=config.NO_WINDOW)
        finally:
            shutil.rmtree(root)

    try:
        probe = subprocess.run(['git', 'rev-parse', '--show-toplevel'], cwd=cwd,
            capture_output=True, text=True, timeout=10, creationflags=config.NO_WINDOW)
        if probe.returncode == 0:
            git = True
            subprocess.run(['git', 'worktree', 'add', '--detach', str(target), 'HEAD'],
                cwd=cwd, capture_output=True, check=True, timeout=60, creationflags=config.NO_WINDOW)
            relative = Path(cwd).resolve().relative_to(Path(probe.stdout.strip()).resolve())
            workdir = target / relative
        else:
            shutil.copytree(cwd, target, ignore=lambda directory, names: [
                name for name in names if name in {
                    '.git', '.venv', 'venv', 'node_modules', '__pycache__',
                    '.pytest_cache', '.mypy_cache', '.ruff_cache', 'cache',
                    '.cache', 'checkpoints'} or (Path(directory) / name).is_symlink()])
            workdir = target
        return str(workdir), cleanup
    except Exception:
        cleanup()
        raise


def _cleanup_planner(rid):
    cleanup = _planner_workspaces.pop(rid, None)
    if cleanup:
        try:
            cleanup()
        except Exception:
            logging.getLogger(__name__).exception('planner workspace cleanup failed: %s', rid)


def _start_planner_run(prompt, cwd, route, kind='plan'):
    from . import runner
    cleanup = None
    try:
        isolated, cleanup = _isolated_cwd(cwd)
    except Exception:
        logging.getLogger(__name__).warning(
            'planner isolation failed; falling back to original cwd, readonly is not guaranteed: %s', cwd,
            exc_info=True)
        isolated = cwd
    try:
        task = db.create_task(prompt)
        run = runner.RUNNER.start(task['id'], route_name=route, cwd=isolated, kind=kind,
            note='plan-only, do not write files', verify_run=False, readonly=True,
            include_handoff=False, include_memory=False)
        if cleanup:
            _planner_workspaces[run['id']] = cleanup
        return run
    except Exception:
        if cleanup:
            cleanup()
        raise


def _extract_json(rid):
    messages = [e['payload']['text'] for e in db.events_filtered(rid, ('message',))
                if e['type'] == 'message' and isinstance(e['payload'].get('text'), str)
                and e['payload'].get('role', 'assistant') == 'assistant']
    if not messages:
        raise ValueError('no assistant message')
    for raw in reversed(messages):
        text = raw.strip()
        candidates = re.findall(r'```(?:json)?\s*\n(.*?)\n\s*```', text, re.S | re.IGNORECASE)
        # A planner may explain the plan before emitting the JSON object; accept
        # the first balanced-looking object as well as a fenced block.
        start, end = text.find('{'), text.rfind('}')
        if 0 <= start < end:
            candidates.append(text[start:end + 1])
        candidates.append(text)
        for candidate in candidates:
            try:
                result = json.loads(candidate)
            except (TypeError, ValueError):
                continue
            if isinstance(result, dict):
                return result
    raise ValueError('last assistant message must contain one JSON object')


def _planner_timeout(rid):
    from . import runner, scheduler
    runner.RUNNER.stop(rid)
    # Only the runner owns completion, slot and writer release for admitted work.
    if not scheduler.get(rid):
        db.update_run(rid, status="failed", ended_at=db.now(), error="planning deadline exceeded")
    raise TimeoutError("planning deadline exceeded")


def _wait_run(rid, timeout=None):
    from . import runner
    deadline = time.monotonic() + (timeout if timeout is not None else config.plan_timeout())
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            _planner_timeout(rid)
        run = runner.RUNNER.wait(rid, timeout=min(remaining, 1), poll=min(remaining, 0.1))
        if time.monotonic() >= deadline:
            _planner_timeout(rid)
        if run['status'] == 'completed':
            return
        if run['status'] not in ('queued', 'running'):
            raise ValueError('run failed: ' + str(run.get('error') or run['status']))


def _finish_create(pid):
    row = None
    try:
        row = get_plan(pid)
        _wait_run(row['run_id'])
        value = _extract_json(row['run_id'])
        warnings = []
        errors = validate_plan(value, row['cwd'], warnings)
        if errors:
            _update(pid, status='failed', errors_json=json.dumps(errors))
            return
        raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        with db.connect() as c:
            c.execute('UPDATE plan SET status=?,base_sha=?,plan_json=?,hash=?,errors_json=?,validated_at=? WHERE id=?',
                      ('validated', value['base_sha'], raw, hashlib.sha256(raw.encode()).hexdigest(), json.dumps(warnings), db.now(), pid))
            for n in value['nodes']:
                c.execute('INSERT INTO plan_node(plan_id,node_id,title,status,task_id) VALUES(?,?,?,?,?)', (pid, n['id'], n['title'], 'pending', None))
    except Exception as exc:
        logging.getLogger(__name__).exception('plan background completion failed: %s', pid)
        _update(pid, status='failed', errors_json=json.dumps([dict(kind='planner', message=str(exc))]))

    finally:
        if row:
            _cleanup_planner(row['run_id'])


def create(goal, cwd='.', acceptance='', route=None, wait=True):
    """Start a fresh, retryable plan attempt; return its persisted view."""
    if not isinstance(goal, str) or not goal.strip():
        raise ValueError('goal required')
    if not isinstance(acceptance, str) or (route is not None and not isinstance(route, str)):
        raise ValueError('invalid acceptance or route')
    target = str(Path(cwd).resolve())
    if not Path(target).is_dir():
        raise ValueError('cwd must be an existing directory')
    pid = db.new_id('plan')
    with _connect_meta() as c:
        c.execute('INSERT INTO plan (id,workspace_id,task_id,version,parent_id,status,base_sha,plan_json,hash,errors_json,created_at,validated_at,approved_by,approved_at,warnings_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                  (pid, config.workspace_id(), None, 1, None, 'draft', None, '{}', None, '[]', db.now(), None, None, None, '[]'))
        c.execute('INSERT INTO plan_execution(plan_id,cwd) VALUES(?,?)', (pid, target))
    try:
        schema = _plan_contract()
        prompt = ('Read-only planning only. Do not write files, commit, or execute acceptance commands.\n'
                  'Reconnaissance required: git rev-parse HEAD; git ls-files; read AGENTS.md and test commands. '
                  'Reference real repository-relative paths.\nGoal: ' + goal + '\nConstraints / acceptance: ' + acceptance +
                  '\nThe last assistant message must contain only one JSON object, no fences or explanation. Schema:\n' + schema)
        run = _start_planner_run(prompt, target, route or config.planner_route())
        with _connect_meta() as c:
            c.execute('UPDATE plan_execution SET run_id=? WHERE plan_id=?', (run['id'], pid))
        _update(pid, status='planning')
        if wait:
            _finish_create(pid)
        else:
            row = get_plan(pid)
            threading.Thread(target=_finish_create, args=(pid,), daemon=True).start()
            return row
    except Exception as exc:
        _update(pid, status='failed', errors_json=json.dumps([dict(kind='planner', message=str(exc))]))
    return get_plan(pid)


def review(plan_id, route=None):
    """Launch review asynchronously and return the reviewing plan immediately."""
    row = get_plan(plan_id)
    if row is None:
        raise KeyError(plan_id)
    if row['status'] not in ('validated', 'reviewed', 'review_failed'):
        raise ValueError('review requires a validated plan')
    selected = config.plan_review_route(route)
    if not row.get('cwd'):
        raise ValueError('plan has no repository context; create a planner attempt first')
    prompt = ('Read-only independent review. Do not write files or run acceptance commands. '
              'Inspect repository context, AGENTS.md, git rev-parse HEAD and git ls-files. '
              'Last assistant message must be JSON only: {"verdict":"approve|revise|reject","findings":[]}.\n'
              + json.dumps(row['plan_json'], ensure_ascii=False))
    with _connect_meta() as c:
        changed = c.execute("UPDATE plan SET status='reviewing',errors_json='[]' WHERE id=?"
                            " AND workspace_id=? AND status=? AND hash=?",
                            (plan_id, config.workspace_id(), row["status"], row["hash"])).rowcount
        if not changed:
            raise ValueError("plan changed or already under review")
        c.execute("UPDATE plan_execution SET review_run_id=NULL,review_json=NULL WHERE plan_id=?", (plan_id,))
    try:
        run = _start_planner_run(prompt, row['cwd'], selected, kind='plan_review')
        with _connect_meta() as c:
            c.execute('UPDATE plan_execution SET review_run_id=? WHERE plan_id=?', (run['id'], plan_id))
        if get_plan(plan_id)["status"] != "reviewing":
            from . import runner
            runner.RUNNER.stop(run["id"])
        threading.Thread(target=_finish_review,args=(plan_id,run['id'],selected),daemon=True).start()
    except Exception as exc:
        with _connect_meta() as c:
            if c.execute("UPDATE plan SET status='review_failed',errors_json=? WHERE id=? AND status='reviewing'",
                         (json.dumps([dict(kind='review',message=str(exc))]), plan_id)).rowcount:
                plan_goal.signal(c, plan_id, "review_failed")
        raise ValueError(f"review start failed: {exc}") from exc
    return get_plan(plan_id)


def _settle_review(c, pid, rid, status, errors):
    return c.execute("UPDATE plan SET status=?,errors_json=? WHERE id=? AND status='reviewing'"
                     " AND EXISTS (SELECT 1 FROM plan_execution WHERE plan_id=? AND review_run_id=?)",
                     (status, json.dumps(errors), pid, pid, rid)).rowcount


def _finish_review(plan_id, run_id, selected=None):
    try:
        _wait_run(run_id, timeout=config.review_timeout())
        result = _extract_json(run_id)
        if result.get('verdict') not in ('approve', 'revise', 'reject') or not isinstance(result.get('findings'), list):
            raise ValueError('invalid review verdict/findings')
        result["review_route"] = selected or db.get_run(run_id).get("route")
        with _connect_meta() as c:
            if _settle_review(c, plan_id, run_id, "reviewed", []):
                c.execute("UPDATE plan_execution SET review_json=? WHERE plan_id=?", (json.dumps(result), plan_id))
    except Exception as exc:
        logging.getLogger(__name__).exception('plan review failed: %s', plan_id)
        with _connect_meta() as c:
            if _settle_review(c, plan_id, run_id, "review_failed", [dict(kind="review", message=str(exc))]):
                plan_goal.signal(c, plan_id, "review_failed")

    finally:
        _cleanup_planner(run_id)


def approve(plan_id, by):
    row = get_plan(plan_id)
    if row is None:
        raise KeyError(plan_id)
    if by != 'human':
        raise ValueError('approval requires explicit by=human')
    if row['status'] != 'reviewed' or (row.get('review_json') or {}).get('verdict') != 'approve':
        raise ValueError('approval requires review verdict=approve (revise/reject cannot be approved)')
    raw = json.dumps(row['plan_json'], ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    if hashlib.sha256(raw.encode()).hexdigest() != row['hash']:
        raise ValueError('plan hash mismatch')
    warnings = []
    errors = validate_plan(row['plan_json'], row['cwd'], warnings)
    agents_path = Path(row['cwd']) / row['plan_json']['recon'].get('agents_md_path', 'AGENTS.md')
    if agents_path.exists() and row['plan_json']['recon'].get('agents_md') is None:
        raise ValueError('AGENTS.md hash required')
    if errors or warnings:
        raise ValueError('approval validation failed: ' + json.dumps(errors + warnings))
    with db.connect() as c:
        if not c.execute("UPDATE plan SET status='approved', approved_by=?, approved_at=?"
                         " WHERE id=? AND status='reviewed' AND hash=? AND EXISTS"
                         " (SELECT 1 FROM plan_execution WHERE plan_id=? AND review_run_id IS ?)",
                         (by, db.now(), plan_id, row["hash"], plan_id, row["review_run_id"])).rowcount:
            raise ValueError("review changed before approval")
    return get_plan(plan_id)


def reconcile():
    """Stop lost collectors at startup. Never promote partial reviews or resume a cancellation."""
    with _connect_meta() as c:
        c.execute("BEGIN IMMEDIATE")
        rows = c.execute("SELECT id,status FROM plan WHERE workspace_id=? AND status IN"
                         " ('planning','reviewing','executing','materializing','cancelling','pausing')",
                         (config.workspace_id(),)).fetchall()
        for row in rows:
            state = row["status"]
            target = {"cancelling":"cancelled", "reviewing":"review_failed", "pausing":"paused"}.get(state, "failed")
            errors = json.dumps([dict(kind=state, message="daemon restarted; inspect prior execution before continuing")])
            c.execute("UPDATE plan SET status=?,errors_json=? WHERE id=?", (target, errors, row["id"]))
            c.execute("UPDATE plan_node SET status='failed' WHERE plan_id=? AND status='running'", (row["id"],))
            if state in ("executing", "pausing", "cancelling", "reviewing"):
                plan_goal.signal(c, row["id"], target)
    return [row["id"] for row in rows]


def restart_goals(interrupted):
    """One reconciliation pass at boot. Never replay a node with an uncertain receipt."""
    for pid in interrupted:
        try:
            row = get_plan(pid)
            bounds = (row.get("schedule") or {}).get("bounds")
            if (row["status"] == "failed" and bounds and bounds["resume_on_restart"]
                    and json.loads(row["errors_json"])[0]["kind"] == "executing"):
                resume(pid, wait=False)
        except Exception as exc:
            logging.getLogger(__name__).warning("Goal %s remains blocked: %s", pid, exc)


def _ordered_nodes(row):
    pending = list(row['plan_json']['nodes'])
    ordered, seen = [], set()
    while pending:
        ready = [n for n in pending if set(n['deps']) <= seen]
        if not ready:
            raise ValueError('invalid plan DAG')
        for node in ready:
            ordered.append(node)
            seen.add(node['id'])
            pending.remove(node)
    return ordered


# Serializes materialization within this daemon; execution also uses a DB CAS
# so independent callers cannot both claim the same approved plan.
_materialize_lock = threading.RLock()


def materialize(plan_id):
    with _materialize_lock:
        row = get_plan(plan_id)
        if row is None:
            raise KeyError(plan_id)
        if row['status'] != 'approved':
            raise ValueError('execution requires a human-approved plan')
        # Claim before creating tasks, including across daemon processes.
        with db.connect() as c:
            claimed = c.execute("UPDATE plan SET status='materializing' WHERE id=? AND status='approved'", (plan_id,)).rowcount
        if not claimed:
            raise ValueError('plan is already being materialized or executed')
        try:
            session = None
            for node in _ordered_nodes(row):
                stored = next(n for n in row['nodes'] if n['node_id'] == node['id'])
                if stored['task_id']:
                    continue
                if session is None:
                    session = db.create_session(row['cwd'])['id']
                task = db.create_task(
                    row['plan_json']['goal'] + '\n' + node['description'] +
                    '\nFile scope: ' + ', '.join(node['file_scope']),
                    acceptance='\n'.join(node['acceptance']), title=node['title'], session_id=session)
                with db.connect() as c:
                    c.execute("UPDATE plan_node SET task_id=?,status='materialized' WHERE plan_id=? AND node_id=?",
                              (task['id'], plan_id, node['id']))
        finally:
            _update(plan_id, status='approved')
        return get_plan(plan_id)


def _validate_snapshot(row):
    raw = json.dumps(row["plan_json"], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if hashlib.sha256(raw.encode()).hexdigest() != row["hash"]:
        raise ValueError("plan hash mismatch")
    for item in row["nodes"]:
        if item.get("task_id"):
            task = db.get_task(item["task_id"])
            if not task or task.get("revision"):
                raise ValueError(f"plan task changed: {item['node_id']}; replan before dispatch")


def schedule(plan_id, route=None, node_routes=None):
    """Produce an ordered routing manifest without creating tasks or running a CLI."""
    from . import agents, dispatch, routes
    row = get_plan(plan_id)
    if row is None:
        raise KeyError(plan_id)
    if not row['plan_json'].get('nodes'):
        raise ValueError('plan has no nodes')
    if route is not None and (not isinstance(route, str) or not route.strip()):
        raise ValueError("invalid route")
    overrides = {} if node_routes is None else node_routes
    ids = {n["node_id"] for n in row["nodes"]}
    if (not isinstance(overrides, dict) or overrides.keys() - ids
            or any(not isinstance(v, str) or not v.strip() for v in overrides.values())):
        raise ValueError("invalid node_routes: use existing node IDs and nonempty routes")
    items = []
    for node in _ordered_nodes(row):
        key = node["id"]
        source = "node" if key in overrides else ("plan" if route else "hint")
        chosen = (overrides.get(key) or route or node["route_hint"]).strip()
        resolved = routes.resolve(chosen)
        spec = agents.get(resolved.agent) if resolved else None
        endpoints = [dict(provider=p, billing=routes.billing_source(p), permitted=routes.permitted(p))
                     for p in (resolved.providers if resolved else ())]
        extra = {}
        if "readonly_inputs" in node:
            from . import plan_snapshot
            if chosen != "native-codex" or not spec or not spec.native or spec.vendor != "codex":
                raise ValueError("read-only plan nodes require native-codex sandbox")
            plan_snapshot.validate(row["cwd"],node)
            extra["readonly_inputs"] = node["readonly_inputs"]
        items.append(dict(node_id=key, route=chosen, source=source, route_id=dispatch.route_id(chosen), **extra,
                          harness=spec.vendor if spec else None,
                          mode=("native" if spec.native else "managed") if spec else None,
                          providers=endpoints, deps=node["deps"], verified_deps=node.get("verified_deps", [])))
    return dict(plan_id=plan_id, plan_hash=row["hash"], nodes=items)


def _start_execution(plan_id, manifest, wait):
    snapshot = get_plan(plan_id)
    try:
        if wait:
            _execute_nodes(plan_id, manifest)
            return get_plan(plan_id)
        threading.Thread(target=_execute_nodes, args=(plan_id, manifest), daemon=True).start()
    except Exception:
        _update(plan_id, status="failed")
        raise
    return snapshot


def execute(plan_id, route=None, wait=True, node_routes=None):
    with _materialize_lock:
        manifest = schedule(plan_id, route, node_routes)
        row = get_plan(plan_id)
        if row["status"] != "approved":
            raise ValueError("execution requires a human-approved plan")
        _validate_snapshot(row)
        plan_goal.start(row, manifest)
        row = materialize(plan_id)
        with db.connect() as c:
            claimed = c.execute(
                "UPDATE plan SET status='executing',errors_json='[]' WHERE id=? AND workspace_id=?"
                " AND status='approved' AND hash=?", (plan_id,config.workspace_id(),manifest["plan_hash"])).rowcount
            if not claimed:
                raise ValueError("plan is already executing or changed")
            c.execute("INSERT INTO event(run_id,seq,type,payload_json,ts)"
                      " SELECT ?,COALESCE(MAX(seq),0)+1,'plan.schedule',?,? FROM event WHERE run_id=?",
                      (plan_id, json.dumps(manifest), db.now(), plan_id))
    return _start_execution(plan_id, manifest, wait)


def resume(plan_id, wait=True):
    """Only advance past known completed runs. Never repeat ambiguous side effects."""
    with _materialize_lock:
        row = get_plan(plan_id)
        if not row:
            raise KeyError(plan_id)
        saved = row.get("schedule")
        if (row["status"] not in ("failed", "paused") or row.get("approved_by") != "human"
                or not saved or saved["plan_hash"] != row["hash"]):
            raise ValueError("resume requires a failed, approved plan with a saved schedule")
        _validate_snapshot(row)
        completed = []
        for node in row["nodes"]:
            if not node.get("run_id"):
                if node["status"] in ("done", "running"):
                    raise ValueError("missing execution receipt")
                continue
            run = db.get_run(node["run_id"])
            if (not run or run["task_id"] != node["task_id"] or run["status"] != "completed"
                    or run.get("task_revision") or (run.get("kind") or "work") != "work"):
                raise ValueError(f"unresolved node {node['node_id']}; inspect run before retry")
            if node["status"] != "done" and any(n["node_id"] == node["node_id"] and n.get("readonly_inputs") for n in saved["nodes"]):
                raise ValueError("unresolved snapshot validation")
            completed.append(node["node_id"])
        remaining = {n["node_id"]:n["route"] for n in saved["nodes"] if n["node_id"] not in completed}
        bounds = saved.get("bounds")
        if bool(bounds) != ("run_limits" in row["plan_json"]):
            raise ValueError("goal limits do not match the approved plan")
        if bounds and (any(bounds.get(k) != v for k, v in row["plan_json"]["run_limits"].items())
                       or bounds["deadline"] != bounds["started_at"] + bounds["seconds"]):
            raise ValueError("goal limits changed")
        for route in set(remaining.values()):
            plan_goal.check(bounds, row["cwd"], route)
        if bounds and remaining and len(completed) >= bounds["max_runs"]:
            raise ValueError("goal run limit reached")
        current = schedule(plan_id, node_routes=remaining)
        now = {n["node_id"]: n for n in current["nodes"]}
        for original in saved["nodes"]:
            key = original["node_id"]
            if key in remaining and any(original.get(k) != now[key].get(k) for k in (
                    "mode", "harness", "providers", "route_id", "readonly_inputs", "deps", "verified_deps")):
                raise ValueError(f"dispatch_changed: {key}")
        with db.connect() as c:
            changed = c.execute("UPDATE plan SET status='executing',errors_json='[]' WHERE id=?"
                                " AND workspace_id=? AND status=? AND hash=?",
                                (plan_id, config.workspace_id(), row["status"], saved["plan_hash"])).rowcount
            if not changed:
                raise ValueError("plan already resumed or changed")
            c.executemany("UPDATE plan_node SET status='done' WHERE plan_id=? AND node_id=?",
                          [(plan_id,key) for key in completed])
    return _start_execution(plan_id, saved, wait)


def pause(plan_id):
    with db.connect() as c:
        if not c.execute("UPDATE plan SET status='pausing' WHERE id=? AND workspace_id=?"
                         " AND status='executing'", (plan_id, config.workspace_id())).rowcount:
            raise ValueError("only an executing plan can be paused")
    return get_plan(plan_id)


def cancel(plan_id):
    from . import runner

    with db.connect() as c:
        changed = c.execute("UPDATE plan SET status=CASE WHEN status IN ('reviewing','paused') THEN 'cancelled'"
                            " ELSE 'cancelling' END WHERE id=? AND workspace_id=?"
                            " AND status IN ('executing','reviewing','pausing','paused')", (plan_id, config.workspace_id())).rowcount
        if not changed:
            raise ValueError("plan cannot be cancelled in its current state")
        if c.execute("SELECT status FROM plan WHERE id=?", (plan_id,)).fetchone()[0] == "cancelled":
            plan_goal.signal(c, plan_id, "cancelled")
    row = get_plan(plan_id)
    if row["status"] == "cancelled" and row.get("review_run_id"):
        runner.RUNNER.stop(row["review_run_id"])
    return row


def _cancel_requested(plan_id, *, active=False):
    with db.connect() as c:
        row = c.execute("SELECT status FROM plan WHERE id=? AND workspace_id=?",
                        (plan_id,config.workspace_id())).fetchone()
    return not row or not (row[0] == "executing" or active and row[0] == "pausing")


def _execute_one(plan_id, node, stored, root, bounds=None):
    from . import dispatch, runner, budget, task_context, plan_snapshot
    active = node["node_id"]
    execution = (dict(readonly=True, queue=True, verify_run=False) if node.get("readonly_inputs")
                 else dict(verify_run=True))
    try:
        with plan_snapshot.workspace(root, node) as directory:
            for dep in node["deps"]:
                if stored[dep]["status"] != "done" or not stored[dep]["run_id"]:
                    raise ValueError(f"dependency {dep} is incomplete")
            for dep in node["verified_deps"]:
                dependency = stored[dep]
                context = task_context.read(dependency["task_id"], dependency["run_id"])
                if context["delivery"] != "verified":
                    raise ValueError(f"dependency {dep} has not passed acceptance: {context['delivery']}")
            chosen = node["route"]
            if bounds:
                _validate_snapshot(get_plan(plan_id))
            execution.update(plan_goal.check(bounds, root, chosen))
            if dispatch.route_id(chosen) != node["route_id"]:
                raise ValueError(f"dispatch_changed: {active}")
            info = budget.check(route=chosen)
            if info["over"] or info["gated"]:
                raise ValueError(budget.blocked_message(info))
            # Persist identity before start so a crash cannot leave an invisible writer.
            reserved = db.new_id("run")
            with db.connect() as c:
                if bounds:
                    c.execute("BEGIN IMMEDIATE")
                    count = c.execute("SELECT COUNT(*) FROM plan_node WHERE plan_id=? AND run_id IS NOT NULL",
                                      (plan_id,)).fetchone()[0]
                    if count >= bounds["max_runs"]:
                        raise ValueError("goal run limit reached")
                    if db.now() >= bounds["deadline"]:
                        raise ValueError("goal deadline reached")
                claimed = c.execute("UPDATE plan_node SET run_id=?,status='running' WHERE plan_id=?"
                                    " AND node_id=? AND run_id IS NULL AND EXISTS"
                                    " (SELECT 1 FROM plan WHERE id=? AND status='executing')",
                                    (reserved,plan_id,active,plan_id)).rowcount
                if not claimed:
                    raise ValueError(f"node {active} already claimed")
            try:
                inputs = []
                for dep in node["deps"]:
                    source = stored[dep]
                    handoff = runner.read_handoff(source["task_id"], source["run_id"])
                    if handoff["integrity"] == "mismatch":
                        raise ValueError(f"dependency {dep} handoff digest mismatch")
                    if handoff["integrity"] == "ok":
                        inputs.append(f"## {dep} / {source['task_id']} / {source['run_id']}\n{handoff['text']}")
                    elif handoff["from_run_id"]:
                        raise ValueError(f"dependency {dep} handoff missing")
                extra = {"note": "直接前驱的交付材料，仅作参考，遵守当前节点要求。\n" + "\n".join(inputs)} if inputs else {}
                run = runner.RUNNER.start(stored[active]["task_id"], route_name=chosen, reserved_id=reserved, **extra,
                                          cwd=directory, kind="work", **execution)
            except Exception:
                # A synchronous preflight refusal is retryable only without a run row.
                with db.connect() as c:
                    c.execute("UPDATE plan_node SET run_id=NULL WHERE plan_id=? AND node_id=?"
                              " AND run_id=? AND NOT EXISTS(SELECT 1 FROM run WHERE id=?)",
                              (plan_id,active,reserved,reserved))
                raise
            stored[active]["run_id"] = run["id"]
            if db.get_run(run["id"]):
                db.append_event(run["id"], None, "pipeline.managed",
                                {"role": "plan_node", "plan_id":plan_id, "node_id":active})
            with db.connect() as c:
                c.execute("UPDATE plan_node SET run_id=? WHERE plan_id=? AND node_id=?",
                          (run["id"], plan_id, active))
            started = db.now()
            reason = None
            while True:
                reason = reason or plan_goal.stop_reason(bounds, run["id"], started)
                if reason or _cancel_requested(plan_id, active=True):
                    runner.RUNNER.stop(run["id"])
                result = runner.RUNNER.wait(run["id"], timeout=1, poll=0.1)
                if result["status"] not in ("queued", "running"):
                    break
            if reason:
                raise ValueError(reason)
            if result["status"] != "completed":
                raise ValueError(result.get("error") or "node run " + result["status"])

        with db.connect() as c:
            c.execute("UPDATE plan_node SET status='done' WHERE plan_id=? AND node_id=?", (plan_id,active))
        stored[active]["status"] = "done"
    except Exception:
        with db.connect() as c:
            c.execute("UPDATE plan_node SET status='failed' WHERE plan_id=? AND node_id=?", (plan_id,active))
        raise


def _execute_nodes(plan_id, manifest):
    from concurrent.futures import ThreadPoolExecutor
    active = None
    try:
        row = get_plan(plan_id)
        _validate_snapshot(row)
        stored = {n["node_id"]: n for n in row["nodes"]}
        pending = [n for n in manifest["nodes"] if stored[n["node_id"]]["status"] != "done"]
        width = row["plan_json"].get("parallel_reads", 1)
        while pending:
            if _cancel_requested(plan_id):
                _finish_execution(plan_id, "paused", [])
                return
            wave = [pending.pop(0)]
            if wave[0].get("readonly_inputs"):
                while (pending and len(wave) < width and pending[0].get("readonly_inputs")
                       and all(stored[d]["status"] == "done" for d in pending[0]["deps"])):
                    wave.append(pending.pop(0))
            active = wave[0]["node_id"]
            if len(wave) == 1:
                _execute_one(plan_id, wave[0], stored, row["cwd"], manifest.get("bounds"))
            else:
                # Each reader owns a private snapshot. Global admission is still the scheduler's job.
                with ThreadPoolExecutor(max_workers=len(wave)) as pool:
                    jobs = [(n, pool.submit(_execute_one,plan_id,n,stored,row["cwd"])) for n in wave]
                    for n,future in jobs:
                        active = n["node_id"]
                        future.result()
        _finish_execution(plan_id, "done", [])
    except Exception as exc:
        _finish_execution(plan_id, "failed", [dict(kind="execution", node_id=active, message=str(exc))])


def _finish_execution(pid, result, errors):
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        state = c.execute("SELECT status FROM plan WHERE id=? AND workspace_id=?",
                          (pid, config.workspace_id())).fetchone()
        if not state or state[0] not in ("executing", "cancelling", "pausing"):
            return
        if state[0] == "cancelling":
            result = "cancelled"
        elif result == "paused" and state[0] != "pausing":
            return
        c.execute("UPDATE plan SET status=?,errors_json=? WHERE id=?", (result, json.dumps(errors), pid))
        plan_goal.signal(c, pid, result)


def replan(plan_id, feedback):
    old = get_plan(plan_id)
    if old is None:
        raise KeyError(plan_id)
    if not isinstance(feedback, str) or not feedback.strip():
        raise ValueError('feedback required')
    pid = db.new_id('plan')
    with db.connect() as c:
        c.execute('INSERT INTO plan(id,workspace_id,version,parent_id,status,plan_json,errors_json,created_at) VALUES(?,?,?,?,?,?,?,?)',
                  (pid, config.workspace_id(), old['version'] + 1, plan_id, 'planning', '{}', '[]', db.now()))
        c.execute('INSERT INTO plan_execution(plan_id,cwd,feedback) VALUES(?,?,?)', (pid, old['cwd'], feedback))
    try:
        prompt = ('Read-only replanning. Do not write files or execute acceptance. Reinspect repository HEAD and AGENTS.md. '
                  'Return only one JSON object matching this contract:\n' + _plan_contract() +
                  '\nPrevious plan:\n' + json.dumps(old['plan_json'], ensure_ascii=False) + '\nFeedback:\n' + feedback)
        run = _start_planner_run(prompt, old['cwd'], config.planner_route())
        with db.connect() as c:
            c.execute('UPDATE plan_execution SET run_id=? WHERE plan_id=?', (run['id'], pid))
        snapshot = get_plan(pid)
        threading.Thread(target=_finish_create, args=(pid,), daemon=True).start()
        return snapshot
    except Exception as exc:
        _update(pid, status='failed', errors_json=json.dumps([dict(kind='planner', message=str(exc))]))
        return get_plan(pid)
