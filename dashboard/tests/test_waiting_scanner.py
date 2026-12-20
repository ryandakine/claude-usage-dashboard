"""Scanner tests for the waiting board (plan tests 1-17 and 31-35).

Every fixture is synthetic: temp git repos, fake git/gh/ledger programs first
on PATH, and a fake collector opener. Nothing here touches a real repo, the
network, or a real ledger.
"""
import hashlib
import io
import json
import os
import stat
import textwrap
import subprocess
from contextlib import redirect_stdout
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from dashboard import waiting as w


NOW = 1_765_850_000  # synthetic clock; nothing here depends on the wall clock
SINCE = NOW - 10 * 86400
SHA = 'a' * 40
SHA_B = 'b' * 40
ULID = '01ARZ3NDEKTSV4RRFFQ69G5FAV'


# --- fixtures ---------------------------------------------------------------

def script(directory, name, body):
    """An executable fake binary. It is Python so the tests need nothing else."""
    path = Path(directory) / name
    path.write_text('#!/usr/bin/env python3\n' + body)
    path.chmod(0o755)
    return path


def token_file(tmp_path, text='synthetic-test-secret'):
    path = tmp_path / 'token'
    path.write_text(text)
    path.chmod(0o600)
    return path


def config(tmp_path, **over):
    """A valid scanner config. Tests override only the keys they care about."""
    body = {
        'server': 'http://127.0.0.1:9',
        'token_file': str(token_file(tmp_path)),
        'host': 'laptop',
        'roots': [],
        'github': False,
        'send_text': True,
        'stale_days': 14,
        'old_days': 120,
        'interval_s': 300,
        'deadline_s': 90,
    }
    body.update(over)
    path = tmp_path / 'waiting.json'
    path.write_text(json.dumps(body))
    return path


def run(tmp_path, cfg, state=None, now=NOW, env=None):
    state = state or (tmp_path / 'state')
    output = io.StringIO()
    with redirect_stdout(output):
        code = w.main(['--config', str(cfg), '--state-dir', str(state), '--dry-run'], now=now, env=env)
    return code, json.loads(output.getvalue())


