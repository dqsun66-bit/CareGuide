import asyncio

import pytest

from careguide import agentarts_judge as judge


@pytest.fixture(autouse=True)
def workspace(monkeypatch, tmp_path):
    monkeypatch.setenv('CAREGUIDE_AGENTARTS_STATE_DIR', str(tmp_path))
    judge._sessions.clear()
    yield
    judge._sessions.clear()


def operation(token, name, **kwargs):
    result = asyncio.run(judge.judge_operation(judge.JudgeOperation(session=token, operation=name, **kwargs)))
    assert result['session'] == token  # Each tool result carries its own short-term continuation.
    return result['data']


def test_pending_and_completed_booking_survive_restart_without_duplicate_write():
    token = judge.open_session()['session']
    slots = operation(token, 'slots')['slots']
    pending = operation(token, 'book', slot_id=slots[0]['id'])
    judge._sessions.clear()  # Simulate a new worker with no process-local objects.
    confirmed = operation(token, 'confirm', item_id=pending['id'])
    assert confirmed['status'] == 'completed'
    judge._sessions.clear()
    replay = operation(token, 'confirm', item_id=pending['id'])
    assert replay['id'] == confirmed['id']
    assert len(operation(token, 'appointments')) == 1
    assert len(operation(token, 'slots')['slots']) == len(slots) - 1


def test_staff_progress_and_isolation_survive_restart():
    first, second = judge.open_session()['session'], judge.open_session()['session']
    handoff = operation(first, 'handoffs')[0]
    operation(first, 'handle', item_id=handoff['id'])
    judge._sessions.clear()
    assert operation(first, 'handoffs')[0]['status'] == 'in_progress'
    assert operation(second, 'handoffs')[0]['status'] == 'open'
    with pytest.raises(Exception) as error:
        operation(second, 'resolve', item_id=handoff['id'])
    assert error.value.status_code == 409


def test_expired_session_does_not_silently_create_new_workspace():
    from careguide.agentarts_state import session_store
    token = judge.open_session()['session']
    store = session_store()
    state = store.read(token, 'judge')
    store.update(token, 'judge', state['version'], state['payload'], ttl_seconds=-1)
    with pytest.raises(Exception) as error:
        operation(token, 'overview')
    assert error.value.status_code == 404


def test_missing_workspace_is_reported_instead_of_seeded_again():
    from careguide.agentarts_state import state_directory, session_store
    token = judge.open_session()['session']
    file = state_directory() / 'judge' / (session_store().identity(token) + '.db')
    file.unlink()
    judge._sessions.clear()
    with pytest.raises(Exception) as error:
        operation(token, 'appointments')
    assert error.value.status_code == 409
    assert not file.exists()


def test_prune_removes_only_expired_demo_files_after_grace(tmp_path):
    from careguide.agentarts_state import SessionStore
    now = [1000.0]
    store = SessionStore(tmp_path / 'sessions.sqlite3', now=lambda: now[0])
    expired = store.create('judge', {}, ttl_seconds=10)
    active = store.create('judge', {}, ttl_seconds=900)
    directory = tmp_path / 'judge'
    directory.mkdir()
    old = directory / (store.identity(expired['token']) + '.db')
    live = directory / (store.identity(active['token']) + '.db')
    old.write_bytes(b'old'); live.write_bytes(b'active')
    now[0] = 1011
    store.prune()
    assert old.exists()  # Grace protects work already in progress at expiry.
    now[0] = 1400
    store.prune()
    assert not old.exists() and live.exists()


@pytest.mark.parametrize('corruption', ['missing', 'invalid_json', 'corrupt_file'])
def test_incomplete_hospital_snapshot_is_not_reseeded(corruption):
    import sqlite3
    from careguide.agentarts_state import state_directory, session_store
    token = judge.open_session()['session']
    file = state_directory() / 'judge' / (session_store().identity(token) + '.db')
    if corruption == 'corrupt_file':
        file.write_bytes(b'not a SQLite file')
    else:
        with sqlite3.connect(file) as db:
            if corruption == 'missing':
                db.execute('DELETE FROM demo_hospital')
            else:
                db.execute("UPDATE demo_hospital SET payload='not json'")
    judge._sessions.clear()
    with pytest.raises(Exception) as error:
        operation(token, 'appointments')
    assert error.value.status_code == 409
    if corruption == 'corrupt_file':
        assert file.read_bytes() == b'not a SQLite file'
        return
    with sqlite3.connect(file) as db:
        saved = db.execute('SELECT payload FROM demo_hospital').fetchone()
    assert saved is None if corruption == 'missing' else saved[0] == 'not json'
