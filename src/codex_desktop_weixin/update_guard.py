"""An assistant upgrade waits for messages, independently of running Codex turns."""
from contextlib import closing
from pathlib import Path
import json
import os
import sqlite3


def _queued_messages(home: Path) -> int:
    """Count persisted messages without probing Desktop or reading conversation history."""
    from control_catalog import LocalCatalog
    catalog = LocalCatalog(home)
    try:
        size = catalog.global_path.stat().st_size
    except FileNotFoundError:
        legacy = {}
    else:
        if size > 8 * 1024 * 1024:
            raise ValueError('desktop-state-too-large')
        state = json.loads(catalog.global_path.read_text(encoding='utf-8'))
        legacy = state.get('queued-follow-ups', {}) if isinstance(state, dict) else None
        if not isinstance(legacy, dict) or any(not isinstance(v, list) for v in legacy.values()):
            raise ValueError('invalid-queue')
    count = sum(map(len, legacy.values()))
    try:
        catalog.queue_path.stat()
    except FileNotFoundError:
        return count
    uri = catalog.queue_path.resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True, timeout=0.15)) as db:
        return count + db.execute('SELECT COUNT(*) FROM queued_items').fetchone()[0]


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
    try:
        with os.scandir(data / 'state') as entries:
            if any(e.name.startswith('qq-receive-') and e.name.endswith('.busy') for e in entries):
                return {'allowed': False, 'reason': 'reply_pending'}
    except FileNotFoundError:
        pass
    except OSError:
        return {'allowed': False, 'reason': 'delivery_unknown'}
    return None


def can_update(data: Path, codex_home: Path, journal) -> dict:
    blocker = local_blocker(data, journal)
    if blocker:
        return blocker
    try:
        count = _queued_messages(codex_home)
    except (OSError, ValueError, sqlite3.Error):
        return {'allowed': False, 'reason': 'queue_unknown'}
    if count:
        return {'allowed': False, 'reason': 'task_queued', 'count': count}
    return {'allowed': True, 'reason': 'idle'}
