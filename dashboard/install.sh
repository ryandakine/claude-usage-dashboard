#!/usr/bin/env bash
# All mutations are behind the explicit subcommand; dry-run returns before I/O.
set -euo pipefail
exec python3 - "$(cd -- "$(dirname -- "$0")" && pwd)" "$@" 3<&0 <<'PY'
import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile

source = Path(sys.argv[1])
parser = argparse.ArgumentParser(prog='install.sh', description='Install or uninstall a usage dashboard component. Preview with --dry-run.')
parser.add_argument('part', choices=('server','collector','cinnamon'))
parser.add_argument('action', nargs='?', choices=('uninstall',), help='remove the component; retain config and state')
parser.add_argument('--dry-run', action='store_true', help='print all actions; change nothing')
parser.add_argument('--server', help='collector HTTPS server URL')
parser.add_argument('--host', action='append', help='collector host or server allowlisted host (repeat for server)')
parser.add_argument('--port', type=int, default=8790, help='server HTTP and Tailscale HTTPS port (default: 8790)')
parser.add_argument('--enable-actions', action='store_true', help='configure server actions or provision one worker')
parser.add_argument('--action-key-sha256')
parser.add_argument('--worker-token-sha256')
parser.add_argument('--public-origin')
parser.add_argument('--action-host')
args = parser.parse_args(sys.argv[2:])
action_config = dict(action_key_sha256=args.action_key_sha256, worker_token_sha256=args.worker_token_sha256,
                     public_origin=args.public_origin, action_host=args.action_host)
if args.enable_actions and (args.action or args.part == 'cinnamon'):
    parser.error('--enable-actions requires a server or collector install')
if args.enable_actions and args.part == 'server':
    if not all(action_config.values()):
        parser.error('supply --action-key-sha256, --worker-token-sha256, --public-origin and --action-host')
elif any(v is not None for v in action_config.values()):
    parser.error('action settings require server --enable-actions')
if not 1 <= args.port <= 65535:
    parser.error('--port must be 1..65535')
if args.part == 'collector' and not args.action and (not args.server or not args.host or len(args.host)!=1):
    parser.error('collector requires --server URL and one --host NAME')
if args.server:
    from urllib.parse import urlsplit
    p = urlsplit(args.server)
    if (p.scheme not in ('http','https') or not p.hostname or p.username or p.password or p.query or p.fragment
            or (p.scheme=='http' and p.hostname not in ('127.0.0.1','localhost'))):
        parser.error('--server requires HTTPS (loopback HTTP is allowed)')

home = Path.home()
config = home/'.config/usage-dashboard'
user_units = home/'.config/systemd/user'
user_code = home/'.local/share/usage-dashboard'
uuid = 'claude-usage@ryandakine'
applet_link = home/'.local/share/cinnamon/applets'/uuid
part = args.part
plans = {
    ('server',False): [
        'copy runtime dashboard files to /opt/usage-dashboard; root-owned, service read-only',
        'create /etc/usage-dashboard/config.json if absent (0600 root:root); generate token once, store SHA256, print token once',
        'install /etc/systemd/system/usage-dashboard.service',
        'systemctl daemon-reload; systemctl enable --now usage-dashboard.service; systemctl restart usage-dashboard.service',
        f'tailscale serve --bg --https={args.port} http://127.0.0.1:{args.port} (existing config port takes precedence)',
        'read tailscale status --json and print HTTPS URL'],
    ('server',True): [
        'read existing server config port when present',
        f'tailscale serve --https={args.port} off (existing config port takes precedence)',
        'systemctl disable --now usage-dashboard.service',
        'remove managed server unit and /opt/usage-dashboard; systemctl daemon-reload; retain config and state'],
    ('collector',False): [
        'copy collector, core and readout to ~/.local/share/usage-dashboard',
        'write collector config; read token from stdin into 0600 token file',
        'install user collector service and timer',
        'install user units usage-waiting.service and usage-waiting.timer',
        'install user units usage-waiting-nudge.service and usage-waiting-nudge.timer (not enabled; the owner enables the nudge)',
        'run collector.py --dry-run; print payload size and model list',
        'systemctl --user daemon-reload; systemctl --user enable --now usage-collector.timer'],
    ('collector',True): [
        'systemctl --user disable --now usage-collector.timer; systemctl --user stop usage-collector.service',
        'systemctl --user disable --now usage-waiting-actions.service and remove its unit',
        'systemctl --user disable --now usage-waiting.timer; systemctl --user stop usage-waiting.service',
        'systemctl --user disable --now usage-waiting-nudge.timer; systemctl --user stop usage-waiting-nudge.service',
        'remove managed user units; systemctl --user daemon-reload',
        'remove installed collector runtime; retain config, token, nudge config and state'],
    ('cinnamon',False): [
        'symlink applet into ~/.local/share/cinnamon/applets/',
        'gsettings get org.cinnamon enabled-applets and next-applet-id',
        'gsettings set org.cinnamon enabled-applets with panel1:right:<order>:claude-usage@ryandakine:<id>',
        'gsettings set org.cinnamon next-applet-id to the next free id'],
    ('cinnamon',True): [
        'gsettings remove only the claude-usage@ryandakine enabled-applets entry',
        'remove managed cinnamon applet symlink'],
}
if args.enable_actions:
    plans[('server',False)].insert(0, 'validate action settings and update existing server config')
    plans[('collector',False)].append('install user unit and run systemctl --user enable --now usage-waiting-actions.service')
    plans[('collector',False)].append('provision action-key and worker-token (0600); set worker_token_file in waiting.json')
