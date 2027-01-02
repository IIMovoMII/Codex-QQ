"""Fail closed when any configuration, delivery or Desktop task is unresolved."""
from contextlib import closing
from pathlib import Path
import json
import os
import sqlite3
import time


def _native_queue_count(catalog):
    # New Desktop builds omit the legacy map when using queue_1.sqlite.
    if not 0 < catalog.global_path.stat().st_size <= 8 * 1024 * 1024:
        raise ValueError('desktop-state-too-large')
    state = json.loads(catalog.global_path.read_text(encoding='utf-8'))
    if not isinstance(state, dict):
        raise ValueError('invalid-desktop-state')
    legacy = state.get('queued-follow-ups', {})
    if not isinstance(legacy, dict) or any(not isinstance(v, list) for v in legacy.values()):
        raise ValueError('invalid-queue')
    count = sum(map(len, legacy.values()))
    if count:
        return count
    from submission_receipts import _check_schema
    db = sqlite3.connect(catalog.queue_path.resolve().as_uri() + '?mode=ro', uri=True, timeout=0.15)
    try:
        _check_schema(db)
        return db.execute('SELECT COUNT(*) FROM queued_items').fetchone()[0]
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


def local_blocker(data, journal):
    if journal.has_unresolved():
        return {'allowed': False, 'reason': 'operation_pending'}
    if any((data/p).exists() for p in ('setup-pending.json','setup-reset.json','state/rebinding.json',
                                     'state/config-change.json','state/install-takeover.json')):
        return {'allowed': False, 'reason': 'configuration_pending'}
    # pathlib.glob may suppress filesystem errors. Only a missing directory
    # is normal for a fresh installation.
    try:
        with os.scandir(data / 'outbox/pending') as entries:
            count = sum(1 for entry in entries if entry.name.lower().endswith('.json'))
    except FileNotFoundError:
        count = 0
    except OSError:
        return {'allowed': False, 'reason': 'delivery_unknown'}
    if count:
        return {'allowed': False, 'reason': 'delivery_pending', 'count': count}
    return None


def _active_projects(catalog, ids):
    """Only return local labels. Never expose task text, paths or thread IDs."""
    from project_catalog import ProjectIndex, project_label
    labels = []
    try:
        with closing(catalog._open()) as db:
            index = ProjectIndex(db, catalog.home)
            fields = {r[1] for r in db.execute('PRAGMA table_info(threads)')}
            project = 'project_id' if 'project_id' in fields else 'NULL'
            for ident in ids:
                row = db.execute(f'SELECT {project},cwd FROM threads WHERE id=?', (ident,)).fetchone()
                if not row:
                    continue
                label = project_label(index.details(ident, *row))
                if label and not any(c in label for c in '/\\:\r\n') and label not in labels:
                    labels.append(label)
                if len(labels) == 3:
                    break
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
        pass
    return labels


def can_update(data: Path, codex_home: Path, journal) -> dict:
    blocked = local_blocker(data, journal)
    if blocked:
        return blocked
    from process_watch import get_codex_desktop_process_status
    desktop_alive = get_codex_desktop_process_status().desktop_alive
    if desktop_alive is None:
        return {'allowed': False, 'reason': 'task_state_unknown'}
    if desktop_alive is False:
        return local_blocker(data, journal) or {'allowed': True, 'reason': 'desktop_closed'}
    from control_catalog import LocalCatalog
    from control_backend import NativeBackend
    from desktop_control import DesktopControlError, WindowsDesktopPipe
    try:
        catalog = LocalCatalog(codex_home)
        query = ("SELECT id, updated_at_ms FROM threads WHERE archived=0 AND agent_role IS NULL "
                 "ORDER BY updated_at_ms DESC, id LIMIT 201")
        rows = catalog._query(query)
        if len(rows) > 200:
            return {'allowed': False, 'reason': 'task_limit'}
        backend = NativeBackend(pipe_factory=lambda: WindowsDesktopPipe(timeout_seconds=2))
        connection, _ = backend.probe()
        deadline = time.monotonic()+12
        native = backend.app_tools_connection is not None
        queued = _native_queue_count(catalog) if native else 0
        if queued:
            return {'allowed': False, 'reason': 'task_queued', 'count': queued}
        active = []
        uncertain = 0
        for row in rows:
            if time.monotonic() > deadline:
                return {'allowed': False, 'reason': 'task_timeout'}
            if native:
                task = backend.native_tools().read_thread(row['id'], connection)
                thread = task.get('thread') if isinstance(task, dict) else None
                status = thread.get('status') if isinstance(thread, dict) else None
                if isinstance(status, dict) and status.get('type') == 'active':
                    active.append(row['id'])
                elif not _native_idle(task):
                    uncertain += 1
                continue
            state = backend.snapshot(row['id'], connection)
            route = backend._message_route(state)
            if route in ('queued', 'stopping'):
                active.append(row['id'])
            elif (route != 'started' or state.get('async_questions')
                  or state.get('async_questions_unverified') or not state.get('requests_known')):
                uncertain += 1
            queued += len(catalog.saved_queue(row['id']))
        if native:
            queued = _native_queue_count(catalog)
        if queued:
            return {'allowed': False, 'reason': 'task_queued', 'count': queued}
        if active:
            return {'allowed': False, 'reason': 'task_active', 'count': len(active),
                    'projects': _active_projects(catalog, active), 'uncertain': uncertain}
        if uncertain:
            return {'allowed': False, 'reason': 'task_state_unknown', 'count': uncertain}
        if ((native and backend.probe()[0] != connection) or catalog._query(query) != rows):
            return {'allowed': False, 'reason': 'task_state_unknown'}
        if time.monotonic() > deadline:
            return {'allowed': False, 'reason': 'task_timeout'}
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, AttributeError, sqlite3.Error, DesktopControlError):
        return {'allowed': False, 'reason': 'task_state_unknown'}
    return local_blocker(data, journal) or {'allowed': True, 'reason': 'idle'}
