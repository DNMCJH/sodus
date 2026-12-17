import json
import os
import subprocess
from pathlib import Path
import urllib.request
import urllib.error
import pytest
from sodus import config, handoff, mcp, db
from sodus.cli import build_parser


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / 'project'
    root.mkdir()
    monkeypatch.chdir(root)
    monkeypatch.setattr(config, 'HOME', tmp_path / 'home')
    monkeypatch.setattr(handoff, 'daemon_info', lambda: {'version': config.VERSION, 'pid': 123})
    subprocess.run(['git', 'init', str(root)], check=True, capture_output=True)
    subprocess.run(['git', '-c', 'user.name=test', '-c', 'user.email=test@example.org',
                    'commit', '--allow-empty', '-m', 'initial'], check=True, capture_output=True)
    return root


def test_init_show_append_and_force(project):
    child = project / 'child'
    child.mkdir()
    data = handoff.init(child)
    assert Path(data['project_root']) == project
    assert len(data['content'].splitlines()) <= 200
    assert all('## ' + s in data['content'] for s in handoff.SECTIONS)
    with pytest.raises(ValueError):
        handoff.init()
    data = handoff.append('完成测试', '下一步')
    assert '完成测试' in data['content'].split('## 下一步')[1].split('## 最近变更')[0]
    assert data['snapshot_at']
    with pytest.raises(ValueError):
        handoff.append('x', 'unknown')
    assert '完成测试' not in handoff.init(force=True)['content']


def test_sync_preserves_human_and_check_failures(project, monkeypatch):
    handoff.init()
    handoff.append('人工内容')
    before = handoff.show()['content']
    after = handoff.sync()['content']
    assert before.split(handoff.START)[0] == after.split(handoff.START)[0]
    assert before.split(handoff.END)[1] == after.split(handoff.END)[1]
    assert handoff.check()['ok']
    assert handoff.sync()['content'] == after
    subprocess.run(['git', '-c', 'user.name=test', '-c', 'user.email=test@example.org',
                    'commit', '--allow-empty', '-m', 'drift'], check=True, capture_output=True)
    result = handoff.check()
    assert result['ok'] and 'head_mismatch' in result['warnings']
    path = project / 'HANDOFF.md'
    text = path.read_text(encoding='utf-8').replace('- `.`', '- `missing.txt`')
    text = text.replace(handoff.show()['snapshot_at'], '2000-01-01T00:00:00+00:00')
    path.write_text(text, encoding='utf-8')
    errors = handoff.check()['errors']
    assert 'snapshot_expired' in errors and 'path_missing: missing.txt' in errors
    monkeypatch.setattr(handoff, 'daemon_info', lambda: {'version': 'different'})
    assert 'daemon_version_mismatch' in handoff.check()['errors']


@pytest.mark.parametrize('heading', ['关键路径与真实状态', '4. 关键路径（项目相对路径）', '关键路径'])
def test_path_check_handles_mixed_content(project, heading):
    handoff.init()
    handoff.sync()
    path = project / 'HANDOFF.md'
    content = path.read_text(encoding='utf-8').replace('## 关键路径', f'''## {heading}
- `experiments/missing.json` and [spec](docs/a%20b.md#part)
- [valid](HANDOFF.md#intro), [site](https://example.org/guide), [anchor](#intro)
- `n=20`, `0.5352`, `org/model`, `python -m pytest`
```text
`sample.py`
```
## Other
- `outside.py`
''')
    path.write_text(content, encoding='utf-8')
    assert set(handoff.check()['errors']) == {
        'path_missing: experiments/missing.json', 'path_missing: docs/a b.md',
    }
    for rel in ('experiments/missing.json', 'docs/a b.md'):
        (project / rel).parent.mkdir(exist_ok=True)
        (project / rel).touch()
    assert handoff.check()['ok']


def test_mixed_section_distinguishes_file_mentions_from_path_declarations():
    text = '''## 4. 关键路径与真实状态
实验说明使用 `anatomy.json` 和 `org/model`，结果在 `experiments/scores.json`。
- `missing.md` 是明确列出的文件
- [配置](config.toml)
## 关键路径
入口是 `start.py`。
'''
    assert list(handoff._key_paths(text)) == ['experiments/scores.json', 'missing.md', 'config.toml', 'start.py']


