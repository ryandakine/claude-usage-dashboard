"""Exercise the installer with synthetic homes and fake desktop/service tools."""
import ast
import json
import os
from pathlib import Path
import subprocess
import sys
import pytest
from dashboard import collector
from dashboard.tests.test_install import DASH


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    bin_dir=tmp_path/'bin'; bin_dir.mkdir()
    fake='''#!/usr/bin/env python3
import ast, json, os, sys
from pathlib import Path
home=Path(os.environ['HOME']); args=sys.argv[1:]; tool=Path(sys.argv[0]).name
with (home/'commands').open('a') as f: f.write(json.dumps([tool]+args)+'\\n')
if tool=='gsettings':
    path=home/args[2]
    if args[0]=='get': print(path.read_text())
    else: path.write_text(args[3])
elif tool=='systemctl':
    mode=os.environ.get('SERVICE_MODE','ok')
    if 'show' in args:
        print('not-found' if mode=='missing' else 'loaded')
    elif any(a in args for a in ('disable','stop')) and (mode=='missing' or (mode=='running' and args[-1].endswith('.service'))):
        print('unit absent' if mode=='missing' else 'failed to stop running service',file=sys.stderr)
        sys.exit(1)
elif tool=='tailscale':
    if 'status' in args: print('{}' if os.environ.get('SERVE_MODE')!='running' else '{"TCP":{"8790":{}}}')
    elif 'off' in args:
        print('serve removal failed',file=sys.stderr); sys.exit(1)
'''
    for tool in ('systemctl','gsettings','tailscale'):
        path=bin_dir/tool; path.write_text(fake); path.chmod(0o755)
    monkeypatch.setenv('PATH',str(bin_dir)+os.pathsep+os.environ['PATH'])
    return tmp_path


def install(*args, token='synthetic-token'):
    return subprocess.run(['bash',str(DASH/'install.sh'),*args],input=token+'\n',
                          text=True,capture_output=True,timeout=10)


def test_f11_collector_reinstall(sandbox):
    config=sandbox/'.config/usage-dashboard/collector.json'; config.parent.mkdir(parents=True)
    token=sandbox/'custom/token'; token.parent.mkdir()
    cfg=dict(server_url='https://old.invalid',host='old',hide_projects=['private'],
             projects_dir=str(sandbox/'transcripts'),token_file=str(token))
    config.write_text(json.dumps(cfg))
    for n in range(2):
        result=install('collector','--server','https://example.invalid','--host',f'host-{n}',token=f'token-{n}')
        assert result.returncode==0,result.stderr
        expected=dict(cfg,server_url='https://example.invalid',host=f'host-{n}')
        assert json.loads(config.read_text())==expected
        assert token.stat().st_mode & 0o777 == 0o600
        loaded=collector.load_config(config)
        assert collector.read_token(loaded['token_file'])==f'token-{n}'
        assert 'Payload:' in result.stdout
        # The installed collector imports accounts.py, so the installer has to copy it too.
        # The task-board scanner unit runs waiting.py from the same folder (plan section 6, step 2).
        installed=sandbox/'.local/share/usage-dashboard'
        assert {p.name for p in installed.glob('*.py')}=={'usage_core.py','collector.py','readout.py','accounts.py','waiting.py',
                                                         'waiting_nudge.py','waiting_actions.py'}


LAYOUT=['panel1:right:0:systray@cinnamon.org:3','panel1:right:1:xapp-status@cinnamon.org:4',
    'panel1:right:3:printers@cinnamon.org:6','panel1:right:4:removable-drives@cinnamon.org:7',
    'panel1:right:5:keyboard@cinnamon.org:8','panel1:right:6:favorites@cinnamon.org:9',
    'panel1:right:7:network@cinnamon.org:10','panel1:right:8:sound@cinnamon.org:11',
    'panel1:right:9:power@cinnamon.org:12','panel1:right:10:calendar@cinnamon.org:13',
    'panel1:right:11:cornerbar@cinnamon.org:14','panel1:left:0:menu@cinnamon.org:0',
    'panel1:left:1:calendar@cinnamon.org:1','panel1:left:2:window-list@cinnamon.org:2']


@pytest.mark.parametrize('removed,order', [((),10),(('calendar',),11),(('calendar','cornerbar'),10)])
def test_f2_panel_placement(sandbox, removed, order):
    entries=[e for e in LAYOUT if not any(e.startswith('panel1:right:') and f':{name}@' in e for name in removed)]
    enabled=sandbox/'enabled-applets'; enabled.write_text(repr(entries))
    (sandbox/'next-applet-id').write_text('15')
    expected=[]
    for entry in entries:
        parts=entry.split(':')
        if parts[:2]==['panel1','right'] and int(parts[2])>=order: parts[2]=str(int(parts[2])+1)
        expected.append(':'.join(parts))
    expected.append(f'panel1:right:{order}:claude-usage@ryandakine:15')
    for _ in range(2):
        result=install('cinnamon')
        assert result.returncode==0,result.stderr
        assert ast.literal_eval(enabled.read_text())==expected
        assert (sandbox/'next-applet-id').read_text()=='16'
    commands=[json.loads(s) for s in (sandbox/'commands').read_text().splitlines()]
    assert len([c for c in commands if c[:2]==['gsettings','set']])==2


