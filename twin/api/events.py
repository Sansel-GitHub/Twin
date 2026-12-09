import asyncio
import json

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from twin.api.auth import require_owner

router = APIRouter(prefix="/api", tags=["events"], dependencies=[Depends(require_owner)])


@router.get("/events")
async def stream_events(request: Request, channel: str = "task"):
    bus = request.app.state.bus
    queue = bus.subscribe_queue(channel)

    async def generate():
        try:
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                    continue
                yield "data: %s\n\n" % json.dumps(event, ensure_ascii=False)
                if await request.is_disconnected():
                    break
        finally:
            bus.unsubscribe_queue(channel, queue)

    return StreamingResponse(generate(), media_type="text/event-stream")