def test_path_check_covers_legacy_bare_paths_and_multiple_sections(project):
    handoff.init()
    handoff.sync()
    path = project / 'HANDOFF.md'
    content = path.read_text(encoding='utf-8').replace('## 关键路径', '## 关键路径\n- `missing_dir`')
    content += '\n## 5. 关键路径与真实状态\n- `more.md`\n'
    path.write_text(content, encoding='utf-8')
    assert set(handoff.check()['errors']) == {'path_missing: missing_dir', 'path_missing: more.md'}


def test_committing_the_synced_console_is_not_drift(project):
    handoff.init()
    handoff.append('人工内容')
    handoff.sync()
    subprocess.run(['git', '-c', 'user.name=test', '-c', 'user.email=test@example.org',
                    'add', 'HANDOFF.md'], check=True, capture_output=True)
    subprocess.run(['git', '-c', 'user.name=test', '-c', 'user.email=test@example.org',
                    'commit', '-m', 'handoff'], check=True, capture_output=True)
    result = handoff.check()
    assert result['ok']
    assert 'head_mismatch' not in result['warnings']
    # A real code change after the snapshot is still drift.
    (project / 'code.txt').write_text('x', encoding='utf-8')
    subprocess.run(['git', '-c', 'user.name=test', '-c', 'user.email=test@example.org',
                    'add', 'code.txt'], check=True, capture_output=True)
    subprocess.run(['git', '-c', 'user.name=test', '-c', 'user.email=test@example.org',
                    'commit', '-m', 'code'], check=True, capture_output=True)
    assert 'head_mismatch' in handoff.check()['warnings']


def test_config_fallback_and_missing(project, monkeypatch):
    monkeypatch.setattr(config, 'load_config', lambda: {'handoff': {'path': 'docs/console.md'}})
    assert not handoff.show()['exists']
    assert not handoff.check()['ok']
    assert handoff.init()['path'] == str(project / 'docs' / 'console.md')
    plain = project.parent / 'plain'
    plain.mkdir()
    assert handoff.project_root(plain) == plain


def test_list_existing_db_and_unavailable(project, monkeypatch):
    handoff.init()
    assert len(handoff.list_projects()) == 1
    assert not config.HOME.exists()
    other = project.parent / 'other'
    other.mkdir()
    with db.connect() as conn:
        conn.execute('INSERT INTO run(id,workspace_id,agent,task_id,cwd,status,started_at) VALUES (?,?,?,?,?,?,?)',
                     ('t-handoff', config.workspace_id(), 'other', '', str(other), 'open', 1))
    result = handoff.list_projects()
    assert {r['project_root'] for r in result} == {str(project), str(other)}
    assert all('content' not in r for r in result)


@pytest.mark.parametrize('argv', [['init'], ['show', '--json'], ['append', 'hello'], ['sync'], ['check', '--json'], ['list', '--json']])
def test_cli(project, argv, capsys):
    if argv[0] != 'init':
        handoff.init()
        handoff.sync()
    args = build_parser().parse_args(['handoff', *argv])
    assert args.needs_daemon is False
    assert args.func(args) == 0
    assert capsys.readouterr().out


def test_http_mcp_readonly_auth_and_boundary(project, mcp_http):
    from sodus.cli import client
    handoff.init()
    handoff.sync()
    path = project / 'HANDOFF.md'
    before = path.read_bytes()
    base = client.BASE
    def request(route, token=True, method='GET'):
        req = urllib.request.Request(base + route, method=method)
        if token:
            req.add_header('Authorization', 'Bearer ' + config.token())
        return urllib.request.urlopen(req)
    for route in ('/handoff', '/handoffs', '/handoff/check'):
        with pytest.raises(urllib.error.HTTPError) as error:
            request(route, False)
        assert error.value.code == 401
        with request(route) as response:
            assert response.status == 200
    outside = project.parent / 'outside'
    outside.mkdir()
    from urllib.parse import urlencode
    with pytest.raises(urllib.error.HTTPError) as error:
        request('/handoff?' + urlencode({'cwd': str(outside)}))
    assert error.value.code == 403
    with pytest.raises(urllib.error.HTTPError):
        request('/handoff', method='POST')
    names = {t['name'] for t in mcp.TOOLS}
    for action in ('show', 'list', 'check'):
        name = 'sodus_handoff_' + action
        assert name in names
        result = mcp.call_tool(name, {})
        assert not result['isError']
        assert mcp.call_tool(name, {'write': True})['isError']
    assert mcp.call_tool('sodus_handoff_show', {'cwd': str(outside)})['isError']
    assert path.read_bytes() == before


