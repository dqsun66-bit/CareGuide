"""Startup must reuse healthy services and never stop an unrelated listener."""
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts import start_agentarts as startup


def test_healthy_listener_is_reused_without_starting_a_process(monkeypatch, tmp_path):
    monkeypatch.setattr(startup, 'port_open', lambda port: True)
    start = Mock()
    monkeypatch.setattr(startup, 'launch_process', start)
    assert startup.ensure_service('gateway', 8029, ['unused'], {}, tmp_path,
                                  lambda: True, check_only=False) == 'reused'
    start.assert_not_called()


def test_unrecognized_listener_is_not_replaced_or_killed(monkeypatch, tmp_path):
    monkeypatch.setattr(startup, 'port_open', lambda port: True)
    start = Mock()
    monkeypatch.setattr(startup, 'launch_process', start)
    with pytest.raises(startup.StartupError, match='8029'):
        startup.ensure_service('gateway', 8029, ['unused'], {}, tmp_path,
                               lambda: False, check_only=False)
    start.assert_not_called()


def test_check_only_never_starts_a_missing_service(monkeypatch, tmp_path):
    monkeypatch.setattr(startup, 'port_open', lambda port: False)
    start = Mock()
    monkeypatch.setattr(startup, 'launch_process', start)
    with pytest.raises(startup.StartupError):
        startup.ensure_service('gateway', 8029, ['unused'], {}, tmp_path,
                               lambda: False, check_only=True)
    start.assert_not_called()


def test_child_start_failure_has_safe_message_and_does_not_expose_key(monkeypatch, tmp_path):
    monkeypatch.setattr(startup, 'port_open', lambda port: False)
    process = Mock()
    process.pid = 12345
    process.poll.return_value = 1
    monkeypatch.setattr(startup, 'launch_process', lambda *args: process)
    with pytest.raises(startup.StartupError) as error:
        startup.ensure_service('gateway', 8029, ['unused'], {'SECRET': 'do-not-print'},
                               tmp_path, lambda: False, check_only=False)
    assert 'do-not-print' not in str(error.value)
    process.terminate.assert_not_called()


def test_proxy_cleanup_is_scoped_to_the_child_environment():
    parent = {'HTTP_PROXY': 'http://local:9999', 'https_proxy': 'http://local:9999',
              'ALL_PROXY': 'socks5://local:9999', 'CAREGUIDE_AGENTARTS_KEY': 'private',
              'OPENAI_API_KEY': 'private', 'DATABASE_URL': 'private',
              'NGROK_AUTHTOKEN': 'needed-by-tunnel', 'PATH': 'keep'}
    child = startup.tunnel_environment(parent)
    assert parent['HTTP_PROXY'] == 'http://local:9999'
    assert not any(key.lower() in {'http_proxy', 'https_proxy', 'all_proxy'} for key in child)
    assert 'CAREGUIDE_AGENTARTS_KEY' not in child
    assert 'OPENAI_API_KEY' not in child and 'DATABASE_URL' not in child
    assert child['NGROK_AUTHTOKEN'] == 'needed-by-tunnel'
    assert child['PATH'] == 'keep'


@pytest.mark.parametrize('url', ['http://a.ngrok-free.dev', 'https://a.example',
                                 'https://user:secret@a.ngrok-free.dev',
                                 'https://a.ngrok-free.dev/path', 'https://a.ngrok-free.dev?q=1'])
def test_invalid_tunnel_domain_rejected_before_sending_credentials(url):
    with pytest.raises(startup.StartupError):
        startup.validate_tunnel_url(url)


def test_tunnel_requires_exact_public_url_and_local_target():
    tunnel = {'public_url': startup.DEFAULT_TUNNEL_URL,
              'config': {'addr': 'http://127.0.0.1:8029', 'inspect': False}}
    assert startup.matching_tunnel({'tunnels': [tunnel]}, startup.DEFAULT_TUNNEL_URL)
    assert not startup.matching_tunnel({'tunnels': [dict(tunnel, config={'addr': 'http://127.0.0.1:8010'})]},
                                       startup.DEFAULT_TUNNEL_URL)
    assert not startup.matching_tunnel({'tunnels': [dict(tunnel, public_url='https://other.ngrok-free.dev')]},
                                       startup.DEFAULT_TUNNEL_URL)
    assert not startup.matching_tunnel({'tunnels': [dict(tunnel, config={
        'addr': 'http://127.0.0.1:8029', 'inspect': True})]}, startup.DEFAULT_TUNNEL_URL)


def test_slow_start_does_not_claim_a_windows_child_tree_has_exited(monkeypatch, tmp_path):
    monkeypatch.setattr(startup, 'port_open', lambda port: False)
    process = Mock()
    process.pid = 12345
    process.poll.return_value = None
    monkeypatch.setattr(startup, 'launch_process', lambda *args: process)
    with pytest.raises(startup.StartupError, match='可能仍在初始化'):
        startup.ensure_service('gateway', 8029, ['unused'], {}, tmp_path,
                               lambda: False, check_only=False, timeout=0)
    process.terminate.assert_not_called()
    process.kill.assert_not_called()


def test_repeat_after_slow_unbound_start_never_creates_second_process(monkeypatch, tmp_path):
    monkeypatch.setattr(startup, 'port_open', lambda port: False)
    monkeypatch.setattr(startup, 'process_alive', lambda pid: pid == 12345)
    process = Mock(pid=12345)
    process.poll.return_value = None
    launch = Mock(return_value=process)
    monkeypatch.setattr(startup, 'launch_process', launch)
    for _ in range(2):
        with pytest.raises(startup.StartupError):
            startup.ensure_service('gateway', 8029, ['unused'], {}, tmp_path,
                                   lambda: False, check_only=False, timeout=0)
    assert launch.call_count == 1


def test_startup_lock_rejects_a_second_launcher(tmp_path):
    with startup.startup_lock(tmp_path / 'startup.lock'):
        with pytest.raises(startup.StartupError):
            with startup.startup_lock(tmp_path / 'startup.lock'):
                pytest.fail('Concurrent launcher entered the lock')


def test_service_identity_changes_with_effective_configuration_without_exposing_it(monkeypatch):
    from careguide.service_identity import identity
    monkeypatch.setenv('CAREGUIDE_AGENTARTS_KEY', 'private-signing-key')
    monkeypatch.setenv('CAREGUIDE_AMAP_WEB_SERVICE_KEY', 'old-private-key')
    first = identity('careguide-backend')
    monkeypatch.setenv('CAREGUIDE_AMAP_WEB_SERVICE_KEY', 'new-private-key')
    second = identity('careguide-backend')
    assert first != second
    assert 'new-private-key' not in str(second) and 'private-signing-key' not in str(second)
