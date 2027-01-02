"""One gateway call at a time. The monitor alone owns queue files and receipts."""
from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from threading import Event
import time


def is_local_api_delivery_error(detail: str) -> bool:
    lowered = detail.lower()
    return ('dial unix' in lowered
            or ('cc-connect is not running' in lowered and 'socket not found' in lowered))


@dataclass(frozen=True)
class GatewayResult:
    success: bool | None
    detail: str
    recovery: tuple[bool, str] | None = None


Send = Callable[[str], tuple[bool | None, str]]
Recover = Callable[[], tuple[bool, str]]


def _send(sender: Send, message: str) -> GatewayResult:
    try:
        success, detail = sender(message)
        if type(success) is bool and isinstance(detail, str):
            return GatewayResult(success, detail)
    except Exception:
        # Acceptance may precede loss of the reply.
        pass
    return GatewayResult(None, '发送结果未确认，请在 QQ 中核对。')


class Gateway:
    """Only failure to reach the local API permits a second call."""

    def __init__(self) -> None:
        self._retry_after = 0.0

    def deliver(self, message: str, sender: Send, recover: Recover,
                allowed: Callable[[], bool]) -> GatewayResult | None:
        if not allowed():
            return None  # Definitely not submitted. Restore the original record.
        first = _send(sender, message)
        if first.success is not False or not is_local_api_delivery_error(first.detail):
            return first
        clock = time.monotonic()
        if clock < self._retry_after or not allowed():
            return first
        self._retry_after = clock + 60
        try:
            recovered, reason = recover()
            if type(recovered) is not bool or not isinstance(reason, str):
                raise ValueError('invalid-recovery-reply')
        except (OSError, ValueError, TypeError, RuntimeError):
            recovered, reason = False, 'gateway-recovery-failed'
        recovery = recovered, reason
        if not recovered:
            return GatewayResult(False, f'{first.detail}。自动恢复失败。{reason}', recovery)
        result = _send(sender, message) if allowed() else first
        return GatewayResult(result.success, result.detail, recovery)


@dataclass(frozen=True)
class PendingDelivery:
    path: Path
    original: dict
    expired: Event
    future: Future[GatewayResult | None]


class DeliveryWorker:
    """A single slot, with no second memory queue. Only the owner calls submit/take."""

    def __init__(self, stopping: Callable[[], bool], wake: Callable[[], None]) -> None:
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='qq-delivery')
        self._closing = Event()
        self._stopping = stopping
        self._wake = wake
        self.active: PendingDelivery | None = None

    def submit(self, path: Path, original: dict,
               deliver: Callable[[Callable[[], bool]], GatewayResult | None]) -> None:
        if self.active is not None:
            raise RuntimeError('delivery-already-active')
        expired = Event()

        def cancelled() -> bool:
            return expired.is_set() or self._closing.is_set() or self._stopping()

        try:
            future = self._pool.submit(deliver, cancelled)
        except RuntimeError:
            # submit can fail starting the thread after the work was queued.
            # Leave the durable intent intact and prevent a late submission.
            expired.set()
            raise
        self.active = PendingDelivery(path, original, expired, future)
        future.add_done_callback(lambda _: self._wake())

    def take(self) -> PendingDelivery | None:
        if self.active is None or not self.active.future.done():
            return None
        finished, self.active = self.active, None
        return finished

    def close(self) -> None:
        self._closing.set()
        self._pool.shutdown(wait=True)