def test_atomic_failure_leaves_original(project, monkeypatch):
    handoff.init()
    path = project / 'HANDOFF.md'
    before = path.read_bytes()
    def fail(*args):
        raise OSError('replace failed')
    monkeypatch.setattr(handoff.os, 'replace', fail)
    with pytest.raises(OSError):
        handoff.append('lost')
    assert path.read_bytes() == before
    assert not list(project.glob('.handoff-*'))


def test_sync_crlf_and_bad_markers(project):
    data = handoff.init()
    path = Path(data['path'])
    path.write_bytes(data['content'].replace('\n', '\r\n').encode('utf-8'))
    before = path.read_bytes()
    handoff.sync()
    after = path.read_bytes()
    assert before.split(handoff.START.encode())[0] == after.split(handoff.START.encode())[0]
    assert before.split(handoff.END.encode())[1] == after.split(handoff.END.encode())[1]
    assert handoff.check()['ok']
    path.write_text(handoff.START + handoff.START + handoff.END, encoding='utf-8')
    before = path.read_bytes()
    with pytest.raises(ValueError):
        handoff.sync()
    assert path.read_bytes() == before


def test_remote_relative_escape_rejected(project, monkeypatch):
    outside = project.parent / 'secret.md'
    outside.write_text('secret', encoding='utf-8')
    monkeypatch.setattr(config, 'load_config', lambda: {'handoff': {'path': '../secret.md'}})
    with pytest.raises(ValueError, match='escapes'):
        handoff.show(remote=True)
    listed = handoff.list_projects(remote=True)
    assert listed[0]['status'] == 'unreadable'
    assert 'content' not in listed[0]
    monkeypatch.setattr(config, 'load_config', lambda: {'handoff': {'path': str(outside)}})
    assert handoff.show(remote=True)['content'] == 'secret'


def test_mcp_auth_failure_uses_only_get(project, monkeypatch):
    calls = []
    def denied(method, path, body=None, **kwargs):
        calls.append((method, path))
        raise RuntimeError('HTTP 401: unauthorized')
    monkeypatch.setattr(mcp.client, 'call', denied)
    for action in ('show', 'list', 'check'):
        result = mcp.call_tool('sodus_handoff_' + action, {})
        assert result['isError']
        assert '401' in result['content'][0]['text']
    assert all(method == 'GET' for method, _ in calls)


@pytest.mark.parametrize('heading', [True, False])
def test_sync_migrates_manual_console(project, heading, capsys, monkeypatch):
    data = handoff.init()
    text = data['content'].replace(handoff.START + '\n' + handoff.END + '\n', '')
    if not heading:
        text = text.replace('## 实时状态', '## 人工状态')
    path = Path(data['path'])
    original = text.replace('\n', '\r\n').encode('utf-8')
    path.write_bytes(original)
    with monkeypatch.context() as unavailable:
        unavailable.setattr(handoff, 'daemon_info', lambda: {'version': None})
        result = handoff.check()
    assert result['ok'] and any(w.startswith('auto_block_missing') for w in result['warnings'])
    assert 'daemon_unavailable' not in result['errors']
    handoff.sync()
    after = path.read_bytes()
    assert b'\n' not in after.replace(b'\r\n', b'')
    start, end = after.index(handoff.START.encode()), after.index(handoff.END.encode()) + len(handoff.END) + 2
    assert after[:start] + after[end:] == original
    assert next(project.glob('HANDOFF.md.bak-*')).read_bytes() == original
    assert handoff.check()['ok']
    assert ('appended' in capsys.readouterr().err) == (not heading)
    handoff.sync()
    assert len(list(project.glob('HANDOFF.md.bak-*'))) == 1


