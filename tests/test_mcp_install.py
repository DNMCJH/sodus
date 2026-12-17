"""Installer behavior with isolated host files, never real user configuration."""
import json
import os
from pathlib import Path
import pytest
from sodus.cli import main
from sodus.cli.commands import mcp


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path))
    from sodus import config
    monkeypatch.setattr(config, "HOME", tmp_path / "sodus")
    for key in ("XDG_CONFIG_HOME", "CODEX_HOME", "CLAUDE_CONFIG_DIR", "OPENCODE_CONFIG_DIR"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.delenv('OPENCODE_CONFIG', raising=False)
    monkeypatch.setenv('DSH_HOME', str(tmp_path / 'dsh'))
    return tmp_path


def run(host, *flags):
    return main(['mcp', 'install', '--host', host, *flags])


@pytest.mark.parametrize('host,relative', [('opencode','.config/opencode/opencode.json'), ('codex','.codex/config.toml'), ('claude','.claude.json'), ('dsh','dsh/cordis.patch.yml')])
def test_lifecycle(home, host, relative, capsys):
    path = home / relative
    assert run(host, '--check') == 1
    assert 'missing' in capsys.readouterr().out
    assert run(host, '--dry-run') == 0
    assert not path.exists()
    assert run(host) == 0
    first = path.read_bytes()
    assert run(host, '--check') == 0
    assert 'configured' in capsys.readouterr().out
    assert run(host) == 0
    assert path.read_bytes() == first
    assert not list(path.parent.glob(path.name + '.bak-*'))
    assert run(host, '--uninstall', '--dry-run') == 0
    assert path.read_bytes() == first
    assert run(host, '--uninstall') == 0
    assert len(list(path.parent.glob(path.name + '.bak-*'))) == 1
    assert run(host, '--check') == 1
    assert run(host, '--uninstall') == 0
    assert len(list(path.parent.glob(path.name + '.bak-*'))) == 1


@pytest.mark.parametrize('host,text', [
    ('codex', '# keep\n[mcp_servers.other]\ncommand = "other"\n'),
    ('claude', '{"theme":"dark","mcpServers":{"other":{"command":"other"}}}'),
    ('dsh', '- insert:\n  - name: other\n    config: {value: 42}\n  - name: "@deepseek-ai/dsh-mcp-client"\n    config: {serverName: other}\n')])
def test_preserve_other_entries_and_backup(home, host, text):
    relative = {'codex':'.codex/config.toml','claude':'.claude.json','dsh':'dsh/cordis.patch.yml'}[host]
    path = home / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    assert run(host) == 0
    assert next(path.parent.glob(path.name+'.bak-*')).read_text(encoding='utf-8') == text
    assert 'other' in path.read_text(encoding='utf-8')
    assert run(host, '--uninstall') == 0
    assert 'other' in path.read_text(encoding='utf-8')
    if host == 'codex':
        assert path.read_text(encoding='utf-8').startswith('# keep\n')


@pytest.mark.parametrize('host,relative,bad', [('opencode','.config/opencode/opencode.json','{bad'), ('codex','.codex/config.toml','[bad'), ('claude','.claude.json','{"oops"'), ('dsh','dsh/cordis.patch.yml','insert: [')])
def test_bad_files_not_overwritten(home, host, relative, bad):
    path = home / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(bad, encoding='utf-8')
    assert run(host) == 1
    assert path.read_text(encoding='utf-8') == bad
    assert not list(path.parent.glob(path.name+'.bak-*'))


def test_drift_multiple_hosts_and_missing_dsh(home, monkeypatch, capsys):
    (home / '.claude.json').write_text('{"mcpServers":{"sodus":{"command":"old"}}}', encoding='utf-8')
    assert run('claude', '--check') == 1
    assert 'drift' in capsys.readouterr().out
    assert main(['mcp', 'install', '--host', 'codex,claude,opencode', '--host', 'dsh']) == 0
    assert main(['mcp', 'install', '--check']) == 0
    monkeypatch.delenv('DSH_HOME')
    assert run('dsh', '--check') == 0
    assert '跳过 DSH' in capsys.readouterr().out
    assert run('dsh', '--dsh-home', str(home / 'dsh'), '--check') == 0


def test_codex_preserves_array_tables_after_sodus(home):
    path = home / '.codex/config.toml'
    path.parent.mkdir()
    path.write_text('[mcp_servers.sodus]\ncommand="old"\n[[other]]\nname="kept"\n', encoding='utf-8')
    assert run('codex') == 0
    import tomllib
    assert tomllib.loads(path.read_text(encoding='utf-8'))['other'] == [{'name':'kept'}]
    assert run('codex', '--uninstall') == 0
    assert tomllib.loads(path.read_text(encoding='utf-8'))['other'] == [{'name':'kept'}]


def test_interpreter_and_legacy_drift(home, capsys):
    import sys
    assert run('claude') == 0
    path = home / '.claude.json'
    data = json.loads(path.read_text(encoding='utf-8'))
    assert data['mcpServers']['sodus']['command'] == mcp.COMMAND
    data['mcpServers']['sodus']['command'] = 'Z:/legacy/python.exe'
    path.write_text(json.dumps(data), encoding='utf-8')
    assert run('claude', '--check') == 1
    assert 'drift' in capsys.readouterr().out


@pytest.mark.parametrize('host,relative,text', [
    ('claude', '.claude.json', '{"mcpServers":{"sodus":{"env":{"TOKEN":"keep"},"custom":7}}}'),
    ('dsh', 'dsh/cordis.patch.yml', '- insert:\n  - name: "@deepseek-ai/dsh-mcp-client"\n    config: {serverName: sodus, env: {TOKEN: keep}, custom: 7}\n'),
])
def test_merge_keeps_custom_sodus_fields(home, host, relative, text):
    path = home / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    assert run(host) == 0
    if host == 'claude':
        entry = json.loads(path.read_text(encoding='utf-8'))['mcpServers']['sodus']
        assert entry['env'] == {'TOKEN': 'keep'} and entry['custom'] == 7
    else:
        entry = next(e for p in mcp._yaml().safe_load(path.read_text(encoding='utf-8')) for e in p.get('insert', []) if e.get('config', {}).get('serverName') == 'sodus')
        assert entry['config']['env'] == {'TOKEN': 'keep'} and entry['config']['custom'] == 7


def test_atomic_replace_failure_preserves_original(home, monkeypatch):
    path = home / '.claude.json'
    path.write_text('{"theme":"dark"}\n', encoding='utf-8')
    original = path.read_bytes()
    monkeypatch.setattr(mcp.os, 'replace', lambda *a: (_ for _ in ()).throw(OSError('replace failed')))
    assert run('claude') == 1
    assert path.read_bytes() == original
    assert list(path.parent.glob(path.name + '.*.tmp')) == []


def test_opencode_merge_paths_and_secrets(home, monkeypatch, capsys):
    path = home / 'xdg/opencode/opencode.json'
    monkeypatch.setenv('XDG_CONFIG_HOME', str(home / 'xdg'))
    path.parent.mkdir(parents=True)
    original = {'provider': {'apiKey': 'secret-do-not-print'}, 'mcp': {'other': {'type': 'remote'}}}
    path.write_text(json.dumps(original), encoding='utf-8')
    assert run('opencode') == 0
    data = json.loads(path.read_text(encoding='utf-8'))
    assert data['provider'] == original['provider']
    assert data['mcp']['other'] == original['mcp']['other']
    assert data['mcp']['sodus'] == {'type': 'local', 'command': [mcp.COMMAND, *mcp.ARGS], 'enabled': True}
    assert 'secret-do-not-print' not in capsys.readouterr().out
    assert run('opencode', '--uninstall') == 0
    assert json.loads(path.read_text(encoding='utf-8')) == original
    alternate = home / 'alternate.json'
    monkeypatch.setenv('OPENCODE_CONFIG', str(alternate))
    assert run('opencode') == 0 and alternate.exists()
    override = home / 'override.json'
    assert run('opencode', '--opencode-config', str(override)) == 0 and override.exists()


def test_opencode_atomic_failure(home, monkeypatch):
    path = home / '.config/opencode/opencode.json'
    path.parent.mkdir(parents=True)
    path.write_text('{}', encoding='utf-8')
    monkeypatch.setattr(mcp.os, 'replace', lambda *a: (_ for _ in ()).throw(OSError('replace failed')))
    assert run('opencode') == 1
    assert path.read_text(encoding='utf-8') == '{}'
    assert not list(path.parent.glob('*.tmp'))

def test_mcp_command_hides_console_window_on_windows():
    """A GUI host must not pop a console window for the stdio bridge."""
    if os.name != "nt":
        return
    assert Path(mcp.COMMAND).name.lower() == "pythonw.exe"


@pytest.mark.parametrize("host,relative,text", [
    ("codex", ".codex/config.toml", '[mcp_servers.sodus]\nenabled=false\ncommand=' +
     json.dumps(mcp.COMMAND) + '\nargs=["-m","sodus","mcp"]\n'),
    ("opencode", ".config/opencode/opencode.json",
     '{"mcp":{"sodus":{"enabled":false,"type":"local","command":["custom"]}}}'),
])
def test_disabled_entry_stays_disabled_even_on_install(home, host, relative, text, capsys):
    path = home / relative
    path.parent.mkdir(parents=True)
    path.write_bytes(text.encode())
    for flags in [("--check",), ("--dry-run",), ()]:
        assert run(host, *flags) == 1
        assert "disabled" in capsys.readouterr().out
        assert path.read_bytes() == text.encode()
        assert not list(path.parent.glob("*.bak-*"))
    assert run(host, "--uninstall") == 0


def test_codex_upgrade_only_edits_launch_fields_of_parent_table(home):
    import tomllib
    path = home / ".codex/config.toml"
    path.parent.mkdir()
    text = ('[mcp_servers.sodus]\ncommand="legacy"\nstartup_timeout_sec=45\n'
            '[mcp_servers.sodus.env]\nSETTING="keep"\ncommand="unchanged"\n'
            '[mcp_servers.peer]\ncommand="peer"\n')
    path.write_text(text, encoding="utf8")
    assert run("codex") == 0
    after = tomllib.loads(path.read_text(encoding="utf8"))
    expected = tomllib.loads(text)
    expected["mcp_servers"]["sodus"].update(command=mcp.COMMAND, args=mcp.ARGS)
    assert after == expected
    assert run("codex", "--check") == 0
    assert run("codex", "--uninstall") == 0
    assert tomllib.loads(path.read_text(encoding="utf8")) == {"mcp_servers": {"peer": {"command": "peer"}}}


def test_configured_multiline_codex_table_is_a_noop(home):
    path = home / ".codex/config.toml"
    path.parent.mkdir()
    original = ('[mcp_servers.sodus]\n  command = ' + json.dumps(mcp.COMMAND)
                + '\n  args = [\n    "-m", "sodus", "mcp",\n  ]\n').encode()
    path.write_bytes(original)
    assert run("codex", "--check") == 0
    assert run("codex") == 0
    assert path.read_bytes() == original and not list(path.parent.glob("*.bak-*"))


@pytest.mark.parametrize("host,relative,text", [
    ("codex", ".codex/config.toml", '[mcp_servers.sodus]\nurl="https://example.invalid/private"\n'),
    ("claude", ".claude.json", '{"mcpServers":{"sodus":{"type":"http","url":"https://example.invalid/private"}}}'),
    ("opencode", ".config/opencode/opencode.json", '{"mcp":{"sodus":{"type":"remote","url":"https://example.invalid/private"}}}'),
])
def test_install_does_not_convert_remote_server_into_a_local_process(home, host, relative, text, capsys):
    text = text.replace("/private", "/sensitive-marker-3981")
    path = home / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode())
    assert run(host) == 1
    assert path.read_bytes() == text.encode()
    output = capsys.readouterr().out
    assert "example.invalid" not in output and "sensitive-marker-3981" not in output
    assert not list(path.parent.glob("*.bak-*"))


def test_dsh_repeated_server_preserves_both_entries(home, capsys):
    path = home / "dsh" / "cordis.patch.yml"
    path.parent.mkdir()
    entry = '- insert:\n  - name: "@deepseek-ai/dsh-mcp-client"\n    config: {serverName: sodus, command: '
    text = entry + "first}\n" + entry + "second}\n"
    path.write_bytes(text.encode())
    assert run("dsh") == 1
    assert "multiple" in capsys.readouterr().out
    assert path.read_bytes() == text.encode() and not list(path.parent.glob("*.bak-*"))


def test_check_never_echoes_invalid_host_configuration(home, capsys):
    path = home / "dsh" / "cordis.patch.yml"
    path.parent.mkdir()
    raw = b"- insert: [CREDENTIAL_SENTINEL"
    path.write_bytes(raw)
    assert run("dsh", "--check") == 1
    captured = capsys.readouterr()
    assert "CREDENTIAL_SENTINEL" not in captured.out + captured.err
    assert path.read_bytes() == raw
