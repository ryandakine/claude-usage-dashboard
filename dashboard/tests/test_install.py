from pathlib import Path
import os
import re
import subprocess
import pytest

ROOT=Path(__file__).resolve().parents[2]
DASH=ROOT/'dashboard'


@pytest.mark.parametrize('relative',['static/app.js','cinnamon/claude-usage@ryandakine/applet.js'])
def test_t24_frontend_safe(relative):
    path=DASH/relative
    if not path.exists():
        pytest.skip('front-end files not merged yet')
    text=path.read_text()
    for pattern in (r'\binnerHTML\b',r'\binsertAdjacentHTML\b',r'\beval\s*\(',r'setAttribute\s*\(\s*[\'"]style[\'"]'):
        assert not re.search(pattern,text)
    assert not re.search(r'spawnCommandLine(?:AsyncIO)?\s*\(\s*[\'"`]',text)


def test_t25_repo_hygiene():
    tracked=subprocess.check_output(['git','ls-files','-z','dashboard/','docs/design/'],cwd=ROOT).decode().split('\0')
    paths={ROOT/name for name in tracked if name}
    # Also scan pending files: sandboxed builds may be unable to stage them.
    suffixes=('.py','.js','.json','.md','.sh','.service','.timer','.css','.html')
    paths.update(p for p in DASH.rglob('*') if p.suffix in suffixes)
    paths.update(p for p in (ROOT/'docs/design').rglob('*') if p.suffix in suffixes)
    patterns=[r'\b100(?:\.\d{1,3}){3}\b',r'fd7a:'+'115c:'+r'a1e0:',r'\b[\w-]+\.ts\.net\b',
              '/'+'home'+r'/[A-Za-z0-9_-]+',r'\bsk-ant-[A-Za-z0-9_-]{16,}',r'\bgh[pousr]_[A-Za-z0-9]{20,}']
    for path in paths:
        content=path.read_text()
        for pattern in patterns:
            assert not re.search(pattern,content), f'{path.relative_to(ROOT)}: private data pattern'


@pytest.mark.parametrize('part,extra',[('server',[]),('collector',['--server','https://example.invalid','--host','example.invalid']),('cinnamon',[])])
@pytest.mark.parametrize('uninstall',[False,True])
def test_installer_dry_run(tmp_path,part,extra,uninstall):
    before=set(tmp_path.rglob('*'))
    args=['bash',str(DASH/'install.sh'),part]+(['uninstall'] if uninstall else [])+extra+['--dry-run']
    result=subprocess.run(args,text=True,capture_output=True,timeout=5)
    assert result.returncode==0,result.stderr
    assert 'DRY RUN' in result.stdout
    assert part in result.stdout
    assert set(tmp_path.rglob('*'))==before
    if part=='server': assert 'tailscale serve' in result.stdout
    if part=='collector':
        assert 'systemctl --user' in result.stdout
        assert 'usage-waiting.timer' in result.stdout and 'usage-waiting.service' in result.stdout
        assert 'usage-waiting-nudge.timer' in result.stdout and 'usage-waiting-nudge.service' in result.stdout
        if not uninstall:
            assert 'not enabled' in result.stdout


def test_units():
    server=(DASH/'systemd/usage-dashboard.service').read_text()
    for setting in ('DynamicUser=yes','StateDirectory=usage-dashboard','LoadCredential=config:/etc/usage-dashboard/config.json',
            'ProtectSystem=strict','ProtectHome=yes','PrivateTmp=yes','NoNewPrivileges=yes','CapabilityBoundingSet=',
            'RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX','IPAddressDeny=any','IPAddressAllow=localhost',
            'SystemCallFilter=@system-service','MemoryMax=128M','Restart=on-failure'):
        assert setting in server
    collector=(DASH/'systemd/usage-collector.service').read_text()
    for setting in ('Type=oneshot','Nice=10','IOSchedulingClass=idle','TimeoutStartSec=15min'):
        assert setting in collector
    timer=(DASH/'systemd/usage-collector.timer').read_text()
    assert 'OnCalendar=*:0/2' in timer and 'Persistent=true' in timer
    waiting=(DASH/'systemd/usage-waiting.service').read_text()
    for setting in ('Type=oneshot','Nice=10','IOSchedulingClass=idle','TimeoutStartSec=3min'):
        assert setting in waiting
    assert 'waiting.py' in waiting
    waiting_timer=(DASH/'systemd/usage-waiting.timer').read_text()
    # A clock schedule, like the collector's. OnUnitActiveSec= alone never fires
    # when the service has not run yet (rollout step 4 runs --dry-run by hand,
    # not through the service), so the board would never update.
    assert 'OnCalendar=*:0/5' in waiting_timer and 'Persistent=true' in waiting_timer
    assert 'OnUnitActiveSec' not in waiting_timer
    nudge=(DASH/'systemd/usage-waiting-nudge.service').read_text()
    for setting in ('Type=oneshot','UMask=0077'):
        assert setting in nudge
    assert '/waiting_nudge.py' in nudge and '--dry-run' not in nudge
    nudge_timer=(DASH/'systemd/usage-waiting-nudge.timer').read_text()
    # Once a day on the clock; a machine off at 09:00 catches up at next start.
    assert 'OnCalendar=*-*-* 09:00' in nudge_timer and 'Persistent=true' in nudge_timer
    assert 'OnUnitActiveSec' not in nudge_timer


def test_t24_waiting_key_stays_on_its_request():
    """The read key is a header on /api/waiting only, never part of a URL (W19)."""
    text=(DASH/'static/app.js').read_text()
    assert "headers: { 'Authorization': 'Bearer ' + key }" in text
    # The read key stays on GET /api/waiting. The one other header is the action
    # key, a different credential, on POST /api/waiting/action only (plan U4).
    assert text.count('Authorization') == 2
    assert "'Authorization': 'Bearer ' + key" in text.split("'/api/waiting/action'", 1)[1].split('fetch(', 1)[0]
    assert 'api/waiting' in text
    for line in text.splitlines():
        if 'Authorization' in line or 'TASKS_KEY_NAME' in line or 'tasksKey' in line:
            assert '://' not in line and 'search' not in line and 'location' not in line
    assert "fetch('/api/summary'" in text and 'Authorization' not in text.split("fetch('/api/summary'", 1)[1].split('});', 1)[0]
