"""Durable question expiry. Payloads stay in the outbox, answers stay on the PC."""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Generator
import hashlib
import json
import os
from pathlib import Path

from async_questions import CALL_ID, batch_key
from delivery_ledger import DeliveryLedger, LEDGER_PRUNE_INTERVAL, MAX_LEDGER_ROWS
from delivery_schedule import read_item
from models import TurnState


def turn_key(session: str, turn: str) -> str:
    pair = json.dumps([session, turn], separators=(',', ':'))
    return 'turn:' + hashlib.sha256(pair.encode()).hexdigest()


def question_key(note: object) -> str | None:
    if not isinstance(note, dict) or note.get('state') != TurnState.QUESTION_AVAILABLE.value:
        return None
    session, turn = note.get('session_id'), note.get('turn_id')
    if not isinstance(session, str) or not session or not isinstance(turn, str) or not turn:
        raise ValueError('invalid-question-identity')
    return turn_key(session, turn)


def batch_name(session: str, call: str) -> str:
    return hashlib.sha256(batch_key(session, call).encode('utf-8')).hexdigest()[:32] + '.json'


def answer_masks(session: str, answers: list[dict]) -> dict[str, int]:
    """Group just the three supported answer indices by batch filename."""
    masks = {}
    for row in answers:
        if not isinstance(row, dict):
            continue
        call, index = row.get('call_id'), row.get('index')
        if (isinstance(call, str) and CALL_ID.fullmatch(call)
                and type(index) is int and 0 <= index < 3):
            name = batch_name(session, call)
            masks[name] = masks.get(name, 0) | (1 << index)
    return masks


class QuestionHistory:
    """A bounded name hint speeds up cleanup. Only durable events decide expiry."""

    def __init__(self, ledger: DeliveryLedger, held: Path, capacity: int):
        self.ledger = ledger
        self.held = held
        self._capacity = capacity
        self._recent: OrderedDict[str, str] = OrderedDict()
        self._cleanup: Generator[None, None, None] | None = None
        self._writes = 0
        self._unsaved: dict[str, int] = {}
        with ledger.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS question_events ('
                       'seq INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT UNIQUE, mask INTEGER NOT NULL)')
        self.plan_cleanup()

    def _remember(self, name: str, key: str) -> None:
        self._recent[name] = key
        self._recent.move_to_end(name)
        if len(self._recent) > self._capacity:
            self._recent.popitem(last=False)

    def matching(self, key: str) -> set[str]:
        return {name for name, known in self._recent.items() if known == key}

    def observe(self, events: dict[str, int]) -> None:
        # Failure rolls back the transcript cursor. Keep the failed batch so
        # the next flush persists that evidence before considering delivery.
        self.retry()
        self._unsaved = events
        self.retry()

    def retry(self) -> None:
        if self._unsaved:
            self.record(self._unsaved)
            self._unsaved = {}

    def record(self, events: dict[str, int]) -> None:
        with self.ledger.connect() as db:
            db.executemany('INSERT INTO question_events(key,mask) VALUES(?,?) '
                           'ON CONFLICT(key) DO UPDATE SET mask=mask | excluded.mask, '
                           'seq=excluded.seq', events.items())
        self._writes += len(events)
        if self._writes >= LEDGER_PRUNE_INTERVAL:
            self.plan_cleanup()

    def status(self, name: str, item: dict) -> tuple[str | None, list[int]]:
        """Validate identity from the actual record, even on a matching file stat."""
        note = item.get("notification")
        key = question_key(note)
        if key is None:
            return None, []
        self._remember(name, key)
        with self.ledger.connect() as db:
            facts = dict(db.execute('SELECT key,mask FROM question_events WHERE key IN (?,?)',
                                    (key, name)))
        if key in facts:
            return 'native-turn-ended', []
        return self.answered(name, item, facts.get(name, 0))

    @staticmethod
    def answered(name: str, item: dict, mask: int) -> tuple[str | None, list[int]]:
        note = item['notification']
        count, call = note.get('question_count'), note.get('question_call_id')
        if (not mask or note.get('state') != TurnState.QUESTION_AVAILABLE.value
                or type(count) is not int or not 1 <= count <= 3):
            return None, []
        if not isinstance(call, str) or not CALL_ID.fullmatch(call):
            return None, []
        if name != batch_name(note['session_id'], call):
            return None, []
        old = item.get('answered_question_indices', [])
        if not isinstance(old, list) or len(old) > 3 or any(type(i) is not int or not 0 <= i < count for i in old):
            raise ValueError('invalid-answer-indices')
        indices = [i for i in range(count) if i in old or mask & (1 << i)]
        return ('async-questions-answered' if len(indices) == count else None), indices

    def close(self) -> None:
        if self._cleanup is not None:
            self._cleanup.close()
            self._cleanup = None

    def plan_cleanup(self) -> None:
        if self._cleanup is not None:
            return
        self._writes = 0
        with self.ledger.connect() as db:
            older = db.execute('SELECT seq FROM question_events ORDER BY seq DESC LIMIT 1 OFFSET ?',
                               (MAX_LEDGER_ROWS,)).fetchone()
        if older:
            self._cleanup = self._prune(older[0])

    @property
    def cleaning(self) -> bool:
        return self._cleanup is not None

    def clean_one(self) -> None:
        if self._cleanup is not None:
            try:
                next(self._cleanup)
            except StopIteration:
                self._cleanup = None

    def _prune(self, through: int) -> Generator[None, None, None]:
        # Retain evidence for every unresolved file regardless of age. A failed
        # scan cannot justify deletion. New observations receive higher seqs.
        protected = set()
        try:
            folders = self.ledger.pending, self.held
            stamps = [folder.stat().st_mtime_ns for folder in folders]
            for folder in folders:
                with os.scandir(folder) as entries:
                    for entry in entries:
                        if entry.name.lower().endswith('.json') and entry.is_file(follow_symlinks=False):
                            if entry.stat(follow_symlinks=False).st_size > 256 * 1024:
                                return
                            key = question_key(read_item(Path(entry.path)).get('notification'))
                            if key:
                                protected.update((key, entry.name))
                        yield
            if stamps != [folder.stat().st_mtime_ns for folder in folders]:
                self._writes = LEDGER_PRUNE_INTERVAL
                return
        except (OSError, ValueError, TypeError, RecursionError):
            return
        with self.ledger.connect() as db:
            db.execute('CREATE TEMP TABLE protected (key TEXT PRIMARY KEY)')
            db.executemany('INSERT INTO protected VALUES (?)', ((key,) for key in protected))
            db.execute('DELETE FROM question_events WHERE seq<=? AND key NOT IN (SELECT key FROM protected)',
                       (through,))
