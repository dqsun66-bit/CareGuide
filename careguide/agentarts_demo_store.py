"""Durable synthetic hospital state; never connects to a real hospital."""
import json
import asyncio
import sqlite3

from .hospital_workflow import InMemoryHospitalBackend


class DurableDemoHospital(InMemoryHospitalBackend):
    name = 'synthetic_sqlite'

    def __init__(self, path, *, restore=False):
        super().__init__()
        self.path = path
        db = sqlite3.connect(path.as_uri() + '?mode=rw', uri=True, timeout=5) if restore else sqlite3.connect(path, timeout=5)
        try:
            if not restore:
                with db:
                    db.execute('CREATE TABLE IF NOT EXISTS demo_hospital (id INTEGER PRIMARY KEY, payload TEXT NOT NULL)')
                    db.execute('INSERT OR IGNORE INTO demo_hospital VALUES (1,?)', (self._dump(),))
            self._load(db)
        finally:
            db.close()

    def _dump(self):
        return json.dumps({key: getattr(self, key) for key in ('doctors', 'slots', 'appointments', 'results')},
                          ensure_ascii=False)

    def _load(self, db=None):
        own = db is None
        db = db or sqlite3.connect(self.path, timeout=5)
        try:
            row = db.execute('SELECT payload FROM demo_hospital WHERE id=1').fetchone()
            if row is None:
                raise ValueError('Synthetic workspace snapshot is missing')
            data = json.loads(row[0])
            if (not isinstance(data, dict) or not isinstance(data.get('doctors'), list)
                    or any(not isinstance(data.get(key), dict) for key in ('slots', 'appointments', 'results'))):
                raise ValueError('Synthetic workspace snapshot is invalid')
            for key in ('doctors', 'slots', 'appointments', 'results'):
                setattr(self, key, data[key])
        finally:
            if own:
                db.close()

    async def search_doctors(self, **kwargs):
        self._load()
        return await super().search_doctors(**kwargs)

    async def list_available_slots(self, **kwargs):
        self._load()
        return await super().list_available_slots(**kwargs)

    async def list_appointments(self, patient_id):
        self._load()
        return await super().list_appointments(patient_id)

    async def execute(self, action_type, arguments, idempotency_key):
        return await asyncio.to_thread(self._execute_transaction, action_type, arguments, idempotency_key)

    def _execute_transaction(self, action_type, arguments, idempotency_key):
        # One atomic snapshot includes the booking AND its idempotency result.
        # The synthetic parent's critical section has no external I/O.
        db = sqlite3.connect(self.path, timeout=5)
        try:
            with db:
                db.execute('BEGIN IMMEDIATE')
                self._load(db)
                result = asyncio.run(super().execute(action_type, arguments, idempotency_key))
                db.execute('UPDATE demo_hospital SET payload=? WHERE id=1', (self._dump(),))
            return result
        finally:
            db.close()

    async def reconcile(self, action_type, arguments, idempotency_key):
        self._load()
        return await super().reconcile(action_type, arguments, idempotency_key)
