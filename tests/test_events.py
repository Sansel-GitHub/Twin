import asyncio

import pytest

from twin.events import EventBus


@pytest.mark.asyncio
async def test_queue_delivery():
    bus = EventBus()
    queue = bus.subscribe_queue("task")
    await bus.publish("task", {"hello": "world"})
    event = await asyncio.wait_for(queue.get(), timeout=1)
    assert event["hello"] == "world"
    assert "ts" in event


@pytest.mark.asyncio
async def test_wildcard_handler():
    bus = EventBus()
    seen = []

    def handler(event):
        seen.append(event)

    bus.subscribe("*", handler)
    await bus.publish("task.ingest", {"a": 1})
    assert seen and seen[0]["a"] == 1


@pytest.mark.asyncio
async def test_handler_error_does_not_break_publish():
    bus = EventBus()

    def broken(event):
        raise RuntimeError("boom")

    bus.subscribe("task", broken)
    await bus.publish("task", {"ok": True})
