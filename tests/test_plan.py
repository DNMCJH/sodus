import copy
import json
import sqlite3
import subprocess
from pathlib import Path
import pytest
from sodus import config, db, plan
from sodus.cli import main


@pytest.fixture
def valid(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HOME", tmp_path / "state")
    monkeypatch.setenv("SODUS_WORKSPACE", "plan-test")
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.org",
            "commit",
            "--allow-empty",
            "-m",
            "base",
        ],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    sha = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=repo, text=True
    ).strip()
    value = dict(
        schema_version=1,
        goal="test",
        non_goals=[],
        base_sha=sha,
        recon=dict(files=["."], tests=["python -m pytest"], agents_md=None),
        milestones=[dict(id="m1", title="first", exit_criteria=["tests pass"])],
        nodes=[
            dict(
                id="n1",
                milestone="m1",
                title="test",
                description="test plan",
                deps=[],
                file_scope=["."],
                acceptance=["python -m pytest"],
                difficulty=1,
                route_hint="sol",
                budget_cny=0,
            )
        ],
        risks=["risk"],
        rollback="restore",
        review_points=["review"],
    )
    return value, repo


@pytest.mark.parametrize(
    "kind", ["base_sha", "path", "cycle", "acceptance", "duplicate_id", "milestone"]
)
def test_six_errors(valid, kind):
    value, repo = valid
    if kind == "base_sha":
        value["base_sha"] = "0" * 40
    if kind == "path":
        value["nodes"][0]["file_scope"] = ["missing.py"]
    if kind == "cycle":
        value["nodes"][0]["deps"] = ["n1"]
    if kind == "acceptance":
        value["nodes"][0]["acceptance"] = []
    if kind == "duplicate_id":
        value["nodes"].append(copy.deepcopy(value["nodes"][0]))
    if kind == "milestone":
        value["milestones"].append(
            dict(id="empty", title="empty", exit_criteria=["pass"])
        )
    assert kind in {e["kind"] for e in plan.validate_plan(value, repo)}
    with pytest.raises(ValueError):
        plan.import_plan(value, repo)
    assert plan.list_plans() == []


