import socket
import tempfile
import pytest


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'state'))
    monkeypatch.setenv('STATE_DIRECTORY', str(tmp_path / 'server-state'))
    monkeypatch.setenv('CREDENTIALS_DIRECTORY', str(tmp_path / 'credentials'))

    monkeypatch.setenv('TMPDIR', str(tmp_path))
    monkeypatch.setattr(tempfile, 'tempdir', str(tmp_path))
    original_connect = socket.socket.connect
    def loopback_only(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            assert address[0] == '127.0.0.1', 'tests may connect only to IPv4 loopback'
        return original_connect(sock, address)
    monkeypatch.setattr(socket.socket, 'connect', loopback_only)
