from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_task1_housekeeping():
    ignored = (ROOT / '.gitignore').read_text().splitlines()
    assert {'dashboard/local/', '*.token', '*.db'} <= set(ignored)
    assert 'dashboard/' in (ROOT / 'CLAUDE.md').read_text().splitlines()[2]
    assert (ROOT / 'dashboard/README.md').exists()