if args.dry_run:
    print('DRY RUN: '+part+(' uninstall' if args.action else ' install'))
    for action in plans[(part,bool(args.action))]:
        print(action)
    sys.exit(0)


def run(*argv, capture=False):
    return subprocess.run(argv, check=True, text=True, capture_output=capture)


def remove_unit(unit, action, user=False):
    prefix = ('systemctl','--user') if user else ('systemctl',)
    result = subprocess.run((*prefix,*action,unit), text=True, capture_output=True)
    if result.returncode:
        state = run(*prefix,'show',unit,'--property=LoadState','--value',capture=True).stdout.strip()
        if state == 'not-found': return
        print(result.stderr, file=sys.stderr, end='')
        result.check_returncode()


def remove_serve(port):
    result = subprocess.run(('tailscale','serve',f'--https={port}','off'), text=True, capture_output=True)
    if result.returncode:
        status = json.loads(run('tailscale','serve','status','--json',capture=True).stdout)
        if str(port) not in status.get('TCP', {}): return
        print(result.stderr, file=sys.stderr, end='')
        result.check_returncode()


def atomic_json(path, value, mode=0o600):
    path.parent.mkdir(parents=True,exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix='.usage-', dir=path.parent)
    try:
        with os.fdopen(fd,'w') as f:
            os.fchmod(f.fileno(),mode)
            json.dump(value,f,indent=2); f.write('\n')
        os.replace(temp,path)
    finally:
        if os.path.exists(temp): os.unlink(temp)


def credential_hash(path):
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o777 != 0o600:
            parser.error(f'{path.name} must be a regular 0600 file')
        value = path.read_text().strip()
        if len(value) != 64 or any(c not in '0123456789abcdef' for c in value):
            parser.error(f'invalid existing {path.name}')
    else:
        value = secrets.token_hex(32)
        with os.fdopen(fd, 'w') as f:
            os.fchmod(f.fileno(), 0o600)
            f.write(value + '\n')
    return hashlib.sha256(value.encode()).hexdigest()


def copy_runtime(target, server=False):
    target.mkdir(parents=True,exist_ok=True)
    for name in ('usage_core.py','collector.py','readout.py','accounts.py','waiting.py','waiting_nudge.py') + (('server.py','waiting_board.py','README.md') if server else ('waiting_actions.py',)):
        shutil.copyfile(source/name,target/name)
        (target/name).chmod(0o644)
    if server:
        (target/'static').mkdir(exist_ok=True)
        for name in ('index.html','app.js','style.css'):
            if (source/'static'/name).exists():
                shutil.copyfile(source/'static'/name,target/'static'/name)
                (target/'static'/name).chmod(0o644)
    if server:
        for path in (target,target/'static',*target.rglob('*')):
            os.chown(path,0,0)
            if path.is_dir(): path.chmod(0o755)


