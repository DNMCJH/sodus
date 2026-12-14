from __future__ import annotations

import pytest

from sodus.cli import build_parser
from sodus.cli.commands import pipeline


def audit(*args):
    options = build_parser().parse_args(['audit', *args])
    return options.func(options)


@pytest.mark.parametrize('status,verdict,ok,completed,exit_code', [
    ('completed', 'accept', True, 1, 0),
    ('completed', 'reject', True, 1, 1),
    ('completed', 'revise', True, 1, 1),
    ('completed', 'unknown', True, 0, 1),
    ('completed', 'accept', False, 0, 1),
    ('failed', 'accept', True, 0, 1),
    ('running', 'accept', True, 0, 1),
    ('failed', 'unparsed', False, 0, 1),
])
def test_audit_requires_a_completed_accept(monkeypatch, capsys, status, verdict, ok, completed, exit_code):
    result = dict(status=status, verdict=verdict, ok=ok)
    monkeypatch.setattr(pipeline, '_submit', lambda *a, **kw: {'row': {'status': 'completed'}, 'result': result})
    assert audit('run-a') == exit_code
    output = capsys.readouterr().out
    assert f'Reviews completed: {completed} / 1' in output
    assert f"Verdict 'accept': {int(exit_code == 0)} / {completed}" in output


def test_audit_reports_every_target_after_partial_failure(monkeypatch, capsys):
    seen = []

    def submit(kind, params, label):
        seen.append(label)
        if label == 'run-a':
            raise RuntimeError('review unavailable')
        status = 'stopped' if label == 'run-b' else 'completed'
        return {'row': {'status': status}, 'result': dict(ok=True, status='completed', verdict='accept')}

    monkeypatch.setattr(pipeline, '_submit', submit)
    assert audit('run-a', 'run-b', 'run-c') == 1
    assert seen == ['run-a', 'run-b', 'run-c']
    output = capsys.readouterr().out
    assert 'Reviews completed: 1 / 3' in output
    assert "Verdict 'accept': 1 / 1" in output
    assert 'review unavailable' in output and 'stopped' in output


def test_audit_does_not_dispatch_on_invalid_since(monkeypatch):
    monkeypatch.setattr(pipeline, 'call', lambda *a: pytest.fail('invalid filter reached daemon'))
    assert audit('--since', 'yesterday') != 0


@pytest.mark.parametrize('extra', [{'dry_run': True}, {'target_run': 'run-b'}, {'counts': {'critical': 1}}])
def test_audit_cannot_use_invalid_acceptance(monkeypatch, capsys, extra):
    result = dict(ok=True, status='completed', verdict='accept', **extra)
    monkeypatch.setattr(pipeline, '_submit', lambda *a, **kw: {'row': {'status': 'completed'}, 'result': result})
    assert audit('run-a') == 1
    assert 'Reviews completed: 0 / 1' in capsys.readouterr().out


def test_review_command_handles_previews_and_old_daemons(monkeypatch, capsys):
    result = dict(ok=True, dry_run=True, reviewer='dsh', target_run='run-a', context_mode='files',
                  context_chars=12, context_files=[], note_chars=42, context_truncated=False)
    monkeypatch.setattr(pipeline, '_submit', lambda *a, **kw: {'row': {'status': 'completed'}, 'result': result})
    args = build_parser().parse_args(['review', 'run-a', '--dry-run'])
    assert args.func(args) == 0
    assert 'dry-run:' in capsys.readouterr().out
    result = dict(ok=True, status='failed', verdict='accept', run_error='exit 1')
    args = build_parser().parse_args(['review', 'run-a'])
    assert args.func(args) == 1
    assert 'exit 1' in capsys.readouterr().out


def test_audit_discovery_skips_review_children(monkeypatch, capsys):
    monkeypatch.setattr(pipeline, 'call', lambda *a: [dict(id='r', status='completed', kind='review')])
    monkeypatch.setattr(pipeline, '_submit', lambda *a, **kw: pytest.fail('reviewed a review'))
    assert audit() == 0
    assert 'No runs to audit' in capsys.readouterr().out


def test_audit_selects_legacy_work_and_preserves_task_evidence(monkeypatch):
    seen = []

    def query(method, path):
        assert (method, path) == ('GET', '/runs?task_id=task-a')
        return [
            dict(id='run-a', task_id='task-a', status='failed', started_at=99000),
            dict(id='run-b', task_id='task-a', status='failed', started_at=1000),
            dict(id='run-c', task_id='task-a', status='completed', started_at=99000),
            dict(id='run-d', task_id='task-a', status='failed', started_at=None),
        ]

    def submit(kind, params, label):
        seen.append((params['target_run_id'], params['scope']))
        result = dict(ok=True, status='completed', verdict='accept', target_run=label)
        return {'row': {'status': 'completed'}, 'result': result}

    monkeypatch.setattr(pipeline, 'call', query)
    monkeypatch.setattr(pipeline, '_submit', submit)
    monkeypatch.setattr(pipeline.time, 'time', lambda: 100000)
    assert audit('--task', 'task-a', '--since', '1d', '--failed-only') == 0
    assert audit('run-b', 'run-b') == 0
    assert seen == [('run-a', 'task'), ('run-b', 'task')]
