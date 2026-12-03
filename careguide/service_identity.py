"""Non-secret startup identity; a running process retains its loaded revision."""
import hashlib
import hmac
import json
import os
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = hashlib.sha256(str(ROOT).casefold().encode()).hexdigest()[:16]
_digest = hashlib.sha256()
for _path in sorted((ROOT / 'careguide').rglob('*.py')):
    _digest.update(_path.relative_to(ROOT).as_posix().encode())
    _digest.update(_path.read_bytes())
REVISION = _digest.hexdigest()[:16]


def identity(service):
    values = {key: value for key, value in os.environ.items() if key.startswith('CAREGUIDE_')}
    configuration = hmac.new(os.environ.get('CAREGUIDE_AGENTARTS_KEY', '').encode(),
                             json.dumps(values, sort_keys=True, ensure_ascii=False).encode(),
                             hashlib.sha256).hexdigest()[:32]
    return {'service': service, 'workspace': WORKSPACE, 'revision': REVISION,
            'configuration': configuration}