def test_roundtrip_cli(valid, tmp_path, capsys):
    value, repo = valid
    assert plan.validate_plan(value, repo) == []
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(value), encoding="utf-8")
    assert main(["plan", "validate", str(path), "--cwd", str(repo), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["valid"]
    assert main(["plan", "import", str(path), "--cwd", str(repo)]) == 0
    pid = capsys.readouterr().out.strip()
    stored = plan.get_plan(pid)
    assert stored["plan_json"] == value
    assert stored["status"] == "validated" and stored["version"] == 1
    assert stored["nodes"][0]["node_id"] == "n1"
    assert stored["approved_at"] is None
    assert main(["plan", "show", pid, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["id"] == pid
    assert main(["plan", "list"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["id"] == pid
    assert main(["plan", "show", "missing"]) == 1
    assert main(["plan", "validate", str(path) + "missing", "--json"]) == 1
    path.write_text("{", encoding="utf-8")
    assert main(["plan", "validate", str(path), "--json"]) == 1


def test_v5_migration(valid):
    config.ensure_dirs()
    with sqlite3.connect(config.HOME / "sodus.sqlite3") as c:
        c.executescript(db.SCHEMA)
        c.execute("INSERT INTO meta VALUES('schema_version','5')")
        c.execute("INSERT INTO task(id,title) VALUES('old','preserved')")
    for _ in range(3):
        db._SCHEMA_READY.clear()
        with db.connect() as c:
            assert (
                c.execute(
                    "SELECT value FROM meta WHERE key='schema_version'"
                ).fetchone()[0]
                == "13"
            )
            assert (
                c.execute("SELECT title FROM task WHERE id='old'").fetchone()[0]
                == "preserved"
            )
            assert c.execute("SELECT count(*) FROM plan").fetchone()[0] == 0
            assert c.execute("SELECT count(*) FROM plan_node").fetchone()[0] == 0


@pytest.mark.parametrize(
    "value", [None, [], {"nodes": [None]}, {"nodes": [{"id": []}]}]
)
def test_malformed(value):
    assert plan.validate_plan(value)


@pytest.mark.parametrize(
    "field,value",
    [
        ("budget_cny", -1),
        ("budget_cny", float("nan")),
        ("difficulty", True),
        ("difficulty", 6),
        ("acceptance", ["完成即可"]),
        ("acceptance", "pytest"),
        ("file_scope", ["../"]),
        ("deps", ["missing"]),
    ],
)
def test_node_constraints(valid, field, value):
    document, repo = valid
    document["nodes"][0][field] = value
    assert plan.validate_plan(document, repo)


def test_workspace_isolation(valid, monkeypatch):
    value, repo = valid
    pid = plan.import_plan(value, repo)
    monkeypatch.setenv("SODUS_WORKSPACE", "other-plan-workspace")
    assert plan.get_plan(pid) is None
    assert plan.list_plans() == []


def test_cli_invalid_plan(valid, tmp_path, capsys):
    value, repo = valid
    value["nodes"][0]["acceptance"] = ["完成即可"]
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps(value), encoding="utf-8")
    for action in ("validate", "import"):
        assert main(["plan", action, str(path), "--cwd", str(repo), "--json"]) == 1
        assert json.loads(capsys.readouterr().out)["errors"]
    assert plan.list_plans() == []


def test_planner_route(monkeypatch):
    monkeypatch.setattr(config, 'load_config', lambda: {})
    with pytest.raises(ValueError, match="sodus setup"):
        config.planner_route()
    monkeypatch.setattr(config, 'load_config', lambda: {'routing': {'planner': 'opus'}})
    assert config.planner_route() == 'opus'
    monkeypatch.setattr(config, 'load_config', lambda: {'routing': {'planner': ' sol '}})
    assert config.planner_route() == 'sol'


@pytest.fixture
def fake_planner(valid, monkeypatch):
    value, repo = valid
    config.HOME.mkdir(exist_ok=True)
    config.config_path().write_text(json.dumps({'routing':{'planner':'opus','plan_review':'sol'}}))
    calls = []
    outputs = [json.dumps(value)]
    def start(prompt, cwd, route, kind='plan'):
        rid = 'fake-' + str(len(calls))
        calls.append(dict(prompt=prompt, cwd=cwd, route=route, kind=kind))
        db.append_event(rid, 1, 'message', {'text': 'earlier explanation'})
        db.append_event(rid, 2, 'message', {'text': outputs[0]})
        return {'id': rid}
    monkeypatch.setattr(plan, '_start_planner_run', start)
    monkeypatch.setattr(plan, '_wait_run', lambda rid, timeout=None: None)
    return value, repo, calls, outputs


def test_create_retry_and_extract(fake_planner):
    value, repo, calls, outputs = fake_planner
    outputs[0] = 'garbage'
    failed = plan.create('goal', repo)
    assert failed['status'] == 'failed' and json.loads(failed['errors_json'])
    assert failed['run_id'] == 'fake-0'
    outputs[0] = '{}'
    assert plan.create('goal', repo)['status'] == 'failed'
    outputs[0] = '```json\n' + json.dumps(value) + '\n```'
    row = plan.create('goal', repo, 'pytest', route='custom')
    assert row['status'] == 'validated' and row['plan_json'] == value
    assert row['hash'] and row['base_sha'] == value['base_sha'] and row['nodes']
    assert calls[-1]['route'] == 'custom' and calls[-1]['kind'] == 'plan'
    assert 'git ls-files' in calls[-1]['prompt'] and 'Do not write files' in calls[-1]['prompt']
    assert plan.get_plan(failed['id'])['status'] == 'failed'


@pytest.mark.parametrize('verdict', ['approve', 'revise', 'reject'])
def test_review_and_human_gate(fake_planner, verdict):
    _, repo, calls, outputs = fake_planner
    row = plan.create('goal', repo)
    with pytest.raises(ValueError):
        plan.approve(row['id'], 'human')
    outputs[0] = json.dumps(dict(verdict=verdict, findings=['checked']))
    reviewing = plan.review(row['id'])
    assert reviewing['status'] in ('reviewing', 'reviewed')
    reviewed = _await_plan_status(row['id'], 'reviewed')
    assert reviewed['status'] == 'reviewed'
    assert reviewed['review_json']['verdict'] == verdict
    assert calls[-1]['route'] == 'sol' and calls[-1]['kind'] == 'plan_review'
    with pytest.raises(ValueError):
        plan.approve(row['id'], 'agent')
    if verdict == 'approve':
        approved = plan.approve(row['id'], 'human')
        assert approved['status'] == 'approved' and approved['approved_at']
        assert approved['approved_by'] == 'human'
    else:
        with pytest.raises(ValueError, match='verdict=approve'):
            plan.approve(row['id'], 'human')


def test_invalid_review_clears_old_verdict(fake_planner):
    _, repo, _, outputs = fake_planner
    row = plan.create('goal', repo)
    outputs[0] = '{"verdict":"approve","findings":[]}'
    plan.review(row['id'])
    _await_plan_status(row['id'], 'reviewed')
    outputs[0] = '{"verdict":"wrong","findings":[]}'
    plan.review(row['id'])
    failed = _await_plan_status(row['id'], 'review_failed')
    assert json.loads(failed['errors_json'])
    with pytest.raises(ValueError):
        plan.approve(row['id'], 'human')


def _await_plan_status(pid, status):
    import time
    for _ in range(200):
        row = plan.get_plan(pid)
        if row['status'] == status:
            return row
        time.sleep(.005)
    raise AssertionError(f'plan did not reach {status}: {row["status"]}')


def test_review_async_transition_and_timeout(fake_planner, monkeypatch):
    _, repo, _, outputs = fake_planner
    row = plan.create('goal', repo)
    outputs[0] = json.dumps(dict(verdict='approve', findings=[]))
    gate = __import__('threading').Event()
    original_wait = plan._wait_run
    def blocked_wait(rid, timeout=None):
        gate.wait(.05)
        if timeout == .01:
            raise TimeoutError('review deadline exceeded')
        return original_wait(rid, timeout)
    monkeypatch.setattr(plan, '_wait_run', blocked_wait)
    monkeypatch.setattr(config, 'review_timeout', lambda: .01)
    reviewing = plan.review(row['id'])
    assert reviewing['status'] == 'reviewing'
    gate.set()
    failed = _await_plan_status(row['id'], 'review_failed')
    assert 'deadline exceeded' in failed['errors_json']


def test_validator_drift_warnings_and_acceptance_semantics(valid):
    value, repo = valid
    (repo / 'drift.txt').write_text('head moved', encoding='utf-8')
    subprocess.run(['git', 'add', 'drift.txt'], cwd=repo, check=True)
    subprocess.run(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.org', 'commit', '-m', 'drift'], cwd=repo, check=True, capture_output=True)
    value['recon']['agents_md'] = 'a' * 64
    (repo / 'AGENTS.md').write_text('actual rules', encoding='utf-8')
    warnings = []
    errors = plan.validate_plan(value, repo, warnings)
    assert not errors
    assert {w['kind'] for w in warnings} == {'base_sha', 'agents_md'}
    value['nodes'][0]['acceptance'] = ['tests pass']
    assert any(e['kind'] == 'acceptance' for e in plan.validate_plan(value, repo))


def test_validator_agents_missing_warning(valid):
    value, repo = valid
    value['recon']['agents_md'] = 'a' * 64
    warnings = []
    assert not plan.validate_plan(value, repo, warnings)
    assert any(w['kind'] == 'agents_md' and 'missing' in w['message'] for w in warnings)


def test_http_plans(fake_planner, monkeypatch):
    monkeypatch.delenv("SODUS_ROLE", raising=False)
    import threading
    import time
    import urllib.request
    import urllib.error
    from http.server import ThreadingHTTPServer
    from sodus import server
    _, repo, _, outputs = fake_planner
    httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    def request(path, body=None, auth=True):
        req = urllib.request.Request(f'http://127.0.0.1:{httpd.server_port}' + path,
            data=json.dumps(body).encode() if body is not None else None,
            headers={'Content-Type': 'application/json', **({'Authorization': 'Bearer ' + config.token()} if auth else {})})
        try:
            with urllib.request.urlopen(req) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as exc:
            return exc.code, json.load(exc)
    try:
        assert request('/plan', {'goal': 'test'}, auth=False)[0] == 401
        assert request('/plan', {})[0] == 400
        temporary = plan.import_plan(fake_planner[0], repo)
        assert request('/plans/' + temporary + '/execute', {})[0] == 400
        assert request('/plans/' + temporary + '/replan', {})[0] == 400
        assert request('/plans/' + temporary + '/replan', {'feedback': 'smaller'})[0] == 202
        plan._update(temporary, status='approved')
        with monkeypatch.context() as patch:
            patch.setattr(plan, '_execute_nodes', lambda *args: None)
            assert request('/plans/' + temporary + '/execute', {})[0] == 202
        assert request('/plans/' + temporary + '/execute', {})[0] == 400

        assert request('/plans/missing')[0] == 404
        assert request('/plans/missing/review', {})[0] == 404
        code, row = request('/plan', {'goal': 'test', 'cwd': str(repo)})
        assert code == 202 and row['run_id'] and row['plan_id'] == row['id'] and row['status'] == 'planning'
        for _ in range(100):
            code, row = request('/plans/' + row['id'])
            if row['status'] != 'planning':
                break
            time.sleep(.01)
        assert row['status'] == 'validated'
        outputs[0] = json.dumps(dict(verdict='approve', findings=[]))
        code, reviewing = request('/plans/' + row['id'] + '/review', {})
        assert code == 202 and reviewing['status'] == 'reviewing'
        for _ in range(100):
            code, reviewing = request('/plans/' + row['id'])
            if reviewing['status'] != 'reviewing':
                break
            time.sleep(.01)
        assert reviewing['status'] == 'reviewed'
        path = '/plans/' + row['id']
        assert request(path + '/approve', {'by': 'human'}) == (403, {'error': 'approve_requires_cli'})
        assert plan.get_plan(row['id'])['status'] == 'reviewed'
        row = plan.get_plan(row['id'])
        plan._update(row['id'], status='validated')
        outputs[0] = '{"verdict":"approve","findings":[]}'
        assert request(path + '/review', {})[1]['status'] in ('reviewing', 'reviewed')
        for _ in range(100):
            _, reviewed = request(path)
            if reviewed['status'] != 'reviewing': break
            time.sleep(.01)
        assert reviewed['status'] == 'reviewed'
        assert request(path + '/approve', {'by': 'robot'})[0] == 403
        assert request(path + '/approve', {'by': 'human'}) == (403, {'error': 'approve_requires_cli'})
        assert plan.get_plan(row['id'])['status'] == 'reviewed'
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join()


def test_cli_execution(valid, capsys, monkeypatch):
    _, repo = valid
    from sodus.cli import client
    from sodus.cli.commands import plan as cli_plan
    calls = []
    def call(method, path, body=None, **kwargs):
        calls.append((method, path, body, kwargs))
        if path == '/plan':
            return {'id': 'fake', 'status': 'planning'}
        if method == 'GET':
            return {'id': 'fake', 'status': 'validated'}
        return {'id': 'fake', 'status': 'reviewed' if path.endswith('/review') else 'approved'}
    monkeypatch.setattr(client, 'ensure_daemon', lambda: None)
    monkeypatch.setattr(client, 'call', call)
    monkeypatch.setattr(cli_plan.time, 'sleep', lambda _: None)
    assert main(['plan', 'new', 'goal', '--cwd', str(repo), '--wait']) == 0
    row = json.loads(capsys.readouterr().out)
    assert row['status'] == 'validated'
    assert [(c[0], c[1]) for c in calls] == [('POST', '/plan'), ('GET', '/plans/fake')]
    assert main(['plan', 'review', row['id']]) == 0
    capsys.readouterr()
    assert calls[-1][1] == '/plans/fake/review' and calls[-1][0] == 'POST'
    calls.clear()
    assert main(['plan', 'new', 'goal', '--no-wait']) == 0
    assert json.loads(capsys.readouterr().out)['status'] == 'planning'
    assert len(calls) == 1 and calls[0][1] == '/plan'
    assert 'runner' not in Path(cli_plan.__file__).read_text(encoding='utf-8')


def test_runner_contract_and_failure(valid, monkeypatch):
    from sodus import runner
    value, repo = valid
    calls = []
    config.ensure_dirs()
    config.config_path().write_text('{"routing":{"planner":"opus"}}')
    def start(task_id, **kwargs):
        calls.append(kwargs)
        assert 'last assistant message' in db.get_task(task_id)['goal']
        db.append_event('integration-fake', 1, 'message', {'text': json.dumps(value)})
        return {'id': 'integration-fake'}
    monkeypatch.setattr(runner.RUNNER, 'start', start)
    monkeypatch.setattr(runner.RUNNER, 'wait', lambda rid, **kwargs: {'status': 'completed'})
    row = plan.create('test', repo)
    assert row['status'] == 'validated'
    assert calls[0]['kind'] == 'plan' and calls[0]['route_name'] == 'opus'
    assert calls[0]['verify_run'] is False and calls[0]['include_memory'] is False
    assert calls[0]['note'] == 'plan-only, do not write files'
    monkeypatch.setattr(runner.RUNNER, 'start', lambda *a, **kw: {'id': 'failed-fake'})
    monkeypatch.setattr(runner.RUNNER, 'wait', lambda rid, **kwargs: {'status': 'failed', 'error': 'fake failure'})
    row = plan.create('test', repo)
    assert row['status'] == 'failed' and row['run_id'] == 'failed-fake'
    assert 'fake failure' in row['errors_json']


def test_contract_packaged_and_read_failure(fake_planner, monkeypatch):
    _, repo, calls, _ = fake_planner
    monkeypatch.setattr(Path, 'read_text', lambda *a, **kw: (_ for _ in ()).throw(OSError('no docs')))
    assert plan.create('goal', repo, route='custom')['status'] == 'validated'
    assert 'schema_version' in calls[-1]['prompt']
    monkeypatch.setattr(plan, '_plan_contract', lambda: (_ for _ in ()).throw(OSError('contract unavailable')))
    row = plan.create('goal', repo)
    assert row['status'] == 'failed' and 'contract unavailable' in row['errors_json']


def test_planning_deadline(valid, monkeypatch):
    from sodus import runner
    _, repo = valid
    monkeypatch.setenv('SODUS_PLAN_TIMEOUT', '0.01')
    monkeypatch.setattr(plan, '_start_planner_run', lambda *a, **kw: {'id': 'forever'})
    monkeypatch.setattr(runner.RUNNER, 'wait', lambda *a, **kw: {'status': 'running'})
    row = plan.create('goal', repo, route='custom')
    assert row['status'] == 'failed' and 'deadline' in row['errors_json']


@pytest.mark.parametrize('run_status', ['failed', 'completed', 'running', 'missing'])
def test_startup_reconcile(valid, monkeypatch, run_status):
    value, repo = valid
    pid = plan.import_plan(value, repo)
    plan._update(pid, status='planning')
    if run_status != 'missing':
        task = db.create_task('restart test')
        db.create_run(task['id'], 'sol', str(repo), rid='old', kind='plan')
        with db.connect() as c:
            c.execute('UPDATE run SET status=? WHERE id=?', (run_status, 'old'))
    with plan._connect_meta() as c:
        c.execute('UPDATE plan_execution SET run_id=? WHERE plan_id=?', ('old', pid))
    assert plan.reconcile() == [pid]
    assert plan.reconcile() == []
    row = plan.get_plan(pid)
    assert row['status'] == 'failed' and json.loads(row['errors_json'])


def test_cli_deadline(valid, monkeypatch, capsys):
    from sodus.cli import client
    from sodus.cli.commands import plan as cli_plan
    monkeypatch.setattr(client, 'ensure_daemon', lambda: None)
    monkeypatch.setattr(client, 'call', lambda *a, **kw: {'id': 'forever', 'status': 'planning'})
    ticks = iter([0, 0, 1900, 1900])
    monkeypatch.setattr(cli_plan.time, 'monotonic', lambda: next(ticks))
    monkeypatch.setattr(cli_plan.time, 'sleep', lambda _: None)
    assert main(['plan', 'new', 'goal', '--wait']) == 1
    row = json.loads(capsys.readouterr().out)
    assert row['status'] == 'failed' and row['errors'][0]['kind'] == 'timeout'


@pytest.mark.parametrize('path', ['/plan', '/plans/unused/review', '/plans/unused/approve'])
@pytest.mark.parametrize('mode', ['depth', 'worker'])
def test_plan_recursion_denied(valid, monkeypatch, path, mode):
    from sodus import server
    from email.message import Message
    import io
    handler = object.__new__(server.Handler)
    handler.path = path
    handler.headers = Message()
    handler.headers['Authorization'] = 'Bearer ' + config.token()
    handler.headers['Content-Length'] = '2'
    if mode == 'depth':
        handler.headers['X-Sodus-Depth'] = '1'
    else:
        monkeypatch.setenv('SODUS_ROLE', 'worker')
    handler.rfile = io.BytesIO(b'{}')
    replies = []
    monkeypatch.setattr(server, '_json', lambda h, code, body: replies.append((code, body)))
    for name in ('create', 'review', 'approve'):
        monkeypatch.setattr(plan, name, lambda *a, **kw: pytest.fail('must not dispatch'))
    handler._post()
    assert replies == [(403, {'error': 'approve_requires_cli' if path.endswith('/approve') else 'recursion_denied'})]


def test_plan_timeout_config(monkeypatch):
    monkeypatch.setattr(config, 'load_config', lambda: {})
    monkeypatch.delenv('SODUS_PLAN_TIMEOUT', raising=False)
    assert config.plan_timeout() == 1800
    monkeypatch.setenv('SODUS_PLAN_TIMEOUT', '12.5')
    assert config.plan_timeout() == 12.5
    for invalid in ('nan', 'inf', '-1', 'bad'):
        monkeypatch.setenv('SODUS_PLAN_TIMEOUT', invalid)
        assert config.plan_timeout() == 1800


def test_cli_poll_network_timeout(valid, monkeypatch, capsys):
    from sodus.cli import client
    monkeypatch.setattr(client, 'ensure_daemon', lambda: None)
    def call(method, *a, **kwargs):
        if method == 'POST':
            return {'id': 'fake', 'status': 'planning'}
        assert kwargs['retries'] == 0
        raise TimeoutError('socket deadline')
    monkeypatch.setattr(client, 'call', call)
    assert main(['plan', 'new', 'goal']) == 1
    assert json.loads(capsys.readouterr().out)['status'] == 'failed'


@pytest.mark.parametrize('change', ['hash', 'head', 'agents', 'warning'])
def test_approval_revalidates(valid, change, monkeypatch):
    import hashlib
    value, repo = valid
    if change == 'agents':
        (repo / 'AGENTS.md').write_text('before')
        value['recon']['agents_md'] = hashlib.sha256(b'before').hexdigest()
    pid = plan.import_plan(value, repo)
    plan._update(pid, status='reviewed')
    with db.connect() as c:
        c.execute('UPDATE plan_execution SET review_json=? WHERE plan_id=?', ('{"verdict":"approve"}', pid))
        if change == 'hash':
            c.execute("UPDATE plan SET hash='tampered' WHERE id=?", (pid,))
    if change == 'head':
        subprocess.run(['git', '-c', 'user.name=Test', '-c', 'user.email=t@t', 'commit', '--allow-empty', '-m', 'drift'], cwd=repo, check=True, capture_output=True)
    if change == 'agents':
        (repo / 'AGENTS.md').write_text('after')
    if change == 'warning':
        monkeypatch.setattr(plan, 'validate_plan', lambda value, cwd, warnings: warnings.append({'kind':'warning'}) or [])
    with pytest.raises(ValueError):
        plan.approve(pid, 'human')


def test_timeout_stops_worker(valid, monkeypatch):
    from sodus import runner
    task = db.create_task('timeout')
    run = db.create_run(task['id'], 'sol', cwd=str(valid[1]))
    stopped = []
    monkeypatch.setattr(runner.RUNNER, 'stop', lambda rid: stopped.append(rid))
    with pytest.raises(TimeoutError):
        plan._wait_run(run['id'], timeout=0)
    assert stopped == [run['id']]
    assert db.get_run(run['id'])['status'] == 'failed'


def test_review_timeout_stops_and_finishes(valid, monkeypatch):
    from sodus import runner
    value, repo = valid
    pid = plan.import_plan(value, repo)
    task = db.create_task('review timeout')
    run = db.create_run(task['id'], 'sol', cwd=str(repo), kind='plan_review')
    # Match the actual collector's durable claim, including the review generation.
    plan._update(pid, status="reviewing")
    with db.connect() as c:
        c.execute("UPDATE plan_execution SET review_run_id=? WHERE plan_id=?", (run["id"], pid))
    stopped = []
    monkeypatch.setattr(runner.RUNNER, 'stop', lambda rid: stopped.append(rid))
    monkeypatch.setattr(config, 'review_timeout', lambda: 0)
    plan._finish_review(pid, run['id'])
    assert stopped == [run['id']]
    assert plan.get_plan(pid)['status'] == 'review_failed'
    assert db.get_run(run['id'])['status'] == 'failed'


@pytest.mark.parametrize("failure", [False, True])
def test_planner_isolation_cleanup(valid, monkeypatch, failure):
    from sodus import runner
    value, repo = valid
    before = subprocess.run(['git', 'status', '--porcelain'], cwd=repo, capture_output=True).stdout
    seen = []
    def start(task_id, **kwargs):
        isolated = Path(kwargs['cwd'])
        seen.append(isolated)
        assert isolated.resolve() != repo.resolve()
        assert kwargs['readonly'] is True
        (isolated / 'worker-write.txt').write_text('isolated')
        if failure:
            raise RuntimeError('start failed')
        db.append_event('isolated-test', 1, 'message', {'text': json.dumps(value)})
        return {'id': 'isolated-test'}
    monkeypatch.setattr(runner.RUNNER, 'start', start)
    monkeypatch.setattr(runner.RUNNER, 'wait', lambda *a, **kw: {'status': 'completed'})
    row = plan.create('isolation', repo, route='custom')
    assert row['status'] == ('failed' if failure else 'validated')
    assert seen and not seen[0].exists()
    assert not (repo / 'worker-write.txt').exists()
    assert subprocess.run(['git', 'status', '--porcelain'], cwd=repo, capture_output=True).stdout == before
    assert str(seen[0]) not in subprocess.run(['git', 'worktree', 'list'], cwd=repo, capture_output=True, text=True).stdout


def test_planner_copy_filter(tmp_path):
    source = tmp_path / 'source'
    source.mkdir()
    (source / 'keep.txt').write_text('before')
    for name in ('.venv', 'node_modules', 'cache', 'checkpoints'):
        (source / name).mkdir()
        (source / name / 'secret').write_text('excluded')
    cwd, cleanup = plan._isolated_cwd(str(source))
    try:
        copied = Path(cwd)
        assert (copied / 'keep.txt').read_text() == 'before'
        assert not any((copied / n).exists() for n in ('.venv', 'node_modules', 'cache', 'checkpoints'))
        (copied / 'keep.txt').write_text('changed')
        assert (source / 'keep.txt').read_text() == 'before'
    finally:
        cleanup()
    assert not Path(cwd).exists()


def test_isolation_failure_never_launches_in_original_directory(valid, monkeypatch):
    from sodus import runner
    _, repo = valid
    def fail(*a):
        raise OSError('isolation unavailable')
    monkeypatch.setattr(plan, '_isolated_cwd', fail)
    seen = []
    monkeypatch.setattr(runner.RUNNER, 'start', lambda *a, **kw: seen.append(kw) or {'id': 'fallback'})
    with pytest.raises(ValueError, match="planner isolation failed"):
        plan._start_planner_run('test', str(repo), 'sol')
    assert not seen and db.count_runs() == 0


@pytest.mark.parametrize('kind', ['plan', 'plan_review'])
def test_failed_collector_cleans_workspace(valid, monkeypatch, kind):
    value, repo = valid
    pid = plan.import_plan(value, repo)
    isolated, cleanup = plan._isolated_cwd(str(repo))
    plan._planner_workspaces['collector-failed'] = cleanup
    with db.connect() as c:
        c.execute('UPDATE plan_execution SET run_id=? WHERE plan_id=?', ('collector-failed', pid))
    def fail(*a, **kw):
        raise TimeoutError('fake deadline')
    monkeypatch.setattr(plan, '_wait_run', fail)
    if kind == 'plan':
        plan._finish_create(pid)
    else:
        plan._finish_review(pid, 'collector-failed')
    assert not Path(isolated).exists()
    assert 'collector-failed' not in plan._planner_workspaces

@pytest.mark.parametrize('stdin_tty,stdout_tty,role,run,confirmation,success', [
    (False, True, '', '', 'correct', False),
    (True, False, '', '', 'correct', False),
    (True, True, 'worker', '', 'correct', False),
    (True, True, '', '1', 'correct', False),
    (True, True, '', '', 'wrong', False),
    (True, True, '', '', 'eof', False),
    (True, True, '', '', 'correct', True),
])
def test_cli_approval_gate(valid, monkeypatch, capsys, stdin_tty, stdout_tty, role, run, confirmation, success):
    import sys
    from sodus.cli import client
    value, repo = valid
    pid = plan.import_plan(value, repo)
    plan._update(pid, status='reviewed')
    with db.connect() as c:
        c.execute('UPDATE plan_execution SET review_json=? WHERE plan_id=?', ('{"verdict":"approve"}', pid))
    before = plan.get_plan(pid)
    monkeypatch.setenv('SODUS_ROLE', role)
    monkeypatch.setenv('SODUS_RUN', run)
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: stdin_tty)
    monkeypatch.setattr(sys.stdout, 'isatty', lambda: stdout_tty)
    monkeypatch.setattr(client, 'ensure_daemon', lambda: pytest.fail('approval must be local'))
    monkeypatch.setattr(client, 'call', lambda *a, **kw: pytest.fail('approval must not use HTTP'))
    def confirm():
        if confirmation == 'eof':
            raise EOFError('approval cancelled: end of input')
        return pid if confirmation == 'correct' else 'wrong'
    monkeypatch.setattr('builtins.input', confirm)
    assert main(['plan', 'approve', pid, '--by', 'human', '--json']) == (0 if success else 1)
    captured = capsys.readouterr()
    after = plan.get_plan(pid)
    if success:
        assert json.loads(captured.out)['status'] == 'approved'
        assert after['approved_by'] == 'human' and after['approved_at']
    else:
        assert after == before
        if not role and not run and not (stdin_tty and stdout_tty):
            assert 'approval requires an interactive terminal' in captured.out
    if stdin_tty and stdout_tty and not role and not run:
        summary = json.loads(captured.err.splitlines()[0])
        assert summary == dict(id=pid, status='reviewed', review_verdict='approve', plan_hash=before['hash'][:12])
        assert 'Type the plan id' in captured.err

def test_extract_json_accepts_summary_before_object(monkeypatch):
    from sodus import plan as plan_module
    payloads = [
        {'type': 'message', 'payload': {'role': 'assistant', 'text': '这是摘要，不是 JSON。\n\n{"ok": true, "nodes": []}'}},
    ]
    monkeypatch.setattr(plan_module.db, 'events_filtered', lambda rid, kinds: payloads)
    assert plan_module._extract_json('run-test') == {'ok': True, 'nodes': []}


def test_extract_json_accepts_fenced_block_with_summary(monkeypatch):
    from sodus import plan as plan_module
    payloads = [
        {'type': 'message', 'payload': {'role': 'assistant', 'text': '说明\n```json\n{"ok": true}\n```'}},
    ]
    monkeypatch.setattr(plan_module.db, 'events_filtered', lambda rid, kinds: payloads)
    assert plan_module._extract_json('run-test') == {'ok': True}



@pytest.fixture
def executable(valid):
    value, repo = valid
    second = copy.deepcopy(value['nodes'][0])
    second.update(id='n2', title='second', deps=['n1'])
    value['nodes'].insert(0, second)  # deliberately reverse source order
    pid = plan.import_plan(value, repo)
    plan._update(pid, status='approved', approved_by='human', approved_at=db.now())
    return pid, repo


def test_materialize_topology_idempotence(executable, monkeypatch):
    pid, repo = executable
    original, titles = db.create_task, []
    def create(*args, **kwargs):
        titles.append(kwargs['title'])
        return original(*args, **kwargs)
    monkeypatch.setattr(db, 'create_task', create)
    first = plan.materialize(pid)
    assert titles == ['test', 'second']
    assert plan.materialize(pid)['nodes'] == first['nodes']
    assert len(titles) == 2
    for node in first['nodes']:
        task = db.get_task(node['task_id'])
        assert task['acceptance'] == 'python -m pytest'
        assert 'File scope: .' in task['goal']
        assert node['status'] == 'materialized'


@pytest.mark.parametrize('status', ['validated', 'reviewed', 'planning', 'failed', 'executing', 'done'])
def test_execute_requires_approved(valid, status):
    value, repo = valid
    pid = plan.import_plan(value, repo)
    plan._update(pid, status=status)
    for call in (plan.materialize, plan.execute):
        with pytest.raises(ValueError):
            call(pid)
    assert all(n['task_id'] is None for n in plan.get_plan(pid)['nodes'])


@pytest.mark.parametrize('failure', [None, 'run', 'budget', 'start'])
@pytest.mark.parametrize("override,expected", [(None,"sol"),("native-codex","native-codex")])
def test_execute_dag(executable, monkeypatch, failure, override, expected):
    from sodus import runner, budget
    pid, repo = executable
    starts, checks = [], []
    def check(**kwargs):
        checks.append(kwargs)
        return dict(over=False, gated=failure == 'budget' and len(checks) == 2)
    monkeypatch.setattr(budget, 'check', check)
    monkeypatch.setattr(budget, 'blocked_message', lambda _: 'budget blocked')
    def start(tid, **kwargs):
        starts.append((db.get_task(tid)['title'], kwargs))
        if failure == 'start':
            raise RuntimeError('start failed')
        # Reentrant request must fail before launching another node.
        with pytest.raises(ValueError):
            plan.execute(pid)
        return {'id': 'work-' + str(len(starts))}
    monkeypatch.setattr(runner.RUNNER, 'start', start)
    monkeypatch.setattr(runner.RUNNER, 'wait', lambda *a, **kw: {'status': 'failed' if failure == 'run' else 'completed'})
    row = plan.execute(pid, route=override)
    nodes = {n['node_id']: n for n in row['nodes']}
    assert row['status'] == ('done' if failure is None else 'failed')
    assert len(starts) == (2 if failure is None else 1)
    for _, kwargs in starts:
        assert kwargs["reserved_id"].startswith("run-")
        assert kwargs == dict(route_name=expected, cwd=str(repo), kind='work', verify_run=True,
                              reserved_id=kwargs["reserved_id"])
    if failure is None:
        assert [x[0] for x in starts] == ['test', 'second']
        assert all(n['status'] == 'done' and n['run_id'] for n in nodes.values())
    elif failure == 'budget':
        assert nodes['n1']['status'] == 'done' and nodes['n2']['status'] == 'failed'
    else:
        assert nodes['n1']['status'] == 'failed' and nodes['n2']['status'] == 'materialized'


def test_execute_async_concurrency_and_reconcile(executable, monkeypatch):
    import threading
    from sodus import runner, budget
    pid, _ = executable
    entered, release = threading.Event(), threading.Event()
    monkeypatch.setattr(budget, 'check', lambda **kw: dict(over=False, gated=False))
    def start(*args, **kwargs):
        entered.set()
        release.wait(10)
        raise RuntimeError('test stop')
    monkeypatch.setattr(runner.RUNNER, 'start', start)
    assert plan.execute(pid, wait=False)['status'] == 'executing'
    try:
        assert entered.wait(5)
        with pytest.raises(ValueError):
            plan.execute(pid, wait=False)
    finally:
        release.set()
    _await_plan_status(pid, 'failed')
    plan._update(pid, status='executing')
    assert plan.reconcile() == [pid]
    assert plan.get_plan(pid)['status'] == 'failed'
    assert plan.reconcile() == []


def test_replan_version_feedback(fake_planner):
    _, repo, calls, _ = fake_planner
    old = plan.create('goal', repo)
    before = plan.get_plan(old['id'])
    new = plan.replan(old['id'], 'reduce scope')
    assert new['status'] == 'planning'
    assert new['parent_id'] == old['id'] and new['version'] == 2
    assert new['feedback'] == 'reduce scope'
    assert calls[-1]['route'] == 'opus'
    assert 'reduce scope' in calls[-1]['prompt'] and 'Previous plan' in calls[-1]['prompt']
    assert _await_plan_status(new['id'], 'validated')['nodes']
    assert plan.get_plan(old['id']) == before
    with pytest.raises(ValueError):
        plan.replan(old['id'], '')


def test_v7_to_v8_preserves_nodes(valid):
    value, repo = valid
    pid = plan.import_plan(value, repo)
    with db.connect() as c:
        c.execute('ALTER TABLE plan_node DROP COLUMN run_id')
        c.execute('ALTER TABLE plan_execution DROP COLUMN feedback')
        c.execute("UPDATE meta SET value='7' WHERE key='schema_version'")
    for _ in range(2):
        db._SCHEMA_READY.clear()
        row = plan.get_plan(pid)
        assert row['nodes'][0]['run_id'] is None
        assert row['plan_json'] == value
        with db.connect() as c:
            assert c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == '13'


@pytest.mark.parametrize('action,extra,payload', [
    ('execute', ['--route', 'sol', '--no-wait'], {'route': 'sol'}),
    ('execute', ['--wait'], {'route': None}),
    ('replan', ['--feedback', 'smaller'], {'feedback': 'smaller'})])
def test_cli_execution_actions(monkeypatch, capsys, action, extra, payload):
    from sodus.cli import client
    calls = []
    monkeypatch.setattr(client, 'ensure_daemon', lambda: None)
    def call(method, path, body=None):
        calls.append((method, path, body))
        return dict(id='p', status='done')
    monkeypatch.setattr(client, 'call', call)
    assert main(['plan', action, 'p', *extra]) == 0
    assert calls == [('POST', '/plans/p/' + action, payload)]


@pytest.mark.parametrize("result,launches", [("red", 1), ("missing", 1), ("ok", 2), ("stale", 1)])
def test_verified_dependency_is_not_just_a_successful_process(valid, monkeypatch, result, launches):
    import hashlib
    from sodus import budget, runner, verify
    value, repo = valid
    child = copy.deepcopy(value["nodes"][0])
    child.update(id="consumer", deps=["n1"], verified_deps=["n1"])
    value["nodes"].append(child)
    pid = plan.import_plan(value, repo)
    plan._update(pid, status="approved", approved_by="human", approved_at=db.now())
    monkeypatch.setattr(budget, "check", lambda **kw: dict(over=False, gated=False))
    seen = []
    def start(tid, **kwargs):
        seen.append(tid)
        row = db.create_run(tid, "fake", str(repo))
        db.update_run(row["id"], status="completed")
        f = repo / "example"
        f.write_bytes(b"one")
        db.add_artifact(row["id"], tid, "file", str(f), hashlib.sha256(b"one").hexdigest(), "example")
        cmd = ["python", "-m", "pytest"] if result != "missing" else ["smoke"]
        ok = result != "red"
        verify.persist(row["id"], tid, "green" if ok else "red", dict(cmd=cmd, ok=ok, exit=int(not ok)))
        if result == "stale":
            f.write_bytes(b"two")
        return row
    monkeypatch.setattr(runner.RUNNER, "start", start)
    row = plan.execute(pid)
    assert len(seen) == launches
    assert row["status"] == ("done" if launches == 2 else "failed")
    if launches == 1:
        assert next(n for n in row["nodes"] if n["node_id"] == "consumer")["run_id"] is None


def test_verified_deps_must_be_dependencies(valid):
    value, repo = valid
    value["nodes"][0]["verified_deps"] = ["absent"]
    assert any(e["kind"] == "dependency" for e in plan.validate_plan(value, repo))


def test_plan_route_override_and_per_node_binding(executable,monkeypatch):
    from sodus import runner, budget
    pid,repo=executable
    seen=[]
    def start(tid,**kw):
        seen.append(kw["route_name"])
        return db.create_run(tid,"fake",str(repo),rid=kw.get("reserved_id",""))
    monkeypatch.setattr(runner.RUNNER,"start",start)
    monkeypatch.setattr(runner.RUNNER,"wait",lambda *a,**kw:dict(status="completed"))
    monkeypatch.setattr(budget,"check",lambda **kw:dict(over=False,gated=False))
    with pytest.raises(ValueError):
        plan.execute(pid,route="native-codex",node_routes={"typo":"dsh"})
    assert not seen and not db.list_tasks()
    schedule=plan.schedule(pid,route="native-codex",node_routes={"n2":"dsh"})
    assert not db.list_tasks()
    assert [(r["node_id"],r["route"]) for r in schedule["nodes"]]==[("n1","native-codex"),("n2","dsh")]
    result=plan.execute(pid,route="native-codex",node_routes={"n2":"dsh"})
    assert seen==["native-codex","dsh"] and result["status"]=="done"
    assert result["schedule"]["nodes"]==schedule["nodes"]


def test_route_override_never_loses_to_hint(executable,monkeypatch):
    from sodus import runner,budget
    pid,_=executable
    seen=[]
    def start(tid,**kw):
        seen.append(kw["route_name"])
        raise RuntimeError("probe only")
    monkeypatch.setattr(runner.RUNNER,"start",start)
    monkeypatch.setattr(budget,"check",lambda **kw:dict(over=False,gated=False))
    plan.execute(pid,route="native-codex")
    assert seen==["native-codex"]


def test_plan_resume_skips_finished_nodes_and_reuses_assignment(executable, monkeypatch):
    from sodus import budget,runner
    pid,repo=executable
    seen=[]
    def start(tid,**kw):
        seen.append(kw["route_name"])
        row=db.create_run(tid,"stub",str(repo),rid=kw["reserved_id"])
        db.update_run(row["id"],status="completed")
        return row
    monkeypatch.setattr(runner.RUNNER,"start",start)
    monkeypatch.setattr(budget,"check",lambda **kw:dict(over=False,gated=kw["route"]=="dsh"))
    first=plan.execute(pid,route="native-codex",node_routes={"n2":"dsh"})
    assert first["status"]=="failed" and seen==["native-codex"]
    db._SCHEMA_READY.clear()
    monkeypatch.setattr(budget,"check",lambda **kw:dict(over=False,gated=False))
    final=plan.resume(pid)
    assert final["status"]=="done" and seen==["native-codex","dsh"]
    assert len(db.list_runs())==2
    with pytest.raises(ValueError):
        plan.resume(pid)


@pytest.mark.parametrize("outcome", ["completed","running","failed","unknown","changed"])
def test_interrupted_plan_reconciles_receipt_before_any_repeat(executable,monkeypatch,outcome):
    from sodus import runner,budget
    pid,repo=executable
    monkeypatch.setattr(budget,"check",lambda **kw:dict(over=False,gated=False))
    with monkeypatch.context() as patch:
        patch.setattr(plan,"_execute_nodes",lambda *a:None)
        row=plan.execute(pid,route="dsh")
    first=next(n for n in row["nodes"] if n["node_id"]=="n1")
    rid="run-preexisting"
    if outcome!="unknown":
        run=db.create_run(first["task_id"],"dsh",str(repo),rid=rid)
        db.update_run(rid,status="completed" if outcome=="changed" else outcome)
    with db.connect() as c:
        c.execute("UPDATE plan_node SET run_id=?,status='running' WHERE plan_id=? AND node_id='n1'",(rid,pid))
    assert plan.reconcile()==[pid]
    assert len(db.list_runs())==(0 if outcome=="unknown" else 1)
    if outcome=="changed":
        db.revise_task(first["task_id"],dict(correction="new scope",request_id="revision",expected_revision=0))
    seen=[]
    def start(tid,**kw):
        seen.append(tid)
        record=db.create_run(tid,"dsh",str(repo),rid=kw["reserved_id"])
        db.update_run(record["id"],status="completed")
        return record
    monkeypatch.setattr(runner.RUNNER,"start",start)
    if outcome=="completed":
        assert plan.resume(pid)["status"]=="done"
        assert len(seen)==1 and first["task_id"] not in seen
    else:
        with pytest.raises(ValueError):
            plan.resume(pid)
        assert not seen


def test_plan_drift_requires_fresh_approval_before_any_dispatch(executable,monkeypatch):
    from sodus import runner
    pid,repo=executable
    monkeypatch.setattr(runner.RUNNER,"start",lambda *a,**kw:pytest.fail("dispatched"))
    with db.connect() as c:
        c.execute("UPDATE plan SET hash='modified' WHERE id=?",(pid,))
    with pytest.raises(ValueError,match="hash"):
        plan.execute(pid)
    assert not db.list_tasks()


def test_dependency_handoff_crosses_task_boundary_without_other_runs(executable, monkeypatch):
    import hashlib
    from sodus import runner,budget
    pid,repo=executable
    seen=[]
    def start(tid,**kw):
        seen.append(kw)
        r=db.create_run(tid,"stub",str(repo),rid=kw["reserved_id"])
        db.update_run(r["id"],status="completed")
        path=config.HOME/"runs"/r["id"]/"handoff.md"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"X"*4500+b"preserve-last-rule")
        db.add_handoff(tid,r["id"],str(path),hashlib.sha256(path.read_bytes()).hexdigest())
        other=db.create_run(tid,"other",str(repo))
        db.update_run(other["id"],status="completed")
        bad=path.parent.parent/other["id"]/"handoff.md"
        bad.parent.mkdir()
        bad.write_bytes(b"unrelated conclusion")
        db.add_handoff(tid,other["id"],str(bad),hashlib.sha256(bad.read_bytes()).hexdigest())
        return r
    monkeypatch.setattr(runner.RUNNER,"start",start)
    monkeypatch.setattr(budget,"check",lambda **kw:dict(over=False,gated=False))
    row=plan.execute(pid,route="codex",node_routes={"n2":"dsh"})
    assert row["status"]=="done" and len(seen)==2
    assert "preserve-last-rule" in seen[1]["note"]
    assert "unrelated conclusion" not in seen[1]["note"] and seen[0]["reserved_id"] in seen[1]["note"]


def test_resume_rejects_changed_provider_model(executable,monkeypatch):
    from sodus import budget,providers
    from dataclasses import replace
    pid,_=executable
    monkeypatch.setattr(budget,"check",lambda **kw:dict(over=True,gated=False))
    assert plan.execute(pid,route="codex")["status"]=="failed"
    providers.upsert(replace(providers.get("relay-openai"),model="another-model"))
    with pytest.raises(ValueError,match="dispatch_changed"):
        plan.resume(pid)
    assert not db.list_runs()


def test_mcp_plan_preview_can_read_but_never_approve(executable,monkeypatch,mcp_http):
    from sodus import mcp
    pid,_=executable
    monkeypatch.delenv("SODUS_ROLE",raising=False)
    monkeypatch.delenv("SODUS_DEPTH",raising=False)
    def call(**args):
        return mcp.call_tool("sodus_plan",{"plan_id":pid,**args})
    preview=call(action="schedule",route="codex",node_routes={"n2":"dsh"})
    assert not preview["isError"],preview
    data=json.loads(preview["content"][0]["text"])
    assert [x["harness"] for x in data["nodes"]]==["codex","dsh"]
    assert call(action="approve")["isError"]
    assert not db.list_tasks()
    monkeypatch.setenv("SODUS_ROLE","worker")
    for action in ("execute","resume"):
        result=call(action=action)
        assert result["isError"] and "recursion_denied" in str(result)
    assert not call()["isError"]
    assert not db.list_runs()
    monkeypatch.delenv("SODUS_ROLE")
    with monkeypatch.context() as patch:
        patch.setattr(plan,"_execute_nodes",lambda *args:None)
        result=call(action="execute",route="codex",node_routes={"n2":"dsh"})
    assert not result["isError"],result
    assert json.loads(result["content"][0]["text"])["status"]=="executing"
    assert call(action="execute")["isError"]
    assert plan.reconcile()==[pid]
    with monkeypatch.context() as patch:
        patch.setattr(plan,"_execute_nodes",lambda *args:None)
        result=call(action="resume")
    assert not result["isError"],result
    assert json.loads(result["content"][0]["text"])["status"]=="executing"


def test_mcp_plan_transfers_full_output_between_two_harness_processes(executable,monkeypatch,mcp_http,tmp_path):
    """Two offline vendor dialects, real workers, locks, database, HTTP and MCP."""
    from dataclasses import replace
    import sys
    import time
    from sodus import agents,mcp,task_context
    pid,repo=executable
    monkeypatch.delenv("SODUS_ROLE",raising=False)
    monkeypatch.delenv("SODUS_DEPTH",raising=False)
    monkeypatch.setattr(config,"load_secrets",lambda:{})
    homes={}
    workers={}
    for vendor in ("codex","claude"):
        home=tmp_path/vendor
        home.mkdir()
        homes[vendor]=dict(native=True,home=str(home))
        script=tmp_path/(vendor+".py")
        prelude=("import sys,json,os\ns=sys.stdin.read()\n"
                 "assert os.environ['SODUS_ROLE']=='worker'\n"
                 "assert 'ANTHROPIC_AUTH_TOKEN' not in os.environ and 'OPENAI_API_KEY' not in os.environ\n")
        if vendor=="codex":
            script.write_text(prelude+
                "assert os.environ['CODEX_HOME'].endswith('codex')\n"
                "print(json.dumps(dict(type='thread.started',thread_id='first')))\n"
                "print(json.dumps(dict(type='item.completed',item=dict(type='agent_message',"
                "text='a'*4600+'HANDOFF-END-7129'))))\n"
                "print(json.dumps(dict(type='turn.completed')))\n")
        else:
            script.write_text(prelude+
                "assert os.environ['CLAUDE_CONFIG_DIR'].endswith('claude')\n"
                "assert 'HANDOFF-END-7129' in s and 'n1 / task-' in s\n"
                "print(json.dumps(dict(type='system',subtype='init',session_id='second')))\n"
                "print(json.dumps(dict(type='result',result='received complete payload')))\n")
        workers["native-"+vendor]=(sys.executable,"-B","-X","utf8",str(script))
    config.config_path().write_text(json.dumps({"harnesses":homes,
        "routing":{"allowed_providers":list(workers)}}))
    get=agents.get
    def offline(name):
        spec=get(name)
        if name in workers:
            return replace(spec,command=workers[name])
        return spec
    monkeypatch.setattr(agents,"get",offline)
    result=mcp.call_tool("sodus_plan",dict(plan_id=pid,action="execute",route="native-codex",
                                          node_routes={"n2":"native-claude"}))
    assert not result["isError"],result
    deadline=time.monotonic()+20
    while time.monotonic()<deadline:
        row=plan.get_plan(pid)
        if row["status"]!="executing":
            break
        time.sleep(.05)
    assert row["status"]=="done",row.get("errors_json")
    nodes={n["node_id"]:n for n in row["nodes"]}
    views=[task_context.read(nodes[key]["task_id"]) for key in ("n1","n2")]
    assert [v["run"]["route"] for v in views]==["native-codex","native-claude"]
    assert views[0]["handoff"]["truncated"] and "received complete payload" in views[1]["handoff"]["text"]
    assert all(v["delivery"]=="unverified" for v in views)
    assert not db.write_holder(str(repo)) and db.count_runs()==2


def test_plan_review_follows_operator_routing_not_a_literal(fake_planner,monkeypatch):
    _, repo, calls, outputs = fake_planner
    selected={"routing":{"planner":"native-codex"}}
    monkeypatch.setattr(config,"load_config",lambda:selected)
    pid=plan.create("goal",repo)["id"]
    outputs[0]=json.dumps({"verdict":"approve","findings":[]})
    for explicit,configured,expected in [
        (None,None,"native-codex"), (None,"custom-a","custom-a"), ("custom-b","custom-a","custom-b")
    ]:
        if configured: selected["routing"]["plan_review"]=configured
        if explicit:
            plan.review(pid, route=explicit)
        else:
            plan.review(pid)
        row=_await_plan_status(pid,"reviewed")
        assert calls[-1]["route"]==expected
        assert row["review_json"]["review_route"]==expected
    selected["routing"]["plan_review"]="auto"
    with pytest.raises(ValueError):
        plan.review(pid)
    assert plan.get_plan(pid)["status"]=="reviewed"


def test_review_start_failure_never_leaves_old_approval_or_hung_state(fake_planner,monkeypatch):
    _,repo,calls,outputs=fake_planner
    pid=plan.create("goal",repo)["id"]
    outputs[0]=json.dumps(dict(verdict="approve", findings=[]))
    plan.review(pid)
    _await_plan_status(pid,"reviewed")
    def fail(*args,**kwargs):
        raise RuntimeError("no available provider")
    monkeypatch.setattr(plan,"_start_planner_run",fail)
    with pytest.raises((ValueError,RuntimeError),match="no available provider"):
        plan.review(pid)
    current=plan.get_plan(pid)
    assert current["status"]=="review_failed" and not current.get("review_json")
    with pytest.raises(ValueError):
        plan.approve(pid,"human")



def _snapshot_plan(valid, monkeypatch):
    import hashlib
    from sodus import budget
    value, repo = valid
    monkeypatch.setattr(budget, "check", lambda **kw: dict(over=False, gated=False))
    config.ensure_dirs()
    config.config_path().write_text(json.dumps({"harnesses":{"codex":{"native":True}}}))
    (repo / "read.txt").write_bytes(b"known")
    (repo / "unrelated").write_bytes(b"private")
    first = value["nodes"][0]
    first.update(route_hint="native-codex", file_scope=["read.txt"],
                 readonly_inputs={"read.txt":hashlib.sha256(b"known").hexdigest()})
    value["nodes"].append(dict(first, id="n2"))
    dependent = dict(first, id="n3", deps=["n1","n2"])
    del dependent["readonly_inputs"]
    value["nodes"].append(dependent)
    value["parallel_reads"] = 2
    return value, repo


def test_snapshot_wave_isolated_parallel_then_single_writer(valid, monkeypatch):
    import threading
    from sodus import runner
    value, repo = _snapshot_plan(valid, monkeypatch)
    pid = plan.import_plan(value, repo)
    plan._update(pid,status="approved",approved_by="human")
    barrier = threading.Barrier(2)
    reads, writes = [], []
    def start(tid, **kw):
        target = Path(kw["cwd"])
        if kw.get("readonly"):
            reads.append(target)
            assert target != repo and not (target/"unrelated").exists()
            assert (target/"read.txt").read_bytes() == b"known"
            assert kw["verify_run"] is False and kw["queue"] is True
            barrier.wait(timeout=5)
        else:
            assert len(reads)==2 and target == repo
            writes.append(target)
        return db.create_run(tid,"stub",str(target),rid=kw["reserved_id"])
    monkeypatch.setattr(runner.RUNNER,"start",start)
    monkeypatch.setattr(runner.RUNNER,"wait",lambda *a,**kw:dict(status="completed"))
    result=plan.execute(pid)
    assert result["status"]=="done",result.get("errors_json")
    assert len(set(reads))==2 and writes==[repo]
    assert not any(p.exists() for p in reads)
    assert (repo/"read.txt").read_bytes()==b"known"


def test_snapshot_refuses_unprotected_harness_or_changed_file(valid, monkeypatch):
    value, repo=_snapshot_plan(valid,monkeypatch)
    pid=plan.import_plan(value,repo)
    with pytest.raises(ValueError,match="read-only"):
        plan.schedule(pid,route="dsh")
    (repo/"read.txt").write_bytes(b"changed")
    with pytest.raises(ValueError,match="snapshot"):
        plan.schedule(pid)
    assert not db.list_tasks()


def test_snapshot_mutation_blocks_downstream(valid, monkeypatch):
    from sodus import runner
    value, repo=_snapshot_plan(valid,monkeypatch)
    pid=plan.import_plan(value,repo)
    plan._update(pid,status="approved",approved_by="human")
    launched=[]
    def start(tid, **kw):
        launched.append(tid)
        assert kw["readonly"]
        target=Path(kw["cwd"])
        (target/"changed").write_bytes(b"unexpected")
        return db.create_run(tid,"stub",str(target),rid=kw["reserved_id"])
    monkeypatch.setattr(runner.RUNNER,"start",start)
    monkeypatch.setattr(runner.RUNNER,"wait",lambda *a,**kw:dict(status="completed"))
    row=plan.execute(pid)
    assert row["status"]=="failed" and len(launched)==2
    assert "snapshot" in row["errors_json"] and not (repo/"changed").exists()
    assert not next(n for n in row["nodes"] if n["node_id"]=="n3")["run_id"]
    with pytest.raises(ValueError,match="unresolved"):
        plan.resume(pid)


def test_snapshot_cancel_does_not_start_successors_or_lose_slots(valid,monkeypatch):
    import threading
    from sodus import runner
    value,repo=_snapshot_plan(valid,monkeypatch)
    pid=plan.import_plan(value,repo)
    plan._update(pid,status="approved",approved_by="human")
    launched,stops=[],set()
    event=threading.Event()
    def start(tid,**kw):
        launched.append(tid)
        assert kw["readonly"]
        r=db.create_run(tid,"stub",str(kw["cwd"]),rid=kw["reserved_id"])
        if len(launched)==2:
            event.set()
        return r
    def wait(rid,**kw):
        event.wait(3)
        return dict(status="failed" if rid in stops else "running")
    monkeypatch.setattr(runner.RUNNER,"start",start)
    monkeypatch.setattr(runner.RUNNER,"wait",wait)
    monkeypatch.setattr(runner.RUNNER,"stop",lambda rid:stops.add(rid))
    plan.execute(pid,wait=False)
    assert event.wait(5)
    plan.cancel(pid)
    import time
    end=time.monotonic()+8
    while plan.get_plan(pid)["status"] not in ("failed","cancelled") and time.monotonic()<end:
        time.sleep(.025)
    assert plan.get_plan(pid)["status"]=="cancelled" and len(launched)==2 and len(stops)==2


def test_restart_resolves_lost_review_and_preserves_cancellation(valid):
    value, repo = valid
    review = plan.import_plan(value, repo)
    plan._update(review, status="reviewing")
    stopping = plan.import_plan(value, repo)
    plan._update(stopping, status="cancelling")
    assert set(plan.reconcile()) == {review, stopping}
    assert plan.get_plan(review)["status"] == "review_failed"
    assert plan.get_plan(stopping)["status"] == "cancelled"
    assert not plan.reconcile()
    with pytest.raises(ValueError):
        plan.approve(review, "human")


def test_late_review_cannot_revive_cancelled_plan(valid, monkeypatch):
    value, repo = valid
    pid = plan.import_plan(value, repo)
    plan._update(pid, status="reviewing")
    with db.connect() as c:
        c.execute("UPDATE plan_execution SET review_run_id='stale' WHERE plan_id=?", (pid,))
    monkeypatch.setattr(plan, "_wait_run", lambda *a, **kw: None)
    monkeypatch.setattr(plan, "_extract_json", lambda rid: {"verdict":"approve","findings":[]})
    assert plan.cancel(pid)["status"] == "cancelled"
    plan._finish_review(pid, "stale", "left")
    assert plan.get_plan(pid)["status"] == "cancelled"
    assert not plan.get_plan(pid)["review_json"]
    with pytest.raises(ValueError):
        plan.approve(pid, "human")


@pytest.fixture
def bounded_plan(valid, monkeypatch, tmp_path):
    """Real offline worker, no model credentials, two dependent nodes."""
    from dataclasses import replace
    import sys
    from sodus import agents, runner

    value, repo = valid
    second = copy.deepcopy(value["nodes"][0])
    second.update(id="n2", title="second", deps=["n1"])
    value["nodes"].append(second)
    for n in value["nodes"]:
        n["route_hint"] = "native-codex"
    script = tmp_path / "offline.py"
    script.write_text(
        "import json,sys,time,pathlib\n"
        "if '--version' in sys.argv: print('offline 1'); sys.exit(0)\n"
        "s=sys.stdin.read()\n"
        "with open('marks','a') as f: f.write('2' if 'n1 / task-' in s else '1')\n"
        "if pathlib.Path('hang').exists(): time.sleep(12)\n"
        "print(json.dumps(dict(type='thread.started',thread_id='offline')))\n"
        "print(json.dumps(dict(type='item.completed',item=dict(type='agent_message',text='OK'))))\n"
        "print(json.dumps(dict(type='turn.completed')))\n")
    get = agents.get
    def offline(name):
        if name == "native-codex":
            return replace(get(name), command=(sys.executable, "-I", "-B", str(script)))
        return get(name)
    monkeypatch.setattr(agents, "get", offline)
    monkeypatch.setattr(config, "load_secrets", lambda *a: {})
    monkeypatch.setattr(runner, "RUNNER", runner.Runner())
    monkeypatch.delenv("SODUS_ROLE", raising=False)
    monkeypatch.delenv("SODUS_DEPTH", raising=False)
    home = tmp_path / "codex"
    home.mkdir()
    config.ensure_dirs()
    def configure(level=3, billing="local"):
        config.config_path().write_text(json.dumps(dict(
            harnesses={"codex":dict(native=True, home=str(home))},
            routing={"billing":{"native-codex":billing}},
            automation=dict(level=level, roots=[str(repo)], routes=["native-codex"], billing=[billing]))))
    def create(**limits):
        value["run_limits"] = dict({"max_runs":2, "seconds":180, "idle_seconds":60,
                                    "resume_on_restart":True}, **limits)
        pid = plan.import_plan(value, repo)
        plan._update(pid, status="approved", approved_by="human", approved_at=db.now())
        return pid
    configure()
    return create, configure, repo


def test_goal_budget_does_not_reset_and_acks_expire(bounded_plan, monkeypatch, mcp_http):
    from sodus import plan_goal, mcp
    create, configure, repo = bounded_plan
    pid = create(max_runs=1)
    run = plan.execute(pid)
    assert run["status"] == "failed" and "run limit" in run["errors_json"]
    assert run["progress"]["completed"] == run["progress"]["started"] == 1
    assert (repo/"marks").read_text() == "1"
    first, = plan_goal.inbox()
    assert first["priority"] == "decision" and pid in first["inspect"]
    other = json.loads(mcp.call_tool("sodus_plan", {"action":"inbox"})["content"][0]["text"])
    assert other["items"] == [first]
    with pytest.raises(ValueError, match="run limit"):
        plan.resume(pid)
    assert (repo/"marks").read_text() == "1"
    assert plan_goal.inbox() == [first]
    assert plan_goal.inbox(first["id"]) == []
    assert not plan_goal.inbox()
    with db.connect() as c:
        plan_goal.signal(c, pid, "failed")
    newer, = plan_goal.inbox()
    assert newer["id"] != first["id"]
    assert plan_goal.inbox(first["id"]) == [newer]
    later = db.now()+8*86400
    monkeypatch.setattr(db, "now", lambda: later)
    assert not plan_goal.inbox()
    with pytest.raises(ValueError, match="deadline"):
        plan.resume(pid)


def test_goal_pause_at_boundary_and_recover_only_proven_work(bounded_plan, monkeypatch):
    from sodus import plan_goal
    create, configure, repo = bounded_plan
    pid = create()
    original = plan._execute_one
    def boundary(*args):
        original(*args)
        plan.pause(pid)
    with monkeypatch.context() as patch:
        patch.setattr(plan, "_execute_one", boundary)
        current = plan.execute(pid)
    assert current["status"] == "paused" and current["progress"]["completed"] == 1
    assert (repo / "marks").read_text() == "1"
    configure(level=2)
    with pytest.raises(ValueError, match="L3"):
        plan.resume(pid)
    configure()
    # Simulate the daemon disappearing after the user resumed, before claiming n2.
    with monkeypatch.context() as patch:
        patch.setattr(plan, "_execute_nodes", lambda *args: None)
        plan.resume(pid)
    assert not plan_goal.inbox()
    interrupted = plan.reconcile()
    assert interrupted == [pid]
    assert plan_goal.inbox()[0]["priority"] == "decision"
    plan.restart_goals(interrupted)
    final = _await_plan_status(pid, "done")
    assert (repo / "marks").read_text() == "12"
    assert final["progress"]["started"] == 2
    assert final["schedule"]["bounds"] == current["schedule"]["bounds"]
    notice, = plan_goal.inbox()
    assert notice["state"] == "done"
    assert not plan_goal.inbox(notice["id"])
    assert not plan.reconcile()
    assert db.count_runs() == 2


def test_goal_no_unpriced_or_paid_fallback_and_no_activity_loop(bounded_plan):
    create, configure, repo = bounded_plan
    for source in ("api", "unknown", "subscription"):
        configure(billing=source)
        with pytest.raises(ValueError):
            plan.execute(create())
    assert not (repo/"marks").exists()
    configure()
    (repo/"hang").touch()
    result = plan.execute(create(idle_seconds=2))
    assert result["status"] == "failed" and "idle limit" in result["errors_json"]
    assert (repo/"marks").read_text() == "1" and not db.write_holder(repo)
    assert result["progress"]["waiting"] == {"n2":["n1"]}
    with pytest.raises(ValueError, match="unresolved"):
        plan.resume(result["id"])
    assert db.count_runs() == 1