def server_paths(home, monkeypatch):
    # Redirect only the server's absolute managed paths in the child interpreter.
    # The shell and the original install.sh remain unchanged.
    hook=home/'hooks'; hook.mkdir()
    (hook/'sitecustomize.py').write_text('''import os
from pathlib import PosixPath
original=PosixPath.__init__
def redirected(self, *args, **kwargs):
    if args and isinstance(args[0],str) and args[0].startswith(('/etc/usage-dashboard/','/etc/systemd/system/','/opt/usage-dashboard')):
        args=(os.environ['HOME']+'/root'+args[0],)+args[1:]
    original(self,*args,**kwargs)
PosixPath.__init__=redirected
os.geteuid=lambda: 0
''')
    monkeypatch.setenv('PYTHONPATH',str(hook))
    unit=home/'root/etc/systemd/system/usage-dashboard.service'
    runtime=home/'root/opt/usage-dashboard'
    return [unit],runtime


@pytest.mark.parametrize('part', ['collector','server'])
@pytest.mark.parametrize('mode', ['missing','running'])
def test_f13_partial_uninstall(sandbox, monkeypatch, part, mode):
    monkeypatch.setenv('SERVICE_MODE',mode)
    if part=='server':
        units,runtime=server_paths(sandbox,monkeypatch)
    else:
        units=[sandbox/'.config/systemd/user'/name for name in (
            'usage-collector.service','usage-collector.timer',
            'usage-waiting.service','usage-waiting.timer',
            'usage-waiting-nudge.service','usage-waiting-nudge.timer')]
        runtime=sandbox/'.local/share/usage-dashboard'
    for unit in units:
        unit.parent.mkdir(parents=True,exist_ok=True); unit.write_text('synthetic unit')
    runtime.mkdir(parents=True); (runtime/'collector.py').write_text('synthetic runtime')
    retained=sandbox/'.config/usage-dashboard/collector.json'
    retained.parent.mkdir(parents=True,exist_ok=True); retained.write_text('{}')
    # The nudge's private config and state stay too (improvements plan 4.3).
    kept=[sandbox/'.config/usage-dashboard/nudge.json',sandbox/'.local/state/usage-dashboard/nudge.json']
    for path in kept:
        path.parent.mkdir(parents=True,exist_ok=True); path.write_text('{}')
    result=install(part,'uninstall')
    if mode=='missing':
        assert result.returncode==0,result.stderr
        assert all(not u.exists() for u in units)
        assert not runtime.exists()
        assert retained.read_text()=='{}'
        assert all(path.read_text()=='{}' for path in kept)
        if part=='collector':
            # An owner who enabled the nudge gets it switched off before its units go.
            commands=[json.loads(s) for s in (sandbox/'commands').read_text().splitlines()]
            assert ['systemctl','--user','disable','--now','usage-waiting-nudge.timer'] in commands
        again=install(part,'uninstall')
        assert again.returncode==0,again.stderr
    else:
        assert result.returncode!=0
        assert 'failed to stop running service' in result.stderr
        assert runtime.exists()


def test_f13_existing_serve_failure(sandbox, monkeypatch):
    monkeypatch.setenv('SERVE_MODE','running')
    units,runtime=server_paths(sandbox,monkeypatch)
    runtime.mkdir(parents=True)
    result=install('server','uninstall')
    assert result.returncode!=0
    assert 'serve removal failed' in result.stderr
    assert runtime.exists()


def test_19_nudge_installed_runs_dry_and_is_not_enabled(sandbox):
    """Improvements plan test 19: the collector part ships the nudge, never switched on."""
    from dashboard.tests.test_waiting_nudge import FakeBoard, KEY, ledger, nxt, response
    result=install('collector','--server','https://example.invalid','--host','host-0')
    assert result.returncode==0,result.stderr
    units=sandbox/'.config/systemd/user'
    for name in ('usage-waiting-nudge.service','usage-waiting-nudge.timer'):
        assert (units/name).read_text()==(DASH/'systemd'/name).read_text()
    commands=[json.loads(s) for s in (sandbox/'commands').read_text().splitlines()]
    assert ['systemctl','--user','enable','--now','usage-collector.timer'] in commands
    assert not any('nudge' in arg for command in commands for arg in command)
    board=FakeBoard()
    try:
        board.serve(response([ledger('l1',overdue=True,due='2026-12-10')],[nxt('l1','overdue')]))
        key=sandbox/'.config/usage-dashboard/read-key'
        key.write_text(KEY+'\n'); key.chmod(0o600)
        config=sandbox/'.config/usage-dashboard/nudge.json'
        # A root-owned system program passes the real notifier checks from / down;
        # a dry run never runs it.
        config.write_text(json.dumps({'server':board.url,'read_key_file':str(key),
                                      'notify_command':'/usr/bin/true'}))
        config.chmod(0o600)
        installed=sandbox/'.local/share/usage-dashboard/waiting_nudge.py'
        dry=subprocess.run([sys.executable,str(installed),'--dry-run'],text=True,capture_output=True,
                           timeout=30,env=dict(os.environ,HOME=str(sandbox)))
        assert dry.returncode==0,dry.stderr
        assert dry.stdout=='Task board: 1 waiting on you, 1 overdue.\n- overdue since 2026-12-10\n'
        assert [path for path,_ in board.requests]==['/api/waiting']
        assert board.requests[0][1]['Authorization']=='Bearer '+KEY
        assert KEY not in dry.stdout+dry.stderr
        assert not (sandbox/'.local/state/usage-dashboard').exists()
    finally:
        board.close()
