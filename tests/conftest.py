"""Keep tool-session test state separate from an operator's live workspace."""
import pytest


@pytest.fixture(autouse=True)
def isolated_agentarts_state(request, monkeypatch, tmp_path):
    if request.node.path.name.startswith('test_agentarts'):
        monkeypatch.setenv('CAREGUIDE_AGENTARTS_STATE_DIR', str(tmp_path / 'agentarts'))