if part == 'server':
    if os.geteuid()!=0: parser.error('server install/uninstall requires root')
    destination=Path('/opt/usage-dashboard')
    config_path=Path('/etc/usage-dashboard/config.json')
    unit=Path('/etc/systemd/system/usage-dashboard.service')
    cfg=json.loads(config_path.read_text()) if config_path.exists() else None
    port=cfg.get('port',args.port) if cfg else args.port
    if args.action:
        remove_serve(port)
        remove_unit('usage-dashboard.service',('disable','--now'))
        unit.unlink(missing_ok=True)
        if destination.exists(): shutil.rmtree(destination)
        run('systemctl','daemon-reload')
        print('Server removed; config and state retained.')
    else:
        if cfg is None and not args.host:
            parser.error('new server config requires --host NAME (repeat for each collector)')
        if args.enable_actions:
            sys.path.insert(0, str(source))
            sys.dont_write_bytecode = True
            import usage_core
            if not cfg or not usage_core.actions_enabled({**cfg, **action_config}):
                parser.error('need four distinct SHA256 hashes, an allowed action host and a canonical HTTPS origin '
                             '(https://lowercase-host with optional non-default port, no :443, credentials, '
                             'trailing slash, path, query or fragment)')
            cfg.update(action_config)
        copy_runtime(destination,server=True)
        if args.enable_actions:
            atomic_json(config_path,cfg)
        if cfg is None:
            token=secrets.token_urlsafe(32)
            cfg=dict(port=port,thresholds=[70,90,93],stale_minutes=30,hosts=args.host,
                     token_sha256=hashlib.sha256(token.encode()).hexdigest())
            atomic_json(config_path,cfg)
            print('Shared ingest token (printed once): '+token,flush=True)
        os.chown(config_path,0,0); config_path.chmod(0o600)
        shutil.copyfile(source/'systemd/usage-dashboard.service',unit); unit.chmod(0o644)
        run('systemctl','daemon-reload'); run('systemctl','enable','--now','usage-dashboard.service')
        run('systemctl','restart','usage-dashboard.service')
        run('tailscale','serve','--bg',f'--https={port}',f'http://127.0.0.1:{port}')
        status=json.loads(run('tailscale','status','--json',capture=True).stdout)
        name=status['Self']['DNSName'].rstrip('.')
        print(f'https://{name}:{port}')
elif part == 'collector':
    service=user_units/'usage-collector.service'; timer=user_units/'usage-collector.timer'
    waiting_service=user_units/'usage-waiting.service'; waiting_timer=user_units/'usage-waiting.timer'
    actions_service=user_units/'usage-waiting-actions.service'
    nudge_service=user_units/'usage-waiting-nudge.service'; nudge_timer=user_units/'usage-waiting-nudge.timer'
    if args.action:
        remove_unit('usage-collector.timer',('disable','--now'),user=True)
        remove_unit('usage-collector.service',('stop',),user=True)
        remove_unit('usage-waiting.timer',('disable','--now'),user=True)
        remove_unit('usage-waiting.service',('stop',),user=True)
        remove_unit('usage-waiting-nudge.timer',('disable','--now'),user=True)
        remove_unit('usage-waiting-nudge.service',('stop',),user=True)
        remove_unit(actions_service.name,('disable','--now'),user=True)
        actions_service.unlink(missing_ok=True)
        service.unlink(missing_ok=True); timer.unlink(missing_ok=True)
        waiting_service.unlink(missing_ok=True); waiting_timer.unlink(missing_ok=True)
        nudge_service.unlink(missing_ok=True); nudge_timer.unlink(missing_ok=True)
        run('systemctl','--user','daemon-reload')
        if user_code.exists(): shutil.rmtree(user_code)
        print('Collector removed; config, token and state retained.')
    else:
        # stdin is supplied on fd 3 by the shell wrapper (Python source occupies fd 0).
        with os.fdopen(os.dup(3)) as stream: token=stream.readline().strip()
        if not token: parser.error('supply the ingest token on stdin')
        waiting_path = config/'waiting.json'
        if args.enable_actions:
            sys.path.insert(0, str(source))
            sys.dont_write_bytecode = True
            import waiting
            try:
                raw = json.loads(waiting_path.read_text())
                scan = waiting._parse_config(raw)
            except (OSError, ValueError):
                parser.error('configure waiting.json before enabling actions')
            if (not scan['ledger'] or not os.path.isabs(scan['ledger']['command'])
                    or scan['host'] != args.host[0] or scan['server'] != args.server.rstrip('/')):
                parser.error('waiting.json needs an absolute ledger command and matching server and host')
        copy_runtime(user_code)
        config.mkdir(parents=True,exist_ok=True); config.chmod(0o700)
        config_path=config/'collector.json'
        cfg=json.loads(config_path.read_text()) if config_path.exists() else {}
        cfg.update(server_url=args.server,host=args.host[0])
        token_path=Path(cfg.get('token_file',config/'token'))
        token_path.parent.mkdir(parents=True,exist_ok=True)
        fd,temp=tempfile.mkstemp(prefix='.token-',dir=token_path.parent)
        with os.fdopen(fd,'w') as f:
            os.fchmod(f.fileno(),0o600); f.write(token+'\n')
        os.replace(temp,token_path)
        atomic_json(config_path,cfg)
        if args.enable_actions:
            action_hash = credential_hash(config/'action-key')
            worker_hash = credential_hash(config/'worker-token')
            if len({action_hash, worker_hash, hashlib.sha256(token.encode()).hexdigest()}) != 3:
                parser.error('action, worker and ingest credentials must differ')
            raw['worker_token_file'] = str(config/'worker-token')
            atomic_json(waiting_path,raw)
            print('action_key_sha256=' + action_hash)
            print('worker_token_sha256=' + worker_hash)
        user_units.mkdir(parents=True,exist_ok=True)
        for name in ('usage-collector.service','usage-collector.timer',
                     'usage-waiting.service','usage-waiting.timer',
                     'usage-waiting-nudge.service','usage-waiting-nudge.timer'):
            shutil.copyfile(source/'systemd'/name,user_units/name)
        if args.enable_actions:
            shutil.copyfile(source/'systemd'/actions_service.name,actions_service)
        result=run(sys.executable,str(user_code/'collector.py'),'--dry-run',capture=True)
        payload=json.loads(result.stdout)
        print(f'Payload: {len(result.stdout.encode())} bytes; models: '+', '.join(r['model'] for r in payload['by_model']))
        run('systemctl','--user','daemon-reload'); run('systemctl','--user','enable','--now','usage-collector.timer')
        if args.enable_actions:
            run('systemctl','--user','enable','--now',actions_service.name)
