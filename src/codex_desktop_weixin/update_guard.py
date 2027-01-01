"""Fail closed when any configuration, delivery or Desktop task is unresolved."""
from pathlib import Path
import json
import sqlite3
import time


def _native_queue_pending(catalog):
    # New Desktop builds omit the legacy map when using queue_1.sqlite.
    if not 0 < catalog.global_path.stat().st_size <= 8 * 1024 * 1024:
        raise ValueError('desktop-state-too-large')
    state = json.loads(catalog.global_path.read_text(encoding='utf-8'))
    if not isinstance(state, dict):
        raise ValueError('invalid-desktop-state')
    legacy = state.get('queued-follow-ups', {})
    if not isinstance(legacy, dict) or any(not isinstance(v, list) for v in legacy.values()):
        raise ValueError('invalid-queue')
    if any(legacy.values()):
        return True
    from submission_receipts import _check_schema
    db = sqlite3.connect(catalog.queue_path.resolve().as_uri() + '?mode=ro', uri=True, timeout=0.15)
    try:
        _check_schema(db)
        return db.execute('SELECT 1 FROM queued_items LIMIT 1').fetchone() is not None
    finally:
        db.close()


def _native_idle(data):
    # read_thread has already verified the requested local Codex identity.
    if not isinstance(data, dict):
        return False
    thread = data.get('thread')
    turns = data.get('turns')
    status = thread.get('status') if isinstance(thread, dict) else None
    if (not isinstance(status, dict) or status.get('type') not in ('idle', 'notLoaded')
            or status.get('activeFlags') or not isinstance(turns, list) or len(turns) > 1):
        return False
    if not turns:
        return True
    return isinstance(turns[0], dict) and turns[0].get('status') in ('completed', 'failed', 'interrupted')


def _local_blocker(data, journal):
    if journal.has_unresolved():
        return {'allowed': False, 'reason': 'operation_pending'}
    if any((data/p).exists() for p in ('setup-pending.json','setup-reset.json','state/rebinding.json',
                                     'state/config-change.json','state/install-takeover.json')):
        return {'allowed': False, 'reason': 'configuration_pending'}
    if any((data/'outbox/pending').glob('*.json')):
        return {'allowed': False, 'reason': 'delivery_pending'}
    return None


def can_update(data: Path, codex_home: Path, journal) -> dict:
    blocked = _local_blocker(data, journal)
    if blocked:
        return blocked
    from process_watch import get_codex_desktop_process_status
    if not get_codex_desktop_process_status().desktop_alive:
        return {'allowed': True, 'reason': 'desktop_closed'}
    from control_catalog import LocalCatalog
    from control_backend import NativeBackend
    from desktop_control import DesktopControlError, WindowsDesktopPipe
    try:
        catalog = LocalCatalog(codex_home)
        query = ("SELECT id, updated_at_ms FROM threads WHERE archived=0 AND agent_role IS NULL "
                 "ORDER BY updated_at_ms DESC, id LIMIT 201")
        rows = catalog._query(query)
        if len(rows) > 200:
            return {'allowed': False, 'reason': 'task_state_unknown'}
        backend = NativeBackend(pipe_factory=lambda: WindowsDesktopPipe(timeout_seconds=2))
        connection, _ = backend.probe()
        deadline = time.monotonic()+12
        native = backend.app_tools_connection is not None
        if native and _native_queue_pending(catalog):
            return {'allowed': False, 'reason': 'task_queued'}
        for row in rows:
            if time.monotonic()>deadline:
                return {'allowed': False, 'reason': 'task_state_unknown'}
            if native:
                task = backend.native_tools().read_thread(row['id'], connection)
                if not _native_idle(task):
                    return {'allowed': False, 'reason': 'task_active_or_unknown'}
                continue
            state = backend.snapshot(row['id'], connection)
            # Only a positively idle/paused task permits an install. Unknown
            # ownership, queued work and unavailable conversations all wait.
            if (backend._message_route(state) != 'started' or state.get('async_questions')
                    or state.get('async_questions_unverified') or not state.get('requests_known')):
                return {'allowed': False, 'reason': 'task_active_or_unknown'}
            if catalog.saved_queue(row['id']):
                return {'allowed': False, 'reason': 'task_queued'}
        if native and _native_queue_pending(catalog):
            return {'allowed': False, 'reason': 'task_queued'}
        if ((native and backend.probe()[0] != connection)
                or catalog._query(query) != rows or time.monotonic() > deadline):
            return {'allowed': False, 'reason': 'task_state_unknown'}
    except (OSError, ValueError, RuntimeError, KeyError, sqlite3.Error, DesktopControlError):
        return {'allowed': False, 'reason': 'task_state_unknown'}
    return _local_blocker(data, journal) or {'allowed': True, 'reason': 'idle'}
