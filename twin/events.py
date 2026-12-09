import asyncio
import logging
import time
from collections import defaultdict
from typing import Any, Awaitable, Callable, Dict, List, Union

logger = logging.getLogger("twin.events")

Handler = Callable[[Dict[str, Any]], Union[None, Awaitable[None]]]


class EventBus:
    """进程内事件总线：订阅回调 + SSE 队列。"""

    def __init__(self) -> None:
        self._handlers: Dict[str, List[Handler]] = defaultdict(list)
        self._queues: Dict[str, List[asyncio.Queue]] = defaultdict(list)

    def subscribe(self, channel: str, handler: Handler) -> None:
        self._handlers[channel].append(handler)

    def subscribe_queue(self, channel: str, maxsize: int = 1000) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=maxsize)
        self._queues[channel].append(queue)
        return queue

    def unsubscribe_queue(self, channel: str, queue: asyncio.Queue) -> None:
        try:
            self._queues[channel].remove(queue)
        except ValueError:
            # 重复退订是允许的：连接关闭和清理可能各调一次，不该抛给调用方。
            pass

    async def publish(self, channel: str, event: Dict[str, Any]) -> None:
        event.setdefault("type", channel)
        event["ts"] = time.time()

        for target in (channel, "*"):
            for handler in list(self._handlers.get(target, [])):
                try:
                    result = handler(event)
                    if asyncio.iscoroutine(result):
                        await result
                except Exception as exc:  # 订阅方异常不能拖垮发布方
                    logger.warning("event handler error on %s: %s", target, exc)
            for queue in list(self._queues.get(target, [])):
                try:
                    queue.put_nowait(event)
                except asyncio.QueueFull:
                    logger.warning("SSE queue full on %s, event dropped", target)