@pytest.mark.parametrize('markers', [handoff.START, handoff.END, handoff.END + handoff.START, handoff.START * 2 + handoff.END])
def test_sync_rejects_partial_or_invalid_markers(project, markers):
    path = project / 'HANDOFF.md'
    path.write_text(markers, encoding='utf-8')
    before = path.read_bytes()
    with pytest.raises(ValueError, match='ordered auto marker'):
        handoff.sync()
    assert path.read_bytes() == before
    assert 'auto_markers_invalid' in handoff.check()['errors']


def test_migration_replace_failure_preserves_original(project, monkeypatch):
    path = project / 'HANDOFF.md'
    path.write_bytes(b'## manual\r\nkeep me\r\n')
    original = path.read_bytes()
    def fail(*args):
        raise OSError('replace failed')
    monkeypatch.setattr(handoff.os, 'replace', fail)
    with pytest.raises(OSError):
        handoff.sync()
    assert path.read_bytes() == original
    assert next(project.glob('HANDOFF.md.bak-*')).read_bytes() == original
    assert not list(project.glob('.handoff-*'))


def test_check_cli_warning_is_success(project, capsys):
    handoff.init()
    handoff.sync()
    subprocess.run(['git', '-c', 'user.name=test', '-c', 'user.email=test@example.org',
                    'commit', '--allow-empty', '-m', 'drift'], check=True, capture_output=True)
    args = build_parser().parse_args(['handoff', 'check', '--json'])
    assert args.func(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['errors'] == [] and result['warnings'] == ['head_mismatch']


def test_relative_cwd_rows_never_leak_into_sync_or_known_roots(project):
    handoff.init()
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO run(id,workspace_id,agent,task_id,cwd,status,started_at) VALUES (?,?,?,?,?,?,?)",
            ('run-rel-dot', config.workspace_id(), 'codex', 'task-leak', '.', 'completed', 100),
        )
        conn.execute(
            "INSERT INTO run(id,workspace_id,agent,task_id,cwd,status,started_at) VALUES (?,?,?,?,?,?,?)",
            ('run-rel-sub', config.workspace_id(), 'codex', 'task-leak2', 'sub/dir', 'completed', 101),
        )
    assert handoff.known_roots() == [project]
    synced = handoff.sync()['content']
    auto = synced.partition(handoff.START)[2].partition(handoff.END)[0]
    block = json.loads(auto.split('```json', 1)[1].split('```', 1)[0])
    assert block['recent_runs_count'] == 0
    assert block['schema_version'] == handoff.SCHEMA_VERSION
    assert 'task-leak' not in synced


def test_decision_inbox_draft_close_defer_and_cross_project_mcp(project, mcp_http, capsys):
    handoff.init()
    other = project.parent / 'other_proj'
    other.mkdir()
    handoff.init(other)
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO run(id,workspace_id,agent,task_id,cwd,status,started_at) VALUES (?,?,?,?,?,?,?)",
            ('run-other', config.workspace_id(), 'codex', 't-other', str(other), 'completed', 100),
        )

    d1 = handoff.decide_draft(
        '采用路线 C 投稿 ICME？',
        why='方向取舍需要你拍板',
        background='论文一已有 17 项实验',
        options=['A. 全力写论文一', 'C. 论文一 + 1周 pilot'],
        recommend='C',
        wait_cost='推迟一周错过截稿',
    )
    assert d1['id'] == 'D-001'
    d2 = handoff.decide_draft('是否加 GPU 预算？', cwd=other)
    assert d2['id'] == 'D-001'

    all_open = handoff.list_decisions(all_projects=True, status='open')
    assert all_open['count'] == 2
    assert {item['project'] for item in all_open['decisions']} == {project.name, other.name}

    mcp_res = mcp.call_tool('sodus_handoff_decisions', {'all': True})
    assert not mcp_res['isError']
    mcp_payload = json.loads(mcp_res['content'][0]['text'])
    assert mcp_payload['count'] == 2

    deferred = handoff.decide_close('D-001', decision='等下周再看', status='deferred', cwd=other)
    assert deferred['status'] == 'deferred'
    closed = handoff.decide_close('D-001', decision='定为 C', reason='时间充裕', unnecessary=True)
    assert closed['status'] == 'decided' and closed['unnecessary'] is True

    assert handoff.list_decisions(all_projects=True, status='open')['count'] == 0
    assert handoff.list_decisions(all_projects=True, status='deferred')['count'] == 1
    content = handoff.show()['content']
    assert '### D-001' not in content
    assert '| D-001 |' in content and '[unnecessary]' in content
    d3 = handoff.decide_draft('下一步要不要发 0.9.1？')
    assert d3['id'] == 'D-002'

    args = build_parser().parse_args(['handoff', 'decisions', '--all', '--json'])
    assert args.needs_daemon is False
    assert args.func(args) == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out['count'] == 1 and cli_out['decisions'][0]['id'] == 'D-002'


