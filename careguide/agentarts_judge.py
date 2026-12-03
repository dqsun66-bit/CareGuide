"""Per-session synthetic competition workspace, separate from operational stores."""
import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field

from .action_store import ActionStore
from .appointment_service import AppointmentService
from .business_store import BusinessStore
from .corpus import DEFAULT_CORPUS
from .knowledge_workflow import KnowledgeBundle, KnowledgeWorkflow
from .parking_demo import DEMO_HOSPITAL_ID, replan_demo
from .agentarts_state import StateConflict, session_store, state_directory
from .agentarts_demo_store import DurableDemoHospital


class JudgeOperation(BaseModel):
    session: str = Field(min_length=20, max_length=100)
    operation: Literal["overview", "slots", "book", "reschedule", "cancel", "confirm",
                       "reject", "appointments", "handoffs", "handle", "resolve",
                       "submissions", "approve", "decline", "publish", "evaluate"]
    item_id: str = Field(default="", max_length=100)
    slot_id: str = Field(default="", max_length=100)


class JudgeSession:
    def __init__(self, db=None, *, restore=False):
        self.files = TemporaryDirectory(prefix="careguide-judge-") if db is None else None
        db = Path(self.files.name) / 'demo.db' if db is None else Path(db)
        if restore:
            if not db.is_file():
                raise HTTPException(409, {'code': 'workspace_missing', 'retryable': False,
                                         'message': '演示状态文件丢失，未创建新预约；请明确重新开始。'})
            connection = None
            try:
                connection = sqlite3.connect(db.as_uri() + '?mode=ro', uri=True)
                tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if not {'demo_hospital', 'pending_actions', 'handoffs', 'knowledge', 'demo_seeded'} <= tables:
                    raise HTTPException(409, {'code': 'workspace_incomplete', 'retryable': False,
                                             'message': '演示状态不完整，未重新初始化，请核对后重新开始。'})
            except sqlite3.DatabaseError as exc:
                raise HTTPException(409, {'code': 'workspace_incomplete', 'retryable': False,
                                         'message': '演示状态文件损坏，未重新初始化，请核对后重新开始。'}) from exc
            finally:
                if connection is not None:
                    connection.close()
        db.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.hospital = DurableDemoHospital(db, restore=restore)
        except (sqlite3.DatabaseError, ValueError) as exc:
            raise HTTPException(409, {'code': 'workspace_incomplete', 'retryable': False,
                                     'message': '演示状态无法恢复，未创建空白预约；请核对后明确重新开始。'}) from exc
        self.booking = AppointmentService(self.hospital, ActionStore(db))
        self.store = BusinessStore(db)
        self.knowledge = KnowledgeWorkflow(self.store)
        self.last_used = monotonic()
        # Seeding an existing workspace must not recreate already resolved work.
        with self.store.connect() as connection:
            seeded = connection.execute("SELECT 1 FROM sqlite_master WHERE name='demo_seeded'").fetchone()
        if seeded:
            return
        self.store.create_handoff("demo", "demo", "fixture", "合成场景：家属咨询轮椅到院流程。",
                                  [], [], "routine")
        # Reuse a source-validated public fixture with a demo-only record ID.
        records = json.loads((DEFAULT_CORPUS / "records.json").read_text(encoding="utf-8"))
        sources = json.loads((DEFAULT_CORPUS / "sources.json").read_text(encoding="utf-8"))
        record = next(item for item in records if item["kind"] == "hospital_guide")
        source = next(item for item in sources if item["id"] == record["source_id"])
        bundle = KnowledgeBundle.model_validate({"records": [{**record, "id": "judge-demo-guide"}],
                                                 "sources": [source]})
        self.knowledge.submit(bundle, "模拟资料员")
        with self.store.connect() as connection:
            connection.execute('CREATE TABLE IF NOT EXISTS demo_seeded (id INTEGER PRIMARY KEY)')

    async def run(self, request):
        op, item = request.operation, request.item_id
        if op == "overview":
            return {"role": "独立模拟评委", "operations": list(JudgeOperation.model_fields["operation"].annotation.__args__)}
        if op == "slots":
            return {"doctors": await self.hospital.search_doctors(),
                    "slots": await self.hospital.list_available_slots()}
        if op == "appointments":
            return await self.hospital.list_appointments("demo")
        if op in {"book", "reschedule", "cancel"}:
            action = {"book": "appointment_create", "reschedule": "appointment_reschedule",
                      "cancel": "appointment_cancel"}[op]
            return self.booking.prepare(action, "demo", "demo",
                                        {"slot_id": request.slot_id, "appointment_id": item})
        if op == "confirm":
            return await self.booking.confirm(item, "demo", "demo")
        if op == "reject":
            return self.booking.reject(item, "demo", "demo")
        if op == "handoffs":
            return self.store.list_handoffs("demo")
        if op in {"handle", "resolve"}:
            return self.store.transition_handoff(item, "demo", "in_progress" if op == "handle" else "resolved")
        if op == "submissions":
            return self.knowledge.list()
        if op in {"approve", "decline"}:
            return self.knowledge.review(item, "模拟评委", op == "approve", "演示审核")
        if op == "publish":
            return self.knowledge.publish(item, None)
        if op == "evaluate":
            result = replan_demo(DEMO_HOSPITAL_ID, 1000, False, "SIM-A", 0)
            checks = {"满位前模拟停车场A可选": result["before"]["selected_lot_id"] == "SIM-A",
                      "满位后选择其他停车场": result["after"]["selected_lot_id"] not in (None, "SIM-A")}
            return {"scope": "停车重规划合成回归用例", "checks": checks, "passed": all(checks.values())}
        raise ValueError("不支持的操作")


_sessions = {}


def open_session():
    for token, session in list(_sessions.items()):
        if monotonic() - session.last_used > 3600:
            del _sessions[token]
    if len(_sessions) >= 64:
        raise HTTPException(429, "演示会话已满，请稍后再试")
    try:
        state = session_store().create('judge', {}, ttl_seconds=3600)
    except StateConflict as exc:
        raise HTTPException(429, '演示会话已满，请稍后再试') from exc
    token = state['token']
    _sessions[token] = JudgeSession(state_directory() / 'judge' / (session_store().identity(token) + '.db'))
    return {"session": token, "simulation": True, "expires_after_idle_minutes": 60,
            "persistent": True, "notice": "仅合成演示数据；重启后可继续，闲置过期需明确重新开始。"}


async def judge_operation(request):
    store = session_store()
    try:
        state = store.read(request.session, 'judge')
        store.update(request.session, 'judge', state['version'], {}, ttl_seconds=3600)
    except LookupError as exc:
        raise HTTPException(404, {'code': 'session_expired', 'retryable': False,
                                 'message': '演示会话不存在或已过期，请明确重新开始；不会自动重做预约。'}) from exc
    except StateConflict as exc:
        raise HTTPException(409, '当前会话正在更新，请稍后重试') from exc
    # Reconstruct from disk on each request, also supporting a different worker.
    session = JudgeSession(state_directory() / 'judge' / (store.identity(request.session) + '.db'), restore=True)
    _sessions[request.session] = session
    session.last_used = monotonic()
    try:
        return {"simulation": True, "session": request.session, "data": await session.run(request)}
    except (ValueError, LookupError) as exc:
        raise HTTPException(409, str(exc)) from exc
