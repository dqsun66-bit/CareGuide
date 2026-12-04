"""Submission acceptance journeys against the real, isolated synthetic API.

These tests exercise the gateway, confirmation service and SQLite stores. They
do not call a real hospital, map provider, model, or the AgentArts cloud runtime.
"""
import json

import pytest
from fastapi.testclient import TestClient

from careguide import agentarts_judge as judge
from careguide import agentarts_registration as gateway


@pytest.fixture
def demo(monkeypatch, tmp_path):
    monkeypatch.setenv("CAREGUIDE_AGENTARTS_KEY", "submission-test-only")
    monkeypatch.setenv("CAREGUIDE_AGENTARTS_STATE_DIR", str(tmp_path / "synthetic"))

    async def forbid_operational_backend(*args, **kwargs):
        pytest.fail("A synthetic judge journey must not call the operational backend")

    monkeypatch.setattr(gateway, "backend", forbid_operational_backend)
    judge._sessions.clear()
    with TestClient(gateway.app) as client:
        headers = {"X-CareGuide-Key": "submission-test-only"}
        response = client.post("/judge-start", headers=headers)
        assert response.status_code == 200, response.text
        opened = json.loads(response.json()["result"])
        assert opened["simulation"] is True

        def operation(name, **fields):
            response = client.post("/judge-operation", headers=headers, json={
                "session": opened["session"], "operation": name, **fields,
            })
            assert response.status_code == 200, response.text
            result = json.loads(response.json()["result"])
            assert result["simulation"] is True
            assert result["session"] == opened["session"]
            return result["data"]

        yield operation
    judge._sessions.clear()


def test_booking_reschedule_and_cancel_require_separate_confirmations(demo):
    initial_slots = demo("slots")["slots"]
    first, second = initial_slots[:2]
    assert demo("appointments") == []

    booking = demo("book", slot_id=first["id"])
    assert booking["status"] == "pending_confirmation"
    assert demo("appointments") == []
    assert {slot["id"] for slot in demo("slots")["slots"]} == {
        slot["id"] for slot in initial_slots
    }
    confirmed = demo("confirm", item_id=booking["id"])
    assert confirmed["status"] == "completed"
    appointments = demo("appointments")
    assert len(appointments) == 1
    appointment = appointments[0]
    assert appointment["status"] == "booked"
    assert appointment["slot_id"] == first["id"]

    reschedule = demo("reschedule", item_id=appointment["id"], slot_id=second["id"])
    assert reschedule["status"] == "pending_confirmation"
    assert demo("appointments")[0]["slot_id"] == first["id"]
    assert {slot["id"] for slot in demo("slots")["slots"]} == {second["id"]}
    judge._sessions.clear()  # The next HTTP request must recover the saved proposal.
    assert demo("confirm", item_id=reschedule["id"])["status"] == "completed"
    rescheduled = demo("appointments")
    assert len(rescheduled) == 1
    assert rescheduled[0]["id"] == appointment["id"]
    assert rescheduled[0]["slot_id"] == second["id"]
    assert rescheduled[0]["status"] == "booked"
    assert {slot["id"] for slot in demo("slots")["slots"]} == {first["id"]}

    cancellation = demo("cancel", item_id=appointment["id"])
    assert cancellation["status"] == "pending_confirmation"
    assert demo("appointments")[0]["status"] == "booked"
    assert demo("confirm", item_id=cancellation["id"])["status"] == "completed"
    judge._sessions.clear()
    # A repeated confirmation must preserve the single cancelled booking.
    assert demo("confirm", item_id=cancellation["id"])["status"] == "completed"
    cancelled = demo("appointments")
    assert len(cancelled) == 1
    assert cancelled[0]["id"] == appointment["id"]
    assert cancelled[0]["status"] == "cancelled"
    assert {slot["id"] for slot in demo("slots")["slots"]} == {
        slot["id"] for slot in initial_slots
    }


def test_consultation_review_publication_and_parking_evaluation(demo):
    handoffs = demo("handoffs")
    assert len(handoffs) == 1
    handoff = handoffs[0]
    assert handoff["status"] == "open"
    assert demo("handle", item_id=handoff["id"])["status"] == "in_progress"
    assert demo("resolve", item_id=handoff["id"])["status"] == "resolved"
    judge._sessions.clear()
    assert demo("handoffs")[0]["status"] == "resolved"

    submissions = demo("submissions")
    assert len(submissions) == 1
    submission = submissions[0]
    assert submission["status"] == "pending"
    assert demo("approve", item_id=submission["id"])["status"] == "reviewed"
    assert demo("publish", item_id=submission["id"])["status"] == "published"
    judge._sessions.clear()
    published = demo("submissions")
    assert len(published) == 1
    assert published[0]["id"] == submission["id"]
    assert published[0]["status"] == "published"

    evaluation = demo("evaluate")
    assert evaluation["scope"] == "停车重规划合成回归用例"
    assert evaluation["passed"] is True
    assert evaluation["checks"]
    assert all(evaluation["checks"].values())