def test_decision_parser_handles_sample_and_numbered_headings(project):
    path = project / 'HANDOFF.md'
    path.write_text(
        '---\nsnapshot_at: "2026-11-23T00:00:00+00:00"\n---\n\n'
        '## 2. 决策记录（已定，别重复问）\n\n'
        '| 日期 | 决定 | 依据 |\n|---|---|---|\n| 2026-11-22 | 旧决定 | 样板 |\n\n'
        '## 4. 未决 / 待你拍板\n\n'
        '### D-003 局部片段会不会碰师兄工作？\n'
        '- **为什么轮到你**：边界问题\n'
        '- **状态**：降级，暂缓\n',
        encoding='utf-8',
    )
    items = handoff.parse_decisions(path.read_text(encoding='utf-8'))
    assert len(items) == 1 and items[0]['id'] == 'D-003' and items[0]['status'] == 'deferred'
    drafted = handoff.decide_draft('是否先跑 pilot？')
    assert drafted['id'] == 'D-004'
    handoff.decide_close('D-004', decision='先跑 1 周', reason='控风险')
    text = path.read_text(encoding='utf-8')
    assert '**D-004**' in text and '### D-004' not in text


def test_concurrent_decide_draft_allocates_unique_ids(project):
    from concurrent.futures import ThreadPoolExecutor

    handoff.init()
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda i: handoff.decide_draft(f'并发决策 {i}'), range(6)))
    ids = [r['id'] for r in results]
    assert len(set(ids)) == 6
    assert sorted(ids) == [f'D-{i:03d}' for i in range(1, 7)]


def test_projects_registry_scopes_decisions_and_cli_register(project, capsys):
    handoff.init()
    handoff.decide_draft('注册项目里的决策')
    other = project.parent / 'unregistered'
    other.mkdir()
    handoff.init(other)
    handoff.decide_draft('未注册项目里的决策', cwd=other)
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO run(id,workspace_id,agent,task_id,cwd,status,started_at) VALUES (?,?,?,?,?,?,?)",
            ('run-unreg', config.workspace_id(), 'codex', 't-u', str(other), 'completed', 100),
        )

    # Without projects.json, both projects are scanned.
    assert handoff.list_decisions(all_projects=True)['count'] == 2

    # Register only `project` via CLI: decision aggregation now scopes to registered projects.
    args = build_parser().parse_args(['handoff', 'register', str(project), '--json'])
    assert args.needs_daemon is False
    assert args.func(args) == 0
    reg_out = json.loads(capsys.readouterr().out)
    assert reg_out['total'] == 1

    scoped = handoff.list_decisions(all_projects=True)
    assert scoped['count'] == 1
    assert scoped['decisions'][0]['project'] == project.name

    # Unregister falls back to DB-discovered roots again.
    args = build_parser().parse_args(['handoff', 'unregister', str(project), '--json'])
    assert args.func(args) == 0
    assert handoff.list_decisions(all_projects=True)['count'] == 2