@pytest.fixture(autouse=True)
def isolated_git(tmp_path, monkeypatch):
    settings = {'HOME': str(tmp_path), 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null'}
    for key, value in settings.items():
        monkeypatch.setenv(key, value)
    # Runner builds a fresh environment. Apply the test isolation at the
    # subprocess boundary for git only, preserving W8 for gh and ledger.
    popen = subprocess.Popen

    def isolated(args, **kwargs):
        if Path(args[0]).name == 'git':
            kwargs['env'] = {**kwargs.get('env', os.environ), **settings}
        return popen(args, **kwargs)

    monkeypatch.setattr(subprocess, 'Popen', isolated)


@pytest.fixture
def posts(monkeypatch):
    requests = []

    def capture(request, timeout):
        assert request.get_method() == 'POST'
        assert request.selector == '/api/waiting/ingest'
        requests.append(json.loads(request.data))
        return io.BytesIO(b'{}')

    monkeypatch.setattr(w.collector, 'urlopen', capture)
    return requests


# --- real git repos (tests 1-7, 10) -----------------------------------------

def git(repo, *args, env=None):
    base = {'GIT_AUTHOR_NAME': 'Test', 'GIT_AUTHOR_EMAIL': 'test@example.com',
            'GIT_COMMITTER_NAME': 'Test', 'GIT_COMMITTER_EMAIL': 'test@example.com',
            'GIT_AUTHOR_DATE': str(SINCE), 'GIT_COMMITTER_DATE': str(SINCE)}
    if env:
        base.update(env)
    subprocess.run(['git', '-C', str(repo), *args], check=True, env={**os.environ, **base},
                   capture_output=True, text=True)


def commit(repo, name='file', text='one', message='subject line', when=None):
    (repo / name).write_text(text)
    git(repo, 'add', name)
    git(repo, 'commit', '-m', message, env={'GIT_COMMITTER_DATE': str(when or SINCE),
                                             'GIT_AUTHOR_DATE': str(when or SINCE)})


def repo_with_upstream(tmp_path, name='project', remote='https://github.com/example/project.git'):
    """A non-bare clone whose upstream is a bare repo, so ahead/behind is real.

    The fetch URL stays the local bare repo; only the push URL carries the
    canonical remote, so the scanner's identity is real and `git fetch` still works.
    """
    bare = tmp_path / (name + '.git')
    bare.mkdir()
    git(bare, 'init', '--bare', '-b', 'main')
    seed = tmp_path / (name + '-seed')
    git(tmp_path, 'init', '-b', 'main', str(seed))
    commit(seed, message='base')
    git(seed, 'remote', 'add', 'origin', str(bare))
    git(seed, 'push', '-u', 'origin', 'main')
    work = tmp_path / name
    git(tmp_path, 'clone', str(bare), str(work))
    return work, bare


def items(payload, kind):
    return [item for item in payload['items'] if item['kind'] == kind]


# 1. ahead and diverged
def test_1_ahead_and_diverged(tmp_path):
    work, bare = repo_with_upstream(tmp_path)
    commit(work, 'ahead', 'a', 'ahead subject', SINCE + 100)
    payload = scan_repo(tmp_path, work)
    branch = items(payload, 'branch')
    assert len(branch) == 1
    row = branch[0]
    assert row['repo'] == 'project'
    assert row['state'] == 'ahead' and row['group'] == 'ready'
    assert row['ahead'] == 1 and row['behind'] == 0
    assert row['sha'] == git_sha(work) and len(row['sha']) == 40
    assert row['subject'] == 'ahead subject'
    assert row['since'] == SINCE + 100

    other = tmp_path / 'other'
    git(tmp_path, 'clone', str(bare), str(other))
    commit(other, 'behind', 'b', 'behind subject', SINCE + 50)
    git(other, 'push', 'origin', 'main')
    git(work, 'fetch', 'origin')
    payload = scan_repo(tmp_path, work)
    row = items(payload, 'branch')[0]
    assert row['state'] == 'diverged' and row['group'] == 'look'
    assert row['ahead'] == 1 and row['behind'] == 1


def git_sha(repo):
    return subprocess.check_output(['git', '-C', str(repo), 'rev-parse', 'HEAD'], text=True).strip()


def scan_repo(tmp_path, work, **over):
    cfg = config(tmp_path, roots=[{'path': str(work), 'depth': 2}], **over)
    code, payload = run(tmp_path, cfg)
    assert code == 0, json.dumps(payload)[:1500]
    return payload


# 2. upstream deleted
def test_2_gone_never_ready(tmp_path):
    work, bare = repo_with_upstream(tmp_path)
    git(work, 'checkout', '-b', 'feat/x')
    commit(work, 'feat', 'f', 'feature')
    git(work, 'push', '-u', 'origin', 'feat/x')
    git(bare, 'update-ref', '-d', 'refs/heads/feat/x')
    git(work, 'fetch', 'origin', '--prune')
    payload = scan_repo(tmp_path, work)
    rows = [row for row in items(payload, 'branch') if row['branch'] == 'feat/x']
    assert len(rows) == 1
    assert rows[0]['state'] == 'gone' and rows[0]['group'] == 'look'


# 3. no upstream, no remote
def test_3_no_upstream_and_no_remote(tmp_path):
    work, _bare = repo_with_upstream(tmp_path)
    git(work, 'checkout', '-b', 'local-only')
    commit(work, 'local', 'l', 'only here')
    payload = scan_repo(tmp_path, work)
    rows = [row for row in items(payload, 'branch') if row['branch'] == 'local-only']
    assert len(rows) == 1 and rows[0]['state'] == 'no-upstream' and rows[0]['group'] == 'look'

    git(work, 'push', 'origin', 'local-only:local-only')
    git(work, 'fetch', 'origin')
    payload = scan_repo(tmp_path, work)
    assert not [row for row in items(payload, 'branch') if row['branch'] == 'local-only']

    lone = tmp_path / 'scratch'
    git(tmp_path, 'init', '-b', 'main', str(lone))
    commit(lone, message='scratch commit')
    payload = scan_repo(tmp_path, lone)
    repos = items(payload, 'repo')
    assert len(repos) == 1 and repos[0]['state'] == 'no-remote'
    assert items(payload, 'branch') == []


# 4. linked worktree scanned once
def test_4_worktree_once(tmp_path):
    work = tmp_path / 'project'
    git(tmp_path, 'init', '-b', 'main', str(work))
    commit(work, message='base')
    git(work, 'remote', 'add', 'origin', 'https://github.com/example/project.git')
    git(work, 'update-ref', 'refs/remotes/origin/main', 'HEAD')
    git(work, 'branch', 'side')
    linked = tmp_path / 'linked'
    git(work, 'worktree', 'add', str(linked), 'side')
    commit(linked, 'side', 's', 'side only')
    cfg = config(tmp_path, roots=[{'path': str(tmp_path), 'depth': 1}])
    code, payload = run(tmp_path, cfg)
    assert code == 0, json.dumps(payload)[:1500]
    side = [row for row in items(payload, 'branch') if row['branch'] == 'side']
    assert len(side) == 1
    assert payload['sources']['repos']['total'] == 1


# 5. two clones, one key; credentials never appear
def test_5_canonical_key_and_credential_canary(tmp_path):
    one = tmp_path / 'one'
    two = tmp_path / 'two'
    git(tmp_path, 'init', '-b', 'main', str(one))
    commit(one, message='same tip')
    git(tmp_path, 'clone', str(one), str(two))
    # A clone already has origin pointing at its source, so the canonical URL replaces it.
    git(one, 'remote', 'add', 'origin', 'git@GitHub.com:example/widget.git')
    git(two, 'remote', 'set-url', 'origin', 'https://user:s3cret@github.com/example/widget.git')
    git(one, 'update-ref', 'refs/remotes/origin/main', 'HEAD')
    for folder in (one, two):
        git(folder, 'checkout', '-b', 'local-only')
        commit(folder, 'extra', 'same', 'unpublished')
    assert git_sha(one) == git_sha(two)
    cfg = config(tmp_path, roots=[{'path': str(tmp_path), 'depth': 2}])
    code, payload = run(tmp_path, cfg)
    assert code == 0, json.dumps(payload)[:1500]
    text = json.dumps(payload)
    assert 's3cret' not in text and 'user:' not in text
    branches = [row for row in items(payload, 'branch') if row['state'] == 'no-upstream']
    assert len(branches) == 1
    assert branches[0]['repo'] == 'widget'
    assert len(branches[0]['locations']) == 2


# 6. skipped paths and skipped repo kinds
def test_6_skipped(tmp_path):
    root = tmp_path / 'root'
    root.mkdir()
    real = root / 'real'
    git(tmp_path, 'init', '-b', 'main', str(real))
    commit(real, message='real')
    git(real, 'remote', 'add', 'origin', 'https://github.com/example/real.git')
    nested = root / 'node_modules' / 'lib'
    git(tmp_path, 'init', '-b', 'main', str(nested))
    commit(nested, message='nested')
    skipped = root / 'skip-me'
    git(tmp_path, 'init', '-b', 'main', str(skipped))
    commit(skipped, message='skipped')
    outside = tmp_path / 'outside'
    git(tmp_path, 'init', '-b', 'main', str(outside))
    commit(outside, message='outside')
    (root / 'link').symlink_to(outside)
    sub = root / 'real' / 'sub'
    sub.mkdir()
    (sub / '.git').write_text('gitdir: ' + str(real / '.git' / 'modules' / 'sub') + '\n')
    shallow = root / 'shallow'
    git(tmp_path, 'clone', '--depth', '1', real.as_uri(), str(shallow))
    bare = root / 'bare.git'
    git(tmp_path, 'clone', '--bare', str(real), str(bare))
    cfg = config(tmp_path, roots=[{'path': str(root), 'depth': 3}], skip=[str(skipped)])
    code, payload = run(tmp_path, cfg)
    assert code == 0
    assert payload['sources']['repos']['skipped'] == 2
    assert payload['sources']['repos']['total'] == 3
    assert [row['repo'] for row in items(payload, 'repo')] == ['real']
    names = {row.get('repo') for row in payload['items']}
    assert 'lib' not in names and 'skip-me' not in names and 'outside' not in names
    assert 'sub' not in names and 'shallow' not in names and 'bare' not in names


def test_repo_root_with_nested_repos(tmp_path):
    root, _ = repo_with_upstream(tmp_path, 'root')
    parent = root
    for name in ('child', 'grandchild'):
        work, _ = repo_with_upstream(tmp_path, name)
        parent = work.rename(parent / name)
        git(parent, 'checkout', '-b', name + '-work')
        commit(parent, text=name)

    payload = scan_repo(tmp_path, root)
    source = payload['sources']['repos']
    assert source['total'] == source['scanned'] == 3
    assert {row['branch'] for row in items(payload, 'branch')} == {'child-work', 'grandchild-work'}


def test_broken_git_root_with_valid_nested_repo(tmp_path):
    root = tmp_path / 'broken'
    (root / '.git').mkdir(parents=True)
    child = root / 'child'
    git(tmp_path, 'init', '-b', 'main', str(child))
    commit(child)

    code, payload = run(tmp_path, config(tmp_path, roots=[{'path': str(root)}]))
    source = payload['sources']['repos']
    assert source['state'] == 'ok'
    assert code == 0
    assert source['total'] == source['scanned'] == 2
    assert source['skipped'] == 1
    assert [row['repo'] for row in items(payload, 'repo')] == ['child']


def test_valid_repo_common_dir_error(tmp_path, monkeypatch):
    root, _ = repo_with_upstream(tmp_path)
    original = w.Runner.run

    def fail_common_dir(self, program, args):
        if '--git-common-dir' in args:
            return None, 'exit'
        return original(self, program, args)

    monkeypatch.setattr(w.Runner, 'run', fail_common_dir)
    code, payload = run(tmp_path, config(tmp_path, roots=[{'path': str(root)}]))
    source = payload['sources']['repos']
    assert code == 1
    assert (source['state'], source['reason'], source['skipped']) == ('failed', 'git', 0)


# 7. detached HEAD
def test_7_detached(tmp_path):
    work, _bare = repo_with_upstream(tmp_path)
    tip = git_sha(work)
    git(work, 'checkout', '--detach', tip)
    payload = scan_repo(tmp_path, work)
    assert items(payload, 'branch') == []

    commit(work, 'orphan', 'o', 'only on HEAD', SINCE + 5)
    git(work, 'checkout', '--detach', 'HEAD')
    payload = scan_repo(tmp_path, work)
    detached = [row for row in items(payload, 'branch') if row['state'] == 'detached']
    assert len(detached) == 1
    assert detached[0]['sha'] == git_sha(work)


# --- fakes (tests 8, 9, 12, 31-35) ------------------------------------------

GIT_FAKE = textwrap.dedent('''
    import json, os, sys, time
    args = sys.argv[1:]
    here = os.path.dirname(os.path.realpath(sys.argv[0]))
    record = os.path.join(here, 'record')
    if os.path.isfile(record):
        with open(record, 'a') as fh:
            fh.write(json.dumps({'args': args, 'env': dict(os.environ)}) + '\\n')
    folder = args[1]
    assert args[0] == '-C'
    args = args[2:]
    scripted = os.path.join(here, 'git.jsonl')
    if os.path.isfile(scripted):
        for line in open(scripted):
            rule = json.loads(line)
            if args[:len(rule['args'])] == rule['args'] and rule.get('folder', folder) == folder:
                if rule.get('sleep'):
                    time.sleep(rule['sleep'])
                sys.stdout.write(rule.get('out', ''))
                sys.stderr.write(rule.get('err', ''))
                sys.exit(rule.get('code', 0))
    if args[:2] == ['rev-parse', '--is-shallow-repository']:
        print('false')
    elif args[:2] == ['rev-parse', '--is-bare-repository']:
        print('false')
    elif '--git-common-dir' in args:
        print(os.path.join(folder, '.git'))
    elif args[:1] == ['for-each-ref']:
        print('\\0'.join(['refs/heads/main', 'origin/main', '[ahead 1]', '', '', 'a' * 40, '1764986000', 'kept']))
    elif args[:2] == ['remote', '-v']:
        print('')
    elif args[:3] == ['worktree', 'list', '--porcelain']:
        print('worktree /tmp/fake\\0HEAD abc\\0\\0', end='')
    elif args[:1] == ['rev-list']:
        print('0')
    sys.exit(0)
''')


def test_8_hang_keeps_last_good_and_cursor_covers_all(tmp_path):
    """A hanging git is killed; repos not reached keep their last good items."""
    bindir = tmp_path / 'bin'
    bindir.mkdir()
    script(bindir, 'git', GIT_FAKE)
    repos = []
    for index in range(3):
        folder = tmp_path / ('repo' + str(index))
        folder.mkdir()
        (folder / '.git').mkdir()
        repos.append(folder)
    rules = bindir / 'git.jsonl'
    cfg = config(tmp_path, roots=[{'path': str(tmp_path), 'depth': 1}], deadline_s=10, interval_s=300)
    env = dict(os.environ, PATH=str(bindir) + os.pathsep + os.environ['PATH'])
    state = tmp_path / 'state'
    settings = w.load_config(cfg)
    good = w.scan(settings, state, NOW, env)
    assert len(items(good, 'branch')) == 3
    record = bindir / 'record'
    record.touch()
    settings['deadline_s'] = 1
    seen = set()
    for index in range(len(repos)):
        following = repos[(index + 1) % len(repos)]
        rules.write_text(json.dumps({'args': ['for-each-ref'], 'folder': str(following), 'sleep': 30}))
        start = time.monotonic()
        partial = w.scan(settings, state, NOW, env)
        assert 1 <= time.monotonic() - start < 2
        source = partial['sources']['repos']
        assert (source['state'], source['reason'], source['scanned']) == ('partial', 'deadline', 1)
        assert sorted(items(partial, 'branch'), key=lambda r: r['key']) == sorted(
            items(good, 'branch'), key=lambda r: r['key'])
        saved = w._load_state(state)
        assert saved['cursor'] == str(following)
        calls = [json.loads(line)['args'] for line in record.read_text().splitlines()]
        completed = [args[1] for args in calls if args[2] == 'worktree']
        assert completed == list(map(str, repos[:index + 1]))
        seen.update(completed)
    assert seen == set(map(str, repos))


def test_8_git_call_timeout(tmp_path, monkeypatch):
    monkeypatch.setattr(w, 'CALL_TIMEOUT_S', 0.3)
    program = script(tmp_path, 'git', 'import time; time.sleep(30)')
    start = time.monotonic()
    runner = w.Runner({'git': str(program)}, w.child_env(), start + 5)
    assert runner.run('git', ['remote', '-v']) == (None, 'timeout')
    assert time.monotonic() - start < 2


# 9. GitHub searches, truncation, failure, checks
GH_FAKE = textwrap.dedent('''
    import json, os, sys
    args = sys.argv[1:]
    here = os.path.dirname(os.path.realpath(sys.argv[0]))
    record = os.path.join(here, 'record')
    if os.path.isfile(record):
        with open(record, 'a') as fh:
            fh.write(json.dumps({'args': args, 'env': dict(os.environ)}) + '\\n')
    scripted = os.path.join(here, 'gh.json')
    if os.path.isfile(scripted):
        data = json.load(open(scripted))
        key = ' '.join(args)
        for prefix, reply in data.items():
            if key.startswith(prefix):
                if isinstance(reply, str):
                    sys.stderr.write(reply)
                    sys.exit(1)
                json.dump(reply, sys.stdout)
                sys.exit(0)
    sys.exit(1)
''')


def pr(number, title='a title', created=None, updated=None, draft=False):
    created = created or datetime.fromtimestamp(SINCE, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    updated = updated or datetime.fromtimestamp(NOW - 86400, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    return {'repository': {'name': 'dashboard', 'nameWithOwner': 'example/dashboard'},
            'number': number, 'title': title, 'url': 'https://github.com/example/dashboard/pull/' + str(number),
            'createdAt': created, 'updatedAt': updated, 'isDraft': draft}


def gh_config(tmp_path, replies, **over):
    bindir = tmp_path / 'bin'
    bindir.mkdir(exist_ok=True)
    script(bindir, 'gh', GH_FAKE)
    (bindir / 'gh.json').write_text(json.dumps(replies))
    cfg = config(tmp_path, github=True, **over)
    return cfg, {'PATH': str(bindir)}


def test_9_github(tmp_path, monkeypatch):
    shared = pr(12, 'shared title')
    replies = {
        'search prs --author @me': [shared, pr(3), pr(4, draft=True)],
        'search prs --review-requested @me': [shared],
        'search prs --assignee @me': [],
        'pr checks https://github.com/example/dashboard/pull/3 ': [{'bucket': 'pending'}, {'bucket': 'fail'}],
        'pr checks': [{'bucket': 'pending'}, {'bucket': 'pass'}],
    }
    cfg, env = gh_config(tmp_path, replies)
    code, payload = run(tmp_path, cfg, env=env)
    assert code == 0
    rows = items(payload, 'pr')
    assert payload['sources']['github']['truncated'] is False
    assert len(rows) == 3
    failed = next(row for row in rows if row['number'] == 3)
    assert (failed['checks'], failed['group']) == ('fail', 'blocked')
    assert next(row for row in rows if row['draft'])['group'] == 'blocked'
    one = next(row for row in rows if row['number'] == 12)
    assert sorted(one['reasons']) == ['author', 'review-requested']
    assert one['checks'] == 'pending' and one['group'] == 'ready'

    many = [pr(index, updated='2020-01-01T00:00:00Z') for index in range(1, 202)]
    replies = {key: many for key in (
        'search prs --author @me', 'search prs --review-requested @me', 'search prs --assignee @me')}
    replies['pr checks'] = [{'bucket': 'pass'}]
    cfg, env = gh_config(tmp_path, replies)
    _code, payload = run(tmp_path, cfg, env=env)
    assert payload['sources']['github']['truncated'] is True

    cfg, env = gh_config(tmp_path, {'search prs': 'boom'})
    state = tmp_path / 'state-fail'
    kept = pr_item(12)
    w._save_state(state, {'sources': sources(), 'items': [kept]})
    for missing in (False, True):
        with monkeypatch.context() as patch:
            if missing:
                patch.setattr(w, 'find_programs', lambda env: {})
            code, payload = run(tmp_path, cfg, state, env=env)
        assert code == 1 and payload['sources']['github']['state'] == 'failed'
        assert items(payload, 'pr') == [kept]

    old = pr(9, created=datetime.fromtimestamp(NOW - 40 * 86400, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
             updated=datetime.fromtimestamp(NOW - 31 * 86400, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'))
    replies = {'search prs --author @me': [old], 'search prs --review-requested @me': [],
               'search prs --assignee @me': []}
    cfg, env = gh_config(tmp_path, replies)
    _code, payload = run(tmp_path, cfg, env=env)
    assert items(payload, 'pr')[0]['checks'] == 'unread'


def pr_item(number):
    return {'kind': 'pr', 'key': 'abcdef0123456789', 'group': 'ready', 'repo': 'dashboard',
            'owner': 'example', 'number': number, 'url': 'https://github.com/example/dashboard/pull/' + str(number),
            'title': 'kept', 'since': SINCE, 'draft': False, 'checks': 'pass', 'reasons': ['author']}


# 10. deploys
def test_10_deploy(tmp_path):
    work, bare = repo_with_upstream(tmp_path, 'site', 'https://github.com/example/site.git')
    deployed = tmp_path / 'site-prod'
    git(tmp_path, 'clone', str(bare), str(deployed))
    for index in range(4):
        commit(work, 'more' + str(index), 'x', 'merged ' + str(index), SINCE + 1000 + index)
    git(work, 'push', 'origin', 'main')
    git(deployed, 'fetch', 'origin')
    cfg = config(tmp_path, deploys=[{'name': 'site', 'checkout': str(deployed)}])
    code, payload = run(tmp_path, cfg)
    assert code == 0
    rows = items(payload, 'deploy')
    assert len(rows) == 1 and rows[0]['behind'] == 4 and rows[0]['group'] == 'ready'

    git(deployed, 'merge', '--ff-only', '@{u}')
    _code, payload = run(tmp_path, cfg)
    assert items(payload, 'deploy') == []

    cfg = config(tmp_path, deploys=[{'name': 'site', 'checkout': str(tmp_path / 'missing')}])
    code, payload = run(tmp_path, cfg)
    assert code == 1
    assert payload['sources']['deploys']['state'] == 'failed'


# 11. flagged files
def test_11_flagged(tmp_path):
    notes = tmp_path / 'STATUS.md'
    notes.write_text(textwrap.dedent('''
        # Status
        ## Other
        - **2025-12-01** not this one
        ## Waiting on Owner
        - **2025-12-01** first item with a long enough stem that survives later edits here
        - second item has no date at all and should sort last
        ## Next
        - **2025-12-02** after the heading
    '''))
    cfg = config(tmp_path, flagged=[{'file': '~/STATUS.md', 'heading': 'Waiting on Owner'}])
    code, payload = run(tmp_path, cfg)
    assert code == 0
    rows = items(payload, 'flagged')
    assert [row['title'].split()[0] for row in rows] == ['first', 'second']
    assert rows[0]['since'] and rows[1]['since'] is None
    first_key = rows[0]['key']
    text = notes.read_text().replace('survives later edits here', 'SURVIVES LATER EDITS HERE')
    notes.write_text(text)
    _code, payload = run(tmp_path, cfg)
    assert items(payload, 'flagged')[0]['key'] == first_key

    notes.write_text('## Waiting on Owner\n\n## Next\n')
    _code, payload = run(tmp_path, cfg)
    assert items(payload, 'flagged') == []
    assert payload['sources']['flagged']['state'] == 'ok'

    cfg = config(tmp_path, flagged=[{'file': str(notes), 'heading': 'Missing Heading'}])
    code, payload = run(tmp_path, cfg)
    assert code == 1
    assert any(row['kind'] == 'error' and row['reason'] == 'heading' for row in payload['items'])

    cfg = config(tmp_path, flagged=[{'file': str(tmp_path / 'nope.md'), 'heading': 'Waiting on Owner'}])
    code, payload = run(tmp_path, cfg)
    assert code == 1
    assert any(row['reason'] == 'file' for row in payload['items'])


# 12. child environment
def test_12_child_env(tmp_path):
    bindir = tmp_path / 'bin'
    bindir.mkdir()
    record = bindir / 'record'
    body = textwrap.dedent('''
        import json, os, sys
        here = os.path.dirname(os.path.realpath(sys.argv[0]))
        record = os.path.join(here, 'record')
        with open(record, 'a') as fh:
            fh.write(json.dumps(dict(os.environ, program=os.path.basename(sys.argv[0]))) + '\\n')
        if os.path.basename(sys.argv[0]) == 'git':
            print('false' if 'is-' in ' '.join(sys.argv) else '')
        sys.exit(0)
    ''')
    script(bindir, 'git', body)
    script(bindir, 'gh', body)
    script(bindir, 'ledger', body)
    folder = tmp_path / 'repo'
    folder.mkdir()
    (folder / '.git').mkdir()
    cfg = config(tmp_path, roots=[{'path': str(tmp_path), 'depth': 1}], github=True,
                 ledger={'command': str(bindir / 'ledger')})
    parent = {'PATH': str(bindir), 'GIT_DIR': '/tmp/not-this',
              'GH_TOKEN': 'ghp_should_not_pass', 'GH_HOST': 'evil.example', 'SECRET': 'nope'}
    w.main(['--config', str(cfg), '--state-dir', str(tmp_path / 'state'), '--dry-run'], now=NOW, env=parent)
    seen = [json.loads(line) for line in record.read_text().splitlines()]
    assert seen
    for child in seen:
        assert 'GIT_DIR' not in child and 'GH_TOKEN' not in child and 'SECRET' not in child
        assert child.get('GH_HOST') == 'github.com'
        assert child.get('GIT_ALLOW_PROTOCOL') == ''
        if child.pop('program') == 'git':
            assert child.pop('GIT_CONFIG_GLOBAL') == '/dev/null'
            assert child.pop('GIT_CONFIG_NOSYSTEM') == '1'
            assert child['HOME'] == str(tmp_path)
        assert set(child) <= {'PATH', 'HOME', 'LANG', 'GIT_OPTIONAL_LOCKS', 'GIT_TERMINAL_PROMPT',
                              'GIT_PROTOCOL_FROM_USER', 'GIT_ALLOW_PROTOCOL', 'GH_PROMPT_DISABLED',
                              'GH_HOST'}


# 13. size
def test_13_size(tmp_path):
    rows = []
    for index in range(1000):
        group = ('ready', 'blocked', 'look')[index % 3]
        rows.append({'kind': 'branch', 'key': format(index, '016x'), 'group': group, 'repo': 'repo',
                     'branch': 'b' + str(index), 'state': 'ahead', 'sha': SHA, 'ahead': 1, 'behind': 0,
                     'subject': '雪' * 400, 'since': NOW - index, 'location': '~/repo'})
    payload = w.assemble(config_obj(), rows, sources(), now=NOW, budget=192 * 1024)
    assert len(w.dumps(payload).encode()) <= 192 * 1024
    for group in ('ready', 'blocked', 'look'):
        kept = sum(row.get('group') == group for row in payload['items'])
        assert kept >= 20
        assert payload['not_shown'][group] == sum(row['group'] == group for row in rows) - kept
    assert sum(payload['not_shown'].values()) == 1000 - sum(1 for row in payload['items'] if row['kind'] != 'error')


def config_obj(**over):
    body = {'server': 'http://127.0.0.1:9', 'host': 'laptop', 'roots': [], 'github': False,
            'send_text': True, 'stale_days': 14, 'old_days': 120, 'interval_s': 300, 'deadline_s': 90}
    body.update(over)
    return body


def sources():
    base = {name: {'state': 'ok', 'last_ok': NOW, 'reason': None}
            for name in ('github', 'repos', 'deploys', 'flagged', 'ledger')}
    base['github']['truncated'] = False
    base['repos'].update(scanned=0, total=0, skipped=0)
    return base


# 14. validator turns one bad item into an error and still sends
def test_14_validator(tmp_path, posts):
    good = pr_item(4)
    bad = [dict(good, key='a' * 17), dict(good, url='https://example.com/x'),
           dict(good, kind='nope'), dict(good, since=NOW + 99999), dict(good, since=float('nan'))]
    cfg = w.load_config(config(tmp_path))
    for row in bad:
        result = w.assemble(cfg, [row], sources(), now=NOW)
        assert [r['kind'] for r in result['items']] == ['error']
    payload = w.assemble(cfg, [good, *bad], sources(), now=NOW)
    assert items(payload, 'pr') == [good] and len(items(payload, 'error')) == 5
    assert w.send(cfg, payload) == 0
    assert posts == [payload]


# 15. bad config
def test_15_bad_config(tmp_path):
    for bad in ({'extra': True}, {'stale_days': 120, 'old_days': 120}):
        cfg = config(tmp_path, **bad)
        code, payload = run(tmp_path, cfg)
        assert code == 1
        assert [row['reason'] for row in payload['items']] == ['config']


# 16. send_text off
def test_16_no_text(tmp_path):
    work, _bare = repo_with_upstream(tmp_path)
    commit(work, 'ahead', 'a', 'secret subject')
    notes = tmp_path / 'STATUS.md'
    notes.write_text('## Waiting on Owner\n- **2025-12-01** private words\n')
    cfg, env = gh_config(tmp_path, {'search prs': [pr(1)], 'pr checks': []},
                         roots=[{'path': str(work)}], send_text=False,
                         flagged=[{'file': str(notes), 'heading': 'Waiting on Owner'}])
    code, payload = run(tmp_path, cfg, env=env)
    assert code == 0 and items(payload, 'pr')
    text = json.dumps(payload)
    assert items(payload, 'branch') and items(payload, 'flagged')
    assert 'secret subject' not in text and 'private words' not in text
    for row in payload['items']:
        assert 'title' not in row and 'subject' not in row and 'headline' not in row


# 17. lock
def test_17_lock(tmp_path, monkeypatch):
    cfg = config(tmp_path)
    state = tmp_path / 'state'
    state.mkdir()
    order = []

    def held(_config, _state, _now, _env):
        order.append('scanned')
        return {'version': 1, 'items': []}

    monkeypatch.setattr(w, 'scan', held)
    lock = (state / 'waiting.lock').open('a')
    import fcntl
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        args = ['--config', str(cfg), '--state-dir', str(state)]
        assert w.main([*args, '--dry-run'], now=NOW) == 0
        code = w.main(args, now=NOW)
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()
    assert code == 0 and order == []


# --- ledger (31-35) ----------------------------------------------------------

def ledger_row(item_id, bucket, title, stale=False, claim=None, tags=None):
    return {'id': item_id, 'kind': 'ask', 'text': title, 'bucket': bucket, 'stale': stale,
            'project': 'example-app', 'due': '2026-12-20', 'overdue': False, 'rank': None,
            'tags': tags or [], 'claim': claim,
            'ts': datetime.fromtimestamp(SINCE, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}


LEDGER = {
    'counts': {'working': 1, 'needs-you': 1, 'unsorted': 1, 'ideas': 1, 'later': 2, 'done-ish': 1},
    'stale_later': 1,
    'buckets': {
        'working': [ledger_row('01ARZ3NDEKTSV4RRFFQ69G5FAV', 'working', 'claim work', stale=False)],
        'needs-you': [ledger_row('01ARZ3NDEKTSV4RRFFQ69G5FAW', 'needs-you', 'please review')],
        'unsorted': [ledger_row('01ARZ3NDEKTSV4RRFFQ69G5FAX', 'unsorted', 'loose end')],
        'ideas': [ledger_row('01ARZ3NDEKTSV4RRFFQ69G5FAY', 'ideas', 'IDEA: tune it')],
        'later': [ledger_row('01ARZ3NDEKTSV4RRFFQ69G5FAZ', 'later', 'soon', stale=False),
                  ledger_row('01ARZ3NDEKTSV4RRFFQ69G5FB0', 'later', 'ancient', stale=True)],
        'done-ish': [ledger_row('01ARZ3NDEKTSV4RRFFQ69G5FB1', 'done-ish', 'probably done')],
    },
}


def ledger_config(tmp_path, document, **over):
    bindir = tmp_path / 'bin'
    bindir.mkdir(exist_ok=True)
    body = textwrap.dedent('''
        import json, os, sys
        here = os.path.dirname(os.path.realpath(sys.argv[0]))
        record = os.path.join(here, 'record')
        if os.path.isfile(record):
            with open(record, 'a') as fh:
                fh.write(json.dumps({'args': sys.argv[1:], 'env': dict(os.environ)}) + '\\n')
        mode = open(os.path.join(here, 'mode')).read().strip() if os.path.isfile(os.path.join(here, 'mode')) else 'ok'
        if mode == 'hang':
            import time; time.sleep(30)
        if mode == 'exit':
            sys.exit(1)
        if mode == 'text':
            sys.stdout.write('not json')
            sys.exit(0)
        if mode == 'legacy' and '--detail-clip' in sys.argv: sys.exit(2)
        if mode == 'big':
            sys.stdout.write('x' * (16 * 1024 * 1024 + 10))
            sys.exit(0)
        json.dump(json.load(open(os.path.join(here, 'ledger.json'))), sys.stdout)
    ''')
    program = script(bindir, 'ledger', body)
    (bindir / 'ledger.json').write_text(json.dumps(document))
    (bindir / 'mode').write_text('ok')
    cfg = config(tmp_path, ledger={'command': str(program)}, **over)
    env = {'PATH': str(bindir)}
    return cfg, env


def test_31_ledger_groups_and_budget(tmp_path):
    cfg, env = ledger_config(tmp_path, LEDGER)
    code, payload = run(tmp_path, cfg, env=env)
    assert code == 0
    rows = items(payload, 'ledger')
    groups = {row['id']: row['group'] for row in rows}
    assert groups[ULID] == 'working'
    assert 'needs-work' in groups.values() and 'unsorted' not in groups.values()
    later = [row for row in rows if row['group'] == 'later']
    assert len(later) == 2 and any(row['stale'] for row in later)
    assert payload['sources']['ledger']['stale_later'] == 1
    assert payload['sources']['ledger']['counts']['needs-work'] == 1
    ranks = [row['rank'] for row in rows if row['group'] == 'later']
    assert ranks == [0, 1]
    fresh = ledger_row(ULID, 'later', 'fresh')
    batch = [fresh] + [ledger_row(f'{index:026d}', 'later', '雪' * 120, stale=True)
                       for index in range(1000)]
    for count, drop in ((400, False), (1000, True)):
        payload = w.assemble(config_obj(), [], sources(), now=NOW, budget=192 * 1024, ledger_rows=batch[:count])
        assert len(w.dumps(payload).encode()) <= 192 * 1024
        kept = items(payload, 'ledger')
        assert len(kept) >= 20 and kept[0]['id'] == ULID
        assert all(a['rank'] < b['rank'] for a, b in zip(kept, kept[1:]))
        assert payload['not_shown']['later'] == count - len(kept)
        if drop:
            assert len(kept) < count and all('title' not in row for row in kept[1:])
        else:
            assert len(kept) == count and kept[0]['title'] == 'fresh'
            assert 'title' not in kept[1]


# 32. ledger failures keep last good and do not block git
def test_32_ledger_failures(tmp_path, monkeypatch):
    monkeypatch.setattr(w, 'CALL_TIMEOUT_S', 0.5)
    work, _bare = repo_with_upstream(tmp_path)
    commit(work, 'ahead', 'a', 'still sent')
    roots = [{'path': str(work), 'depth': 2}]
    cfg, env = ledger_config(tmp_path, LEDGER, roots=roots)
    state = tmp_path / 'state'
    good = w.scan(w.load_config(cfg), state, NOW, os.environ)
    assert items(good, 'ledger')
    for mode, reason in (('missing', 'missing'), ('exit', 'exit'), ('hang', 'timeout'),
                         ('text', 'invalid'), ('big', 'too-big')):
        cfg, env = ledger_config(tmp_path, LEDGER, roots=roots)
        (tmp_path / 'bin' / 'mode').write_text(mode)
        if mode == 'missing':
            cfg = config(tmp_path, roots=roots,
                         ledger={'command': str(tmp_path / 'bin' / 'no-such-ledger')})
        code, payload = run(tmp_path, cfg, state=state, env=env)
        assert items(payload, 'ledger') == items(good, 'ledger')
        assert payload['sources']['ledger']['state'] == 'failed'
        assert payload['sources']['ledger']['reason'] == reason
        assert any(row['kind'] == 'branch' for row in payload['items'])
        assert code == 1


# 33. bad rows, clipping, bad claims
def test_33_ledger_row_rules(tmp_path, monkeypatch):
    document = {'counts': {'working': 0, 'needs-you': 3, 'unsorted': 0, 'ideas': 0, 'later': 0, 'done-ish': 0},
                'stale_later': 0, 'buckets': {'needs-you': [
                    ledger_row('not-a-ulid', 'needs-you', 'bad id'),
                    {**ledger_row('01ARZ3NDEKTSV4RRFFQ69G5FB2', 'needs-you', 'bad bucket'), 'bucket': 'nope'},
                ]}}
    for index, bad in enumerate(({'host': 'bad host'}, {'session': 'no-session'},
                                 {'since': '2026-12-01T00:00:00Z'})):
        claim = {'host': 'laptop', 'session': 'abcd', 'since': '2025-12-01T00:00:00Z', **bad}
        document['buckets']['needs-you'].append(ledger_row(f'{index:026d}', 'needs-you', '雪' * 5000, claim=claim))
    document['counts']['needs-you'] = 5
    cfg, env = ledger_config(tmp_path, document)
    code, payload = run(tmp_path, cfg, env=env)
    assert code == 1  # dry-run reports any error (section 4.2)
    errors = [row for row in payload['items'] if row['kind'] == 'error' and row['source'] == 'ledger']
    assert len(errors) == 2
    kept = items(payload, 'ledger')
    assert len(kept) == 3 and all(row['claim'] is None for row in kept)
    assert kept[0]['title'] == '雪' * 120
    assert payload['sources']['ledger']['bad_claims'] == 3
    requests = []

    def capture(request, timeout):
        requests.append(request)
        return io.BytesIO(b'{}')

    monkeypatch.setattr(w.collector, 'urlopen', capture)
    assert w.main(['--config', str(cfg), '--state-dir', str(tmp_path / 'state')], now=NOW, env=env) == 0
    assert len(requests) == 1 and requests[0].get_method() == 'POST'
    assert requests[0].selector == '/api/waiting/ingest'
    posted = json.loads(requests[0].data)
    assert items(posted, 'ledger') == kept and len(items(posted, 'error')) == 2


# 34. text privacy
def test_34_ledger_text(tmp_path):
    row = ledger_row(ULID, 'needs-you', 'family detail', tags=['private'])
    plain = ledger_row('01ARZ3NDEKTSV4RRFFQ69G5FB4', 'needs-you', 'ordinary title')
    for entry in (row, plain):
        entry['claim'] = {'host': 'laptop', 'session': 'abcd', 'since': entry['ts'], 'note': entry['text'] + ' note'}
    document = {'buckets': {'needs-you': [row, plain]}, 'counts': {'needs-you': 2}, 'stale_later': 0}
    for send_text in (False, True):
        cfg, env = ledger_config(tmp_path, document, send_text=send_text)
        code, payload = run(tmp_path, cfg, env=env)
        assert code == 0
        private, ordinary = items(payload, 'ledger')
        assert private['id'] == ULID and ordinary['id'] == plain['id']
        assert private['claim'] and ordinary['claim']
        for hidden in ([private] if send_text else [private, ordinary]):
            assert 'title' not in hidden and 'note' not in hidden['claim']
        assert 'family detail' not in w.dumps(payload)
        if send_text:
            assert ordinary['title'] == 'ordinary title' and ordinary['claim']['note'] == 'ordinary title note'
        else:
            assert 'ordinary title' not in w.dumps(payload)


# 35. ledger environment
def test_35_ledger_env(tmp_path):
    record = tmp_path / 'bin' / 'record'
    cfg, env = ledger_config(tmp_path, LEDGER)
    record.touch()
    env = dict(env, SECRET='nope', GH_TOKEN='ghp_nope', GIT_DIR='/tmp/x')
    w.main(['--config', str(cfg), '--state-dir', str(tmp_path / 'state'), '--dry-run'], now=NOW, env=env)
    seen = [json.loads(line) for line in record.read_text().splitlines()]
    assert seen
    for child in seen:
        assert child['args'] == ['board', '--json', '--clip', '160', '--detail-clip', '4000'] and child['env']
    env_rows = [row['env'] for row in seen if 'env' in row]
    for child in env_rows:
        assert 'SECRET' not in child and 'GH_TOKEN' not in child and 'GIT_DIR' not in child
        assert set(child) <= {'PATH', 'HOME', 'LANG', 'GIT_OPTIONAL_LOCKS', 'GIT_TERMINAL_PROMPT',
                              'GIT_PROTOCOL_FROM_USER', 'GIT_ALLOW_PROTOCOL', 'GH_PROMPT_DISABLED',
                              'GH_HOST'}


@pytest.mark.parametrize('target', ['--quiet', '--left-right', '--contains', '--not'])
def test_inner_timeout(tmp_path, monkeypatch, target):
    work, _ = repo_with_upstream(tmp_path)
    commit(work, 'ahead')
    cfg = w.load_config(config(tmp_path, roots=[{'path': str(work)}]))
    good = w.scan(cfg, tmp_path, NOW, os.environ)
    assert items(good, 'branch')
    original = w.Runner.run
    hit = []

    def interrupt(self, program, args):
        if target in args:
            hit.append(target)
            return None, 'timeout'
        if 'for-each-ref' in args:
            push = '' if target == '--not' else 'refs/remotes/other/main'
            line = '\0'.join(['refs/heads/main', '', '', push, '', SHA, str(SINCE), 'new'])
            return line + '\nrefs/remotes/other/main\0' + SHA_B, None
        if '--quiet' in args:
            return SHA_B, None
        return original(self, program, args)

    monkeypatch.setattr(w.Runner, 'run', interrupt)
    result = w.scan(cfg, tmp_path, NOW + 1, os.environ)
    assert hit
    source = result['sources']['repos']
    assert (source['state'], source['scanned'], source['last_ok']) == ('partial', 0, NOW)
    assert result['items'] == good['items']


def test_flag_encoding(tmp_path, posts):
    (tmp_path / 'flags').write_bytes(b'\xff')
    cfg = config(tmp_path, flagged=[{'file': str(tmp_path / 'flags'), 'heading': 'X'}])
    assert w.main(['--config', str(cfg), '--state-dir', str(tmp_path)], now=NOW) == 0
    assert items(posts[0], 'error')[0]['reason'] == 'file'


@pytest.mark.parametrize('bad', [{'stale_later': 'x'}, {'counts': {'later': True}},
                                 {'buckets': {'later': [dict(ledger_row(ULID, 'later', 'x'), tags=1)]}}])
def test_bad_ledger_types(tmp_path, posts, bad):
    cfg, env = ledger_config(tmp_path, {**LEDGER, **bad})
    assert w.main(['--config', str(cfg), '--state-dir', str(tmp_path)], now=NOW, env=env) == 0
    source = posts[0]['sources']['ledger']
    assert (source['state'], source['reason']) == ('failed', 'invalid')


@pytest.mark.parametrize('name,field,value', [
    ('github', 'last_ok', 'omit'), ('flagged', 'reason', 'git'), ('deploys', 'extra', 0),
    ('repos', 'reason', 'gh'), ('github', 'reason', 'file'), ('ledger', 'reason', 'git'),
    ('ledger', 'counts', {}), ('ledger', 'counts', dict.fromkeys(w.core.BOARD_LEDGER_GROUPS, -1)),
    ('ledger', 'bad_claims', True), ('ledger', 'stale_later', -1),
    (None, 'old_days', 3651), (None, 'stale_days', 0), (None, 'old_days', 14),
    (None, 'stale_days', 366)])
def test_board_schema(name, field, value):
    payload = w.assemble(config_obj(old_days=500), [], sources(), now=NOW)
    obj = payload['sources'][name] if name else payload
    if value == 'omit':
        del obj[field]
    else:
        obj[field] = value
    with pytest.raises(ValueError):
        w.core.validate_board(payload, NOW)


def test_error_budget():
    payload = w.assemble(config_obj(), [w._error('ledger', 'invalid') for _ in range(3000)], sources(), now=NOW)
    assert len(w.dumps(payload).encode()) <= 192 * 1024
    assert len(items(payload, 'error')) == 50 and payload['not_shown']['errors'] == 2950


def test_merged_counts():
    first = dict(kind='branch', key=SHA[:16], location='~/a', ahead=2, behind=0, state='ahead', group='ready')
    second = dict(first, location='~/b', ahead=1, behind=3, state='diverged', group='look')
    row, = w._merge([first, second])
    assert (row['ahead'], row['behind'], row['state'], row['group']) == (2, 3, 'diverged', 'look')


def test_checks_once(tmp_path):
    cfg, env = gh_config(tmp_path, {'search prs': [pr(1)], 'pr checks': []})
    record = tmp_path / 'bin' / 'record'
    record.touch()
    code, payload = run(tmp_path, cfg, env=env)
    assert code == 0 and len(items(payload, 'pr')) == 1
    assert sum(json.loads(line)['args'][:2] == ['pr', 'checks'] for line in record.read_text().splitlines()) == 1


def test_deploy_log_failure(tmp_path):
    script(tmp_path, 'git', GIT_FAKE)
    (tmp_path / 'git.jsonl').write_text('\n'.join(map(json.dumps, [
        {'args': ['rev-list'], 'out': '2'}, {'args': ['log'], 'code': 1}])))
    cfg = config(tmp_path, deploys=[{'name': 'site', 'checkout': '~'}])
    code, payload = run(tmp_path, cfg, env={'PATH': str(tmp_path)})
    source = payload['sources']['deploys']
    assert code == 1 and (source['state'], source['reason']) == ('failed', 'git')


def test_trailing_slash(tmp_path, posts):
    cfg = w.load_config(config(tmp_path))
    assert w.send(dict(cfg, server=cfg['server'] + '/'), {}) == 0 and posts == [{}]


def test_url_first(tmp_path, monkeypatch, posts):
    cfg = w.load_config(config(tmp_path))
    monkeypatch.setattr(w.collector, 'read_token', lambda path: pytest.fail('token read'))
    assert w.send(dict(cfg, server='http://example.com'), {}) == 0 and posts == []


def test_unreadable_token(tmp_path, posts):
    cfg = config(tmp_path, token_file=str(tmp_path / 'absent'))
    assert w.main(['--config', str(cfg), '--state-dir', str(tmp_path)], now=NOW) == 0
    assert posts == [] and w._load_state(tmp_path)['sources']['repos']['state'] == 'ok'


def test_scan_clock(tmp_path, monkeypatch, posts):
    cfg = config(tmp_path, flagged=[{'file': '~/flags', 'heading': 'X'}])
    clock = [NOW]
    monkeypatch.setattr(w.time, 'time', lambda: clock[0])

    def during_scan(entry):
        clock[0] += 1
        return [dict(kind='flagged', key=SHA[:16], group='ready', since=clock[0])], None

    monkeypatch.setattr(w, 'scan_flagged', during_scan)
    assert w.main(['--config', str(cfg), '--state-dir', str(tmp_path)]) == 0
    assert items(posts[0], 'flagged')[0]['since'] == NOW + 1


@pytest.mark.parametrize('host', ['laptop', 'bad host'])
def test_config_post(tmp_path, posts, host):
    cfg = config(tmp_path, stale_days=0, host=host)
    w.main(['--config', str(cfg), '--state-dir', str(tmp_path)], now=NOW)
    payload, = posts
    w.core.validate_board(payload, NOW)
    assert payload['host'] == ('laptop' if host == 'laptop' else 'unknown')
    assert all(src['state'] == 'failed' for src in payload['sources'].values())
    assert [(row['kind'], row['reason']) for row in payload['items']] == [('error', 'config')]


def test_current_ref(tmp_path, monkeypatch):
    work, _ = repo_with_upstream(tmp_path)
    original = w.Runner.run
    calls = []

    def record(self, program, args):
        calls.append(args)
        return original(self, program, args)

    monkeypatch.setattr(w.Runner, 'run', record)
    assert not scan_repo(tmp_path, work)['items']
    assert not any('--quiet' in args or 'rev-list' in args or '--contains' in args for args in calls)
    fmt = next(args[3] for args in calls if 'for-each-ref' in args)
    assert '%(push)' in fmt and '%(upstream)' in fmt


@pytest.mark.parametrize('bad', [{'kind': 'other'}, {'due': 'soon'}, {'due': '2025-02-30'}])
def test_bad_ledger_row(bad):
    row = dict(ledger_row(ULID, 'later', 'bad'), **bad)
    payload = w.assemble(config_obj(), [], sources(), now=NOW, ledger_rows=[row])
    assert [(r['kind'], r['source']) for r in payload['items']] == [('error', 'ledger')]


def test_dry_run_no_files(tmp_path):
    state = tmp_path / 'unused'
    for overrides in ({}, {'extra': True}):
        run(tmp_path, config(tmp_path, **overrides), state)
        assert not state.exists()
    w._save_state(state, {'cursor': 'unchanged'})
    run(tmp_path, config(tmp_path), state)
    assert list(state.iterdir()) == [state / 'state.json']
    assert w._load_state(state) == {'cursor': 'unchanged'}


def test_private_atomic_state(tmp_path, monkeypatch):
    target = tmp_path / 'state.json'
    target.write_text('{}')
    replace = os.replace
    seen = []

    def check(src, dst):
        assert target.read_text() == '{}' and dst == target
        assert stat.S_IMODE(os.stat(src).st_mode) == 0o600
        seen.append(dst)
        replace(src, dst)

    monkeypatch.setattr(os, 'replace', check)
    w._save_state(tmp_path, {'items': []})
    assert seen == [target] and stat.S_IMODE(target.stat().st_mode) == 0o600


# Real machine names carry capitals (the ledger writes the hostname as the
# system reports it). Host names are case-insensitive, so a claim from such a
# machine must still show who is working on what, not be dropped as bad.
def test_33_a_claim_from_a_capitalised_hostname_is_kept(tmp_path):
    claim = {'host': 'Desktop-EXAMPLE-1', 'session': 'abcd1234', 'since': '2025-12-01T00:00:00Z', 'note': 'n'}
    document = {'counts': {'working': 1, 'needs-you': 0, 'unsorted': 0, 'ideas': 0, 'later': 0, 'done-ish': 0},
                'stale_later': 0, 'buckets': {'working': [
                    ledger_row('01ARZ3NDEKTSV4RRFFQ69G5FB2', 'working', 'claimed task', claim=claim)]}}
    cfg, env = ledger_config(tmp_path, document)
    _code, payload = run(tmp_path, cfg, env=env)
    row, = items(payload, 'ledger')
    assert row['claim'] is not None and row['claim']['host'] == 'desktop-example-1'
    assert payload['sources']['ledger']['bad_claims'] == 0


def test_v2_18_extended_and_private(tmp_path):
    row = dict(ledger_row(ULID, 'later', 'fallback'), title='short', next='n' * 170,
               detail='first\n' + '😀' * 4000, has_title=True, old_untouched=True)
    private = dict(row, id='0' * 26, tags=['private'])
    for send in (True, False):
        cfg, env = ledger_config(tmp_path, {'buckets': {'later': [row, private]}}, send_text=send)
        code, body = run(tmp_path, cfg, env=env)
        assert code == 0
        card, hidden = items(body, 'ledger')
        fields = {'title', 'detail', 'next'}
        assert fields.isdisjoint(hidden)
        if send:
            assert card['title'] == 'short' and card['has_title'] and card['old_untouched']
            assert card['next'] == 'n' * 160
            assert card['detail'].startswith('first\n') and len(card['detail'].encode()) <= 12288
        else:
            assert fields.isdisjoint(card)


def test_v2_18_fallback(tmp_path):
    cfg, env = ledger_config(tmp_path, LEDGER)
    record = tmp_path / 'bin' / 'record'
    record.touch()
    (record.parent / 'mode').write_text('legacy')
    code, body = run(tmp_path, cfg, env=env)
    old = ['board', '--json', '--clip', '160']
    assert [json.loads(line)['args'] for line in record.read_text().splitlines()] == [
        old + ['--detail-clip', '4000'], old]
    assert code == 0 and items(body, 'ledger')
    assert all({'next', 'detail', 'has_title', 'old_untouched'}.isdisjoint(r) for r in items(body, 'ledger'))


def test_v2_18_cap(tmp_path):
    batch = [dict(ledger_row(f'{i:026d}', 'later', 'task'), detail='雪' * (2000 + i * 10))
             for i in range(150)]
    cfg, env = ledger_config(tmp_path, {'buckets': {'later': batch}})
    code, body = run(tmp_path, cfg, env=env)
    cards = items(body, 'ledger')
    assert code == 0 and len(cards) == len(batch)
    assert 900 * 1024 < len(w.dumps(body).encode()) <= 1024**2
    assert 'detail' in cards[0] and 'detail' not in cards[-1]
    assert all(row['title'] == 'task' for row in cards)