else:
    import ast
    entries=ast.literal_eval(run('gsettings','get','org.cinnamon','enabled-applets',capture=True).stdout.replace('@as ',''))
    def belongs(entry): return uuid in entry.split(':')
    if args.action:
        run('gsettings','set','org.cinnamon','enabled-applets',repr([e for e in entries if not belongs(e)]))
        if applet_link.is_symlink() and applet_link.resolve()==(source/'cinnamon'/uuid).resolve():
            applet_link.unlink()
    else:
        target=source/'cinnamon'/uuid
        if not target.is_dir(): parser.error('front-end files not merged yet')
        applet_link.parent.mkdir(parents=True,exist_ok=True)
        if applet_link.is_symlink() and applet_link.resolve()==target.resolve():
            pass
        elif applet_link.exists() or applet_link.is_symlink():
            parser.error('applet destination already exists; refusing to replace it')
        else:
            applet_link.symlink_to(target)
        if not any(belongs(e) for e in entries):
            next_id=int(run('gsettings','get','org.cinnamon','next-applet-id',capture=True).stdout.strip())
            used=[int(e.split(':')[-1]) for e in entries if len(e.split(':'))==5 and e.split(':')[-1].isdigit()]
            next_id=max([next_id]+[i+1 for i in used])
            orders=[int(e.split(':')[2]) for e in entries if e.startswith('panel1:right:') and e.split(':')[2].isdigit()]
            order=max(orders,default=-1)+1
            for anchor in ('calendar@cinnamon.org','cornerbar@cinnamon.org'):
                positions=[int(e.split(':')[2]) for e in entries if e.startswith('panel1:right:')
                           and len(e.split(':'))==5 and e.split(':')[3]==anchor and e.split(':')[2].isdigit()]
                if positions:
                    order=min(positions)
                    break
            for i,entry in enumerate(entries):
                parts=entry.split(':')
                if entry.startswith('panel1:right:') and parts[2].isdigit() and int(parts[2])>=order:
                    parts[2]=str(int(parts[2])+1)
                    entries[i]=':'.join(parts)
            entries.append(f'panel1:right:{order}:{uuid}:{next_id}')
            run('gsettings','set','org.cinnamon','enabled-applets',repr(entries))
            run('gsettings','set','org.cinnamon','next-applet-id',str(next_id+1))
PY