def test_sync_uses_the_same_work_attribution_without_granting_extra_access(project):
    from sodus import project_context

    handoff.init()
    extra = project.parent / "notes"
    scratch = project.parent / "sandbox"
    for root in (extra, scratch):
        root.mkdir()
    handoff.register_project(project, name="app", extra_roots=[extra])
    first = db.create_task("one")["id"]
    second = db.create_task("two")["id"]
    for root, tid in [(project, first), (extra, first), (scratch, second)]:
        row = db.create_run(tid, "codex", str(root))
        db.update_run(row["id"], status="completed")
    project_context.link(second, "app")
    excluded = db.create_run(first, "dsh", str(project))
    project_context.link(excluded["id"], "shared")
    review = db.create_run(first, "codex", str(project))
    db.update_run(review["id"], kind="review")
    db.append_event(review["id"], 1, "verify.red", {})
    auto = handoff.sync()["content"].partition(handoff.START)[2].partition(handoff.END)[0]
    summary = json.loads(auto.split("```json", 1)[1].split("```", 1)[0])
    assert summary["recent_runs_count"] == project_context.read(project="app", days=0)["activity"]["runs"] == 3
    assert summary["tasks_summary"] == {"open": 2}
    assert summary["latest_verify"] is None
    assert "sandbox" not in auto and "notes" not in auto
    assert extra not in handoff.known_roots(rows=[])
    project_context.link(second, "auto")
    summary = handoff.sync()["content"].partition(handoff.START)[2].partition(handoff.END)[0]
    assert json.loads(summary.split("```json", 1)[1].split("```", 1)[0])["recent_runs_count"] == 2


def test_sync_only_counts_explicitly_attributed_work_in_the_destination(project):
    from sodus import project_context

    handoff.init()
    destination = project.parent / "destination"
    destination.mkdir()
    handoff.register_project(destination, name="destination")
    tid = db.create_task("moved")["id"]
    row = db.create_run(tid, "codex", str(project))
    project_context.link(row["id"], "destination")
    auto = handoff.sync()["content"].partition(handoff.START)[2].partition(handoff.END)[0]
    assert json.loads(auto.split("```json", 1)[1].split("```", 1)[0])["recent_runs_count"] == 0


@pytest.mark.skipif(os.name != "nt", reason="Windows delete-pending lock name")
def test_draft_retries_transient_lock_access_denied(project, monkeypatch):
    handoff.init()
    path = project / "HANDOFF.md.lock"
    real_open = handoff.os.open
    attempts = []

    def pending_delete(filename, *args, **kwargs):
        if str(filename) == str(path):
            attempts.append(filename)
            if len(attempts) == 1:
                raise PermissionError(13, "access denied", filename)
        return real_open(filename, *args, **kwargs)

    monkeypatch.setattr(handoff.os, "open", pending_delete)
    row = handoff.decide_draft("retry once")
    assert row["id"] == "D-001" and len(attempts) == 2
    assert handoff.show()["content"].count("### D-001 ") == 1
    assert not path.exists()


def test_persistent_lock_denial_does_not_change_handoff(project, monkeypatch):
    handoff.init()
    before = (project / "HANDOFF.md").read_bytes()
    path = project / "HANDOFF.md.lock"
    real_open = handoff.os.open

    def denied(filename, *args, **kwargs):
        if str(filename) == str(path):
            raise PermissionError(13, "permanent denial", filename)
        return real_open(filename, *args, **kwargs)

    monkeypatch.setattr(handoff.os, "open", denied)
    monkeypatch.setattr(handoff, "_LOCK_WAIT_SECONDS", 0.04)
    with pytest.raises(PermissionError, match="permanent denial"):
        handoff.decide_draft("never written")
    assert (project / "HANDOFF.md").read_bytes() == before
    assert not path.exists()


def test_failed_lock_marker_releases_owned_file(project, monkeypatch):
    handoff.init()
    before = (project / "HANDOFF.md").read_bytes()

    def write_denied(fd, data):
        raise PermissionError(13, "marker rejected")

    with monkeypatch.context() as patch:
        patch.setattr(handoff.os, "write", write_denied)
        with pytest.raises(PermissionError, match="marker rejected"):
            handoff.decide_draft("never written")
    assert (project / "HANDOFF.md").read_bytes() == before
    assert not (project / "HANDOFF.md.lock").exists()
    assert handoff.decide_draft("next")["id"] == "D-001"


