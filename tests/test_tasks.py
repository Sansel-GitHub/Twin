import asyncio

import pytest

from twin import db
from twin.events import EventBus
from twin.tasks import InvalidTransition, TaskService


@pytest.mark.asyncio
async def test_transition_and_event(settings):
    db.init_engine(settings.db_url)
    db.create_all()
    bus = EventBus()
    queue = bus.subscribe_queue("task")
    service = TaskService(bus)

    session = db.SessionLocal()
    try:
        task = service.create(session, "ingest", title="x", payload={"a": 1})
        assert task.status == "queued"

        await service.transition(session, task, "running", stage="parsed")
        assert task.status == "running"
        assert task.attempts == 1
        assert task.stage == "parsed"

        event = await asyncio.wait_for(queue.get(), timeout=1)
        assert event["stage"] == "parsed"

        await service.transition(session, task, "succeeded", stage="indexed")
        assert task.status == "succeeded"

        with pytest.raises(InvalidTransition):
            await service.transition(session, task, "running")
    finally:
        session.close()
