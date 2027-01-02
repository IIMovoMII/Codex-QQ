"""Rebuildable outbox schedule. Never cache a message or authorize a send."""
from __future__ import annotations

from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import time

from models import TurnState


class ScanBudget:
    """One shared slice for held items, scheduling and final reconciliation."""

    def __init__(self, seconds: float | None):
        self.deadline = None if seconds is None else time.monotonic() + seconds
        self.started = False
        self.parallel = seconds is not None and seconds > 0

    def take(self) -> bool:
        if self.started and self.deadline is not None and time.monotonic() >= self.deadline:
            return False
        self.started = True
        return True


@dataclass(frozen=True, slots=True)
class PendingFile:
    path: Path
    modified_ns: int
    size: int


def scan_pending(directory: Path) -> tuple[list[PendingFile], int]:
    entries = []
    total = 0
    # Windows enumeration already returns size and modification time.
    with os.scandir(directory) as files:
        for entry in files:
            if not entry.name.lower().endswith('.json'):
                continue
            try:
                if not entry.is_file(follow_symlinks=False):
                    continue
                stat = entry.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            entries.append(PendingFile(directory / entry.name, stat.st_mtime_ns, stat.st_size))
            total += stat.st_size
    return entries, total


def read_item(path: Path) -> dict:
    if path.is_symlink():
        raise ValueError('invalid-notification-file')
    item = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(item, dict):
        raise ValueError('invalid-notification-record')
    return item


def utc_time(value: object) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        raise ValueError('missing-notification-timezone')
    return parsed.astimezone(timezone.utc)


@dataclass(frozen=True, slots=True)
class Timing:
    created: datetime
    due: datetime


def _read_metadata(entry: PendingFile) -> dict | None:
    try:
        item = read_item(entry.path)
    except (OSError, ValueError, TypeError, OverflowError, RecursionError):
        return None
    note = item.get('notification')
    if isinstance(note, dict):
        item['notification'] = {key: note.get(key) for key in (
            'state', 'created_at', 'session_id', 'turn_id', 'question_count', 'question_call_id')}
    return {key: item[key] for key in ('notification', 'delivery_state', 'recipient',
                                      'next_attempt_at', 'answered_question_indices') if key in item}


def _slices(missing: list[PendingFile], budget: ScanBudget) -> Iterator[tuple[PendingFile, dict | None]]:
    # The short-lived pool only reads files. No background thread touches the
    # ledger, expires questions, changes the queue or authorizes delivery.
    width = 4 if budget.parallel and len(missing) >= 32 else 1
    with ExitStack() as stack:
        pool = None
        index = 0
        while index < len(missing) and budget.take():
            batch = missing[index:index + width]
            index += len(batch)
            if width > 1:
                try:
                    if pool is None:
                        pool = stack.enter_context(ThreadPoolExecutor(max_workers=width, thread_name_prefix='qq-index'))
                    items = list(pool.map(_read_metadata, batch))
                except (OSError, RuntimeError):
                    # Resource pressure must not prevent a serial scan.
                    width = 1
                else:
                    yield from zip(batch, items)
                    continue
            for entry in batch:
                yield entry, _read_metadata(entry)


def _timing(path: Path, item: dict | None, binding: str | None,
            expired: Callable[[Path, dict], bool]) -> Timing:
    if item is None:
        raise ValueError('unreadable-notification')
    note = item.get('notification')
    if (not isinstance(note, dict) or not binding or item.get('recipient') != binding
            or item.get('delivery_state') not in (None, 'pending')
            or note.get('state') == TurnState.CRASHED.value or expired(path, item)):
        # Unattributed, obsolete and interrupted items need reconciliation
        # even when their next delivery attempt is scheduled far in the future.
        immediate = datetime.min.replace(tzinfo=timezone.utc)
        return Timing(immediate, immediate)
    return Timing(utc_time(note.get('created_at')), utc_time(item.get('next_attempt_at')))


class PendingSchedule:
    """Index only the latest bounded directory snapshot, for at most 30 seconds."""

    def __init__(self) -> None:
        self._times: dict[PendingFile, Timing] = {}
        self.scanning = False
        self._expires = 0.0
        self._binding: str | None = None
        self._deferred: tuple[int, datetime] | None = None

    def wake(self, changed: set[str] | None = None) -> None:
        self._deferred = None
        if changed:
            self._times = {f: t for f, t in self._times.items() if f.path.name not in changed}

    def postpone(self, path: Path, now: datetime) -> None:
        # Don't let one inaccessible file consume the first slot of every slice.
        for entry, timing in self._times.items():
            if entry.path == path:
                self._times[entry] = Timing(timing.created, now + timedelta(seconds=1))
                break

    def sleeping(self, stamp: int, now: datetime, binding: str | None) -> bool:
        return (self._deferred is not None and self._binding == binding
                and self._deferred[0] == stamp and now < self._deferred[1]
                and time.monotonic() < self._expires)

    def candidates(self, entries: list[PendingFile], now: datetime, stamp: int,
                   binding: str | None, budget: ScanBudget,
                   expired: Callable[[Path, dict], bool]) -> list[Path]:
        clock = time.monotonic()
        # Large cold queues are scanned in slices on the monitor thread.
        # Reconcile each slice against the live listing before using the order.
        if (not self.scanning and clock >= self._expires) or self._binding != binding:
            self._times.clear()
            self._expires = clock + 30
            self._binding = binding
        current = {entry: self._times[entry] for entry in entries if entry in self._times}
        missing = [entry for entry in entries if entry not in current]
        for entry, item in _slices(missing, budget):
            try:
                current[entry] = _timing(entry.path, item, binding, expired)
            except (ValueError, TypeError, OverflowError, RecursionError):
                # Retry unreadable entries after the rest of this snapshot.
                current[entry] = Timing(datetime.max.replace(tzinfo=timezone.utc),
                                        datetime.min.replace(tzinfo=timezone.utc))
        self._times = current
        self.scanning = len(current) != len(entries)
        if self.scanning:
            self._deferred = None
            return []
        due = []
        earliest = None
        for entry, timing in current.items():
            if timing.due <= now:
                due.append((timing.created, timing.due, entry.path))
            elif earliest is None or timing.due < earliest:
                earliest = timing.due
        self._deferred = (stamp, earliest) if not due and earliest is not None else None
        due.sort(key=lambda row: (row[0], row[1], row[2].name))
        return [path for _, _, path in due]