def test_local_handoff_fingerprint_detects_same_second_commit(project):
    from sodus import project_context
    handoff.init()
    handoff.sync()
    initial = project_context.read(local_root=project)
    assert initial["handoff"]["action"] == "keep"
    # Commit timestamps can predate a fresh snapshot, for example after rebase.
    (project/"file").write_text("real change")
    env = dict(os.environ, GIT_AUTHOR_DATE="2020-01-01T00:00:00+00:00",
               GIT_COMMITTER_DATE="2020-01-01T00:00:00+00:00")
    subprocess.run(["git", "add", "file"], cwd=project, check=True)
    subprocess.run(["git","-c","user.name=test","-c","user.email=test@example.org",
                    "commit","-m","fix"], cwd=project, check=True, capture_output=True, env=env)
    info = project_context.read(local_root=project)
    assert info["handoff"]["reason"] == "head_changed"
    assert info["handoff"]["action"] == "check_freshness"
    assert info["handoff"]["stale"]
    assert "file" not in str(info["git"])


def test_decisions_deduplicate_and_follow_scope_through_close(project, mcp_http, tmp_path):
    b = tmp_path/"second"
    b.mkdir()
    for root in (project,b):
        handoff.init(root)
        handoff.register_project(root)
    def read(root, status="open"):
        value = mcp.call_tool("sodus_handoff_decisions",{"cwd":str(root),"status":status})
        assert not value["isError"], value
        return json.loads(value["content"][0]["text"])["decisions"]
    a = handoff.decide_draft("Use the new export?", options=["A","B"], cwd=project)
    handoff.decide_draft("Unrelated decision", cwd=b)
    again = handoff.decide_draft("Use the new export?", options=["A","B"], cwd=project)
    assert again["id"] == a["id"] and again["duplicate"]
    assert len(read(project))==1
    with pytest.raises(ValueError,match="different"):
        handoff.decide_draft("Use the new export?", options=["B","C"], cwd=project)
    previous = read(project)[0]
    handoff.decide_close(a["id"],decision="later",status="deferred",cwd=project,expected=previous["revision"])
    assert read(project)==[] and len(read(b))==1
    later, = read(project,"deferred")
    with pytest.raises(ValueError,match="changed"):
        handoff.decide_close(a["id"],decision="old reply",cwd=project,expected=previous["revision"])
    with pytest.raises(ValueError,match="changed"):
        handoff.decide_close(a["id"],decision="wrong project",cwd=b,expected=later["revision"])
    handoff.decide_close(a["id"],decision="choose B",reason="backward compatible",cwd=project,
                         expected=later["revision"])
    assert not read(project,"all")
    answer, = read(project,"decided")
    assert "choose B" in answer["record"] and "backward compatible" in answer["record"]
    assert "Unrelated" not in str(answer) and not read(b,"decided")
    assert len(read(b))==1


def test_same_size_answer_change_does_not_serve_old_cache(project):
    handoff.init(project)
    handoff.decide_draft("choose A", cwd=project)
    path = project/"HANDOFF.md"
    first = handoff.list_decisions(cwd=project)["decisions"][0]
    st = path.stat()
    path.write_bytes(path.read_bytes().replace(b"choose A",b"choose B"))
    os.utime(path, ns=(st.st_atime_ns,st.st_mtime_ns))
    second = handoff.list_decisions(cwd=project)["decisions"][0]
    assert first["title"] == "choose A" and second["title"]=="choose B"


def test_auto_refresh_only_updates_owned_machine_block_and_cannot_overwrite_manual_text(project,monkeypatch):
    from sodus import handoff_refresh as refresh

    monkeypatch.delenv("SODUS_ROLE", raising=False)
    monkeypatch.delenv("SODUS_RUN", raising=False)
    monkeypatch.setattr(handoff,"daemon_info",lambda:{"version":config.VERSION})
    handoff.init()
    handoff.append("human paragraph")
    task = db.create_task("check summary")
    run = db.create_run(task["id"], "fixture", str(project))
    db.update_run(run["id"],status="completed")
    path = project/"HANDOFF.md"
    original = path.read_bytes()
    handoff.register_project(project)
    assert not refresh.after_run(run["id"])
    assert path.read_bytes() == original
    handoff.register_project(project,auto_sync=True)
    thread = refresh.after_run(run["id"])
    thread.join(12)
    assert not thread.is_alive()
    saved = path.read_bytes()
    assert saved != original
    assert saved.partition(handoff.START.encode())[0] == original.partition(handoff.START.encode())[0]
    assert saved.partition(handoff.END.encode())[2] == original.partition(handoff.END.encode())[2]
    assert b'"recent_runs_count": 1' in saved
    assert db.events_filtered(run["id"],("handoff.refreshed",))

    path.write_text("entirely manual\n",encoding="utf8")
    thread = refresh.after_run(run["id"])
    thread.join(12)
    assert path.read_bytes().splitlines()==[b"entirely manual"]
    assert not list(project.glob("HANDOFF.md.bak-*"))
    assert db.events_filtered(run["id"], ("handoff.refresh_failed",))
    assert db.get_run(run["id"])["status"]=="completed"
    handoff.register_project(project,auto_sync=False)
    assert not refresh.after_run(run["id"])


def test_worker_cannot_enable_auto_refresh_or_retarget_it(project,monkeypatch):
    from sodus import handoff_refresh as refresh
    handoff.init()
    with monkeypatch.context() as local:
        local.setenv("SODUS_ROLE","worker")
        with pytest.raises(ValueError):
            handoff.register_project(project, auto_sync=True)
    handoff.register_project(project, auto_sync=True)
    other=project/"notes.md"
    other.write_bytes((project/"HANDOFF.md").read_bytes())
    before=other.read_bytes()
    task = db.create_task("no redirection")
    row = db.create_run(task["id"],"test",str(project))
    db.update_run(row["id"],status="completed")
    monkeypatch.setattr(config,"load_config",lambda:dict(handoff=dict(path="notes.md")))
    thread=refresh.after_run(row["id"])
    if thread:
        thread.join(10)
    assert other.read_bytes()==before
    assert not db.events_filtered(row["id"], ("handoff.refreshed",))


def test_automatic_sync_never_rewrites_evidence_or_an_active_workspace(project, monkeypatch):
    from sodus import handoff_refresh as refresh
    handoff.init()
    handoff.register_project(project,auto_sync=True)
    path=project/"HANDOFF.md"
    before=path.read_bytes()
    task=db.create_task("example")
    row=db.create_run(task["id"],"test",str(project))
    db.update_run(row["id"],status="completed")
    rid=row["id"]
    other=db.create_run(task["id"],"test",str(project),lock=True)
    assert not refresh.update(rid)
    assert path.read_bytes()==before
    db.release_write(other["id"])
    db.add_artifact(rid, task["id"], "file", str(path), "fixture")
    assert not refresh.update(rid)
    assert path.read_bytes()==before


def test_real_worker_completion_refreshes_explicit_project_once(project, monkeypatch, tmp_path):
    import sys
    import time
    from sodus import agents, providers, routes, runner

    for key in ("SODUS_ROLE","SODUS_RUN","SODUS_DEPTH"):
        monkeypatch.delenv(key, raising=False)
    config.ensure_dirs()
    probe = tmp_path/"fixture.py"
    probe.write_text("import sys\nsys.stdin.read()\nprint('{\"type\":\"result\",\"result\":\"done\"}')\n")
    monkeypatch.setattr(config, "load_secrets", lambda: {})
    monkeypatch.setitem(agents.SPECS, "local-test", agents.AgentSpec(
        "local-test","claude",(sys.executable,"-I",str(probe)),(providers.ANTHROPIC,)))
    providers.upsert(providers.Provider("local-test",providers.ANTHROPIC))
    routes.upsert(routes.Route("local-test","local-test",("local-test",)))
    handoff.init(project)
    handoff.decide_draft("Which export?",cwd=project)
    handoff.register_project(project,auto_sync=True)
    other=tmp_path/"separate"
    other.mkdir()
    handoff.init(other)
    untouched=(other/"HANDOFF.md").read_bytes()
    task=db.create_task("one local run")
    owner=runner.Runner()
    row=owner.start(task["id"],"local-test",cwd=str(project),verify_run=False)
    assert owner.wait(row["id"],timeout=20)["status"]=="completed"
    end=time.monotonic()+12
    while not db.events_filtered(row["id"], ("handoff.refreshed",)) and time.monotonic()<end:
        time.sleep(.05)
    assert len(db.events_filtered(row["id"], ("handoff.refreshed",)))==1
    assert not db.write_holder(project)
    saved=(project/"HANDOFF.md").read_text(encoding="utf8")
    assert "Which export?" in saved and '"open_decisions_count": 1' in saved
    assert untouched==(other/"HANDOFF.md").read_bytes()
