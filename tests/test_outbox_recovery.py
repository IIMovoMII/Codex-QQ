from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from dataclasses import replace
from datetime import timedelta
from unittest.mock import patch

PACKAGE_DIR = Path(__file__).resolve().parents[1] / 'src' / 'codex_desktop_weixin'
sys.path.insert(0, str(PACKAGE_DIR))

from delivery_fixtures import FakeSender, bind, example_notice
from desktop_views import notifications
from notifier import NotificationDispatcher
from runtime_io import atomic_write_json


class OutboxRecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        bind(self.root)
        self.note = example_notice()
        self.sender = FakeSender()
        self.box = NotificationDispatcher(self.root, sender=self.sender)

    def question(self, session='s', turn='t', call='call_question'):
        from async_questions import batch_key
        from models import TurnState
        return replace(self.note, state=TurnState.QUESTION_AVAILABLE,
                       session_id=session, turn_id=turn, question_call_id=call,
                       question_count=1, dedupe_key=batch_key(session, call))

    def test_cold_close_does_not_read_unrelated_payloads_or_revive_deferred_question(self):
        for i in range(10):
            self.box.emit(replace(self.note, dedupe_key=f'ordinary-{i}'))
        closed = self.question()
        self.box.emit(closed)
        name = self.box._item_name(closed)
        path = self.box.pending / name
        item = json.loads(path.read_text(encoding='utf-8'))
        item['next_attempt_at'] = (self.note.created_at + timedelta(hours=1)).isoformat()
        atomic_write_json(path, item)
        box = NotificationDispatcher(self.root, sender=self.sender)
        original = Path.read_text
        opened = []

        def read(p, *args, **kwargs):
            if p.parent in (box.pending, box.held) and p != path:
                opened.append(p)
            return original(p, *args, **kwargs)

        with patch.object(Path, 'read_text', read):
            box.close_async_turn('s', 't')
            self.assertEqual(opened, [])
        # Interrupt before indexing the backlog. A later start must still
        # retire the question, even if its next retry is many hours away.
        box = NotificationDispatcher(self.root, sender=self.sender)
        box.flush(max_items=20)
        self.assertFalse(path.exists())
        self.assertTrue((self.root / 'outbox/obsolete' / name).is_file())
        self.assertEqual(len(self.sender.messages), 10)

    def test_locked_question_at_close_is_not_sent_after_restart(self):
        q = self.question()
        self.box.emit(q)
        path = self.box.pending / self.box._item_name(q)
        original = Path.read_text

        def locked(p, *args, **kwargs):
            if path == p:
                raise PermissionError('locked')
            return original(p, *args, **kwargs)

        with patch.object(Path, 'read_text', locked):
            self.box.close_async_turn('s', 't')
        box = NotificationDispatcher(self.root, sender=self.sender)
        self.assertEqual(box.flush(), 0)
        self.assertFalse(self.sender.messages)
        self.assertFalse(path.exists())

    def test_close_cancels_only_matched_turn_across_binding_changes(self):
        old = self.question()
        self.box.emit(old)
        self.box.emit(self.question(session='other'))
        self.box.emit(self.question(turn='other', call='call_next'))
        bind(self.root, 'bob')
        other = NotificationDispatcher(self.root, sender=self.sender)
        self.assertEqual(other.flush(max_items=10), 0)
        self.assertEqual(len(list(other.held.glob('*.json'))), 3)
        other.close_async_turn('s', 't')
        bind(self.root)
        reopened = NotificationDispatcher(self.root, sender=self.sender)
        self.assertEqual(reopened.flush(max_items=10), 2)
        self.assertFalse((reopened.sent / reopened._item_name(old)).exists())
        self.assertFalse(list(reopened.held.glob('*.json')))
        self.assertTrue(any('other' in x for x in self.sender.messages))
        self.assertTrue(any('call_next' in x for x in self.sender.messages))

    def test_expired_turn_skips_late_question_but_not_completion(self):
        self.box.close_async_turn('s', 't')
        box = NotificationDispatcher(self.root, sender=self.sender)
        box.emit(self.question())
        box.emit(self.note)
        self.assertEqual(box.flush(max_items=5), 1)
        self.assertIn('完成内容', self.sender.messages[0])
        self.assertFalse(list(box.pending.glob('*.json')))

    def test_close_rechecks_current_question_even_if_stat_matches(self):
        q = self.question()
        self.box.emit(q)
        path = self.box.pending / self.box._item_name(q)
        stat = path.stat()
        changed = path.read_bytes().replace(b'"turn_id": "t"', b'"turn_id": "x"')
        self.assertNotEqual(path.read_bytes(), changed)
        path.write_bytes(changed)
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        self.assertEqual(self.box.close_async_turn('s', 't'), 0)
        self.assertEqual(self.box.flush(), 1)

    def test_held_backlog_is_restored_in_slices_not_in_constructor(self):
        for i in range(7):
            self.box.emit(replace(self.note, dedupe_key=f'held-{i}'))
        bind(self.root, 'bob')
        NotificationDispatcher(self.root, sender=self.sender).flush(max_items=12)
        bind(self.root)
        original = Path.read_text
        reads = []

        def read(p, *args, **kwargs):
            if p.parent == self.box.held:
                reads.append(p.name)
            return original(p, *args, **kwargs)

        with patch.object(Path, 'read_text', read):
            box = NotificationDispatcher(self.root, sender=self.sender)
            self.assertEqual(reads, [])
            self.assertEqual(box.flush(scan_seconds=0), 0)
            self.assertTrue(box.scanning)
            self.assertEqual(len(reads), 1)
        for _ in range(30):
            box.flush(scan_seconds=0)
            if len(self.sender.messages) == 7:
                break
        self.assertEqual(len(self.sender.messages), 7)
        self.assertFalse(list(box.held.glob('*.json')))

    def test_changed_recipient_backlog_yields_while_quarantining(self):
        for i in range(7):
            self.box.emit(replace(self.note, dedupe_key=f'other-{i}'))
        bind(self.root, 'bob')
        box = NotificationDispatcher(self.root, sender=self.sender)
        for _ in range(30):
            self.assertEqual(box.flush(scan_seconds=0), 0)
            if list(box.held.glob('*.json')):
                break
        self.assertEqual(len(list(box.held.glob('*.json'))), 1)
        self.assertTrue(box.scanning)
        box.emit(replace(self.note, dedupe_key='bob', message='bob'))
        for _ in range(30):
            if box.flush(scan_seconds=0):
                break
        self.assertEqual(len(self.sender.messages), 1)
        self.assertIn('bob', self.sender.messages[0])
        self.assertEqual(len(list(box.held.glob('*.json'))), 7)

    def test_answer_before_unlock_combines_with_legacy_partial_without_saving_text(self):
        q = replace(self.question(), question_count=2)
        self.box.emit(q)
        path = self.box.pending / self.box._item_name(q)
        item = json.loads(path.read_text(encoding='utf-8'))
        atomic_write_json(path, dict(item, answered_question_indices=[0]))
        with patch('notifier.read_item', side_effect=PermissionError('locked')):
            self.box.resolve_async_answers('s', [{'call_id': q.question_call_id, 'index': 1,
                                                   'answer': 'private-answer'}])
        box = NotificationDispatcher(self.root, sender=self.sender)
        self.assertEqual(box.flush(), 0)
        self.assertFalse(self.sender.messages)
        self.assertFalse(path.exists())
        self.assertNotIn(b'private-answer', box.ledger.path.read_bytes())

    def test_answer_indices_merge_across_restart_before_notice_and_ignore_replays(self):
        q = replace(self.question(), question_count=2)
        for index in (0, 0, 1):
            box = NotificationDispatcher(self.root, sender=self.sender)
            box.resolve_async_answers('s', [{'call_id': q.question_call_id, 'index': index}])
        box.emit(q)
        self.assertEqual(box.flush(), 0)
        self.assertFalse(list(box.pending.glob('*.json')))
        self.assertFalse(self.sender.messages)

    def test_expiry_evidence_survives_missed_hint_and_locked_cleanup(self):
        q = self.question()
        self.box.emit(q)
        path = self.box.pending / self.box._item_name(q)
        stale = path.read_bytes()
        self.box.close_async_turn('s', 't')
        path.write_bytes(stale)
        (self.root / 'outbox/obsolete' / path.name).unlink()
        for i in range(6):
            self.box.close_async_turn('other', str(i))
        with patch('question_history.MAX_LEDGER_ROWS', 2):
            box = NotificationDispatcher(self.root, sender=self.sender)
            with patch('question_history.read_item', side_effect=PermissionError('locked')):
                box._questions.clean_one()
            with box.ledger.connect() as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM question_events').fetchone()[0], 7)
            again = NotificationDispatcher(self.root, sender=self.sender)
            while again._questions.cleaning:
                again._questions.clean_one()
            with again.ledger.connect() as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM question_events').fetchone()[0], 3)
            self.assertEqual(again.flush(), 0)
            self.assertFalse(path.exists())
            self.assertFalse(self.sender.messages)

    def test_pending_question_replaced_with_expired_turn_is_not_sent_from_timing_cache(self):
        self.box.close_async_turn('s', 'x')
        self.box.emit(replace(self.note, created_at=self.note.created_at - timedelta(seconds=1)))
        q = self.question()
        self.box.emit(q)
        self.assertEqual(self.box.flush(), 1)
        path = self.box.pending / self.box._item_name(q)
        stat = path.stat()
        path.write_bytes(path.read_bytes().replace(b'"turn_id": "t"', b'"turn_id": "x"'))
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        self.assertEqual(self.box.flush(), 0)
        self.assertFalse(path.exists())
        self.assertEqual(len(self.sender.messages), 1)

    def test_many_same_turn_batches_yield_and_all_expire(self):
        for i in range(12):
            self.box.emit(self.question(call=f'call_{i}'))
        with patch('delivery_schedule.time.monotonic', side_effect=range(100)):
            self.box.close_async_turn('s', 't')
        self.assertTrue(list(self.box.pending.glob('*.json')))
        self.assertEqual(self.box.flush(max_items=20), 0)
        self.assertFalse(list(self.box.pending.glob('*.json')))
        self.assertFalse(self.sender.messages)

    def test_expiry_write_failure_preserves_cursor_and_blocks_stale_send(self):
        from monitor import DesktopMonitor, MonitorConfig
        from test_monitor import record, session_meta
        from datetime import datetime, timezone
        import sqlite3
        sid = '50000000-0000-7000-8000-000000000025'
        monitor = DesktopMonitor(MonitorConfig(self.root / 'codex', self.root))
        box = monitor.notifier
        box.sender = self.sender
        box.emit(self.question(session=sid))
        monitor.session_root.mkdir(parents=True)
        path = monitor.session_root / f'rollout-{sid}.jsonl'
        path.write_text(session_meta(sid) + record({'type': 'task_complete', 'turn_id': 't'},
                                                  timestamp=datetime.now(timezone.utc).isoformat()), 'utf-8')
        monitor.tailer.register_with_lookback(path)
        start = monitor.tailer.cursor_for(path).offset
        with patch.object(box._questions, 'record', side_effect=sqlite3.OperationalError('busy')):
            with self.assertRaises(sqlite3.OperationalError):
                monitor._read_transcript(path)
        self.assertEqual(monitor.tailer.cursor_for(path).offset, start)
        self.assertEqual(box.flush(), 0)
        self.assertFalse(self.sender.messages)
        monitor._read_transcript(path)
        self.assertEqual(box.flush(max_items=3), 1)
        self.assertNotIn('call_question', self.sender.messages[0])
        self.assertEqual(monitor.tailer.cursor_for(path).offset, path.stat().st_size)

    def test_partial_scan_never_caches_payloads_or_loses_a_locked_first_file(self):
        from delivery_schedule import PendingFile, _read_metadata
        self.box.emit(replace(self.note, message='private notice', dedupe_key='first',
                              created_at=self.note.created_at - timedelta(hours=1)))
        first = next(self.box.pending.glob('*.json'))
        stat = first.stat()
        meta = _read_metadata(PendingFile(first, stat.st_mtime_ns, stat.st_size))
        self.assertNotIn('private notice', str(meta))
        self.box.emit(self.note)
        from delivery_schedule import read_item
        blocked = []

        def lock(path):
            if path == first:
                blocked.append(path)
                raise PermissionError('locked')
            return read_item(path)

        with patch('notifier.read_item', side_effect=lock):
            for _ in range(8):
                if self.box.flush(scan_seconds=0):
                    break
        self.assertEqual(len(self.sender.messages), 1)
        self.assertEqual(len(blocked), 1)
        self.assertTrue(first.exists())
        self.assertFalse(list(self.box.failed.glob('*.json')))
        reopened = NotificationDispatcher(self.root, sender=self.sender)
        self.assertEqual(reopened.flush(), 1)
        self.assertIn('private notice', self.sender.messages[-1])

    def test_parallel_scan_confines_writes_and_orders_due_messages_after_partial_restart(self):
        import threading
        from datetime import datetime, timezone
        from delivery_schedule import read_item
        for i in range(35):
            self.box.emit(replace(self.note, title=f'entry-{i}', dedupe_key=f'entry-{i}',
                                  created_at=self.note.created_at - timedelta(minutes=i)))
        self.box.emit(self.question())
        owner = threading.get_ident()
        readers = set()
        observers = set()
        barrier = threading.Barrier(4, timeout=6)

        def observe(path):
            if owner != threading.get_ident() and len(readers) < 4:
                readers.add(threading.get_ident())
                barrier.wait()
            return read_item(path)

        check = self.box._questions.status

        def record(*args):
            observers.add(threading.get_ident())
            return check(*args)

        with (patch('delivery_schedule.read_item', side_effect=observe),
              patch.object(self.box._questions, 'status', side_effect=record)):
            self.assertEqual(self.box.flush(scan_seconds=0.00001), 0)
            self.assertTrue(self.box.scanning)
            self.assertFalse(self.sender.messages)
            self.box.close_async_turn('s', 't')
            # Native timestamps, not file enumeration order, decide priority.
            self.box.emit(replace(self.note, title='earliest', dedupe_key='extra-cold',
                                  created_at=datetime.now(timezone.utc) - timedelta(hours=5)))
            for _ in range(50):
                if self.box.flush(scan_seconds=0.08):
                    break
        self.assertEqual(len(readers), 4)
        self.assertEqual(observers, {owner})
        self.assertEqual(len(self.sender.messages), 1)
        self.assertIn('earliest', self.sender.messages[0])
        self.assertFalse(any(t.name.startswith('qq-index') for t in threading.enumerate()))

    def test_parallel_reader_can_fall_back_to_serial_without_delivery_side_effects(self):
        for i in range(32):
            self.box.emit(replace(self.note, dedupe_key=f'queued-{i}'))
        with patch('delivery_schedule.ThreadPoolExecutor.submit', side_effect=RuntimeError('no threads')):
            self.assertEqual(self.box.flush(scan_seconds=8), 1)
        self.assertEqual(len(self.sender.messages), 1)
        self.assertEqual(len(list(self.box.pending.glob('*.json'))), 31)

    def test_process_exit_after_acceptance_requires_review_across_rebind(self):
        self.box.emit(self.note)
        child = """
import sys, os
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from notifier import NotificationDispatcher
root = Path(sys.argv[2])
class Acceptor:
    def send(self, message):
        (root / 'accepted').write_text(message, encoding='utf-8')
        os._exit(77)
box = NotificationDispatcher(root, sender=Acceptor())
box.start_delivery(stopping=lambda: False, wake=lambda: None)
box.flush()
box._worker.active.future.result(timeout=5)
"""
        result = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-c', child,
                                 str(PACKAGE_DIR), str(self.root)], timeout=15)
        self.assertEqual(result.returncode, 77)
        self.assertIn(self.note.message, (self.root / 'accepted').read_text(encoding='utf-8'))
        for user in ('alice', 'bob', 'alice'):
            bind(self.root, user=user)
            box = NotificationDispatcher(self.root, sender=self.sender)
            box.emit(self.note)
            self.assertEqual(box.flush(), 0)
            self.assertEqual(self.sender.messages, [])
            self.assertFalse(list(box.pending.glob('*.json')))
            rows = notifications(self.root)['deliveries']
            self.assertEqual([row['state'] for row in rows], ['unknown'])
            self.assertNotIn('holdReason', rows[0])
            self.assertNotIn(self.note.message, str(rows))
        box.emit(replace(self.note, dedupe_key='next', message='next'))
        self.assertEqual(box.flush(), 1)
        self.assertIn('next', self.sender.messages[0])

    def test_failed_intent_write_never_calls_sender_or_loses_pending(self):
        self.box.emit(self.note)
        pending = next(self.box.pending.glob('*.json'))
        before = pending.read_bytes()
        with patch('notifier.atomic_write_json', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                self.box.flush()
        self.assertEqual(self.sender.messages, [])
        self.assertEqual(before, pending.read_bytes())
        self.assertEqual(self.box.flush(), 1)

    def test_interrupted_success_recovers_from_journal_before_review(self):
        self.box.emit(self.note)
        with patch.object(self.box, '_persist_success', side_effect=SystemExit):
            with self.assertRaises(SystemExit):
                self.box.flush()
        self.assertEqual(len(self.sender.messages), 1)
        bind(self.root, user='bob')
        restarted = NotificationDispatcher(self.root, sender=self.sender)
        self.assertEqual(restarted.flush(), 0)
        self.assertEqual(len(self.sender.messages), 1)
        self.assertEqual(notifications(self.root)['deliveries'][0]['state'], 'sent')

    def test_lost_reply_does_not_trigger_gateway_restart_or_resend(self):
        from subprocess import CompletedProcess
        for i, failure in enumerate(('Error: failed to connect: Post "http://unix/send": EOF',
                                     'Error: read unix api.sock: connection reset by peer',
                                     'Error: qqbot: api request failed: transport unavailable',
                                     'Error: qqbot: api retry failed: no reply',
                                     'Error: Post "https://example.invalid": context deadline exceeded',
                                     '')):
            with self.subTest(failure=failure):
                box = NotificationDispatcher(self.root)
                box.emit(replace(self.note, dedupe_key=f'lost-{i}'))
                result = CompletedProcess([], 1, '', failure)
                with (patch('notifier.subprocess.run', return_value=result) as send,
                      patch('notifier.recover_local_cc_connect') as recover):
                    self.assertEqual(box.flush(), 0)
                    self.assertFalse(list(box.pending.glob('*.json')))
                    recover.assert_not_called()
                    send.assert_called_once()

    def test_exception_after_call_and_locked_quarantine_never_resend(self):
        self.box.emit(self.note)
        with (patch.object(self.sender, 'send', side_effect=TimeoutError('no ack')) as send,
              patch.object(self.box, '_dead_letter', side_effect=PermissionError('busy'))):
            with self.assertRaises(PermissionError):
                self.box.flush()
            self.assertEqual(self.box.flush(), 0)
            send.assert_called_once()
        box = NotificationDispatcher(self.root, sender=self.sender)
        self.assertEqual(box.flush(), 0)
        self.assertFalse(self.sender.messages)
        self.assertEqual(notifications(self.root)['deliveries'][0]['state'], 'unknown')

    def test_cold_index_yields_and_rechecks_live_queue_before_first_send(self):
        for i in range(6):
            self.box.emit(replace(self.note, title=f'queued-{i}', dedupe_key=f'queued-{i}'))
        self.assertEqual(self.box.flush(scan_seconds=0), 0)
        self.assertTrue(self.box.scanning)
        self.box.emit(replace(self.note, title='earliest', dedupe_key='extra',
                              created_at=self.note.created_at - timedelta(minutes=1)))
        for _ in range(9):
            if self.box.flush(scan_seconds=0):
                break
        self.assertFalse(self.box.scanning)
        self.assertEqual(len(self.sender.messages), 1)
        self.assertIn('earliest', self.sender.messages[0])

    def test_cached_due_item_is_never_authority_even_with_matching_stat(self):
        self.box.emit(replace(self.note, dedupe_key='older', created_at=self.note.created_at - timedelta(seconds=1)))
        self.box.emit(self.note)
        self.assertEqual(self.box.flush(), 1)
        path = next(self.box.pending.glob('*.json'))
        stat = path.stat()
        new = path.read_bytes().replace(self.box._binding.encode(), b'0' * 64)
        path.write_bytes(new)
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        self.assertEqual(path.stat().st_size, stat.st_size)
        self.assertEqual(self.box.flush(), 0)
        self.assertEqual(len(self.sender.messages), 1)
        self.assertTrue((self.box.held / path.name).exists())

    def test_binding_is_checked_after_intent_write_and_guard_sees_attempt(self):
        from unittest.mock import Mock
        from update_guard import can_update
        journal = Mock()
        journal.has_unresolved.return_value = False
        self.box.emit(self.note)
        pending = next(self.box.pending.glob('*.json'))

        def write(path, value):
            atomic_write_json(path, value)
            if path == pending and value.get('delivery_state') == 'sending':
                guard = can_update(self.root, self.root, journal)
                self.assertEqual(guard['reason'], 'delivery_pending')
                bind(self.root, user='bob')

        with patch('notifier.atomic_write_json', side_effect=write):
            self.assertEqual(self.box.flush(), 0)
        self.assertEqual(self.sender.messages, [])
        bind(self.root)
        self.assertEqual(NotificationDispatcher(self.root, sender=self.sender).flush(), 1)

    def test_explicit_gateway_rejection_preserves_backoff(self):
        from subprocess import CompletedProcess
        box = NotificationDispatcher(self.root)
        box.emit(self.note)
        result = CompletedProcess([], 1, '', 'Error: qqbot: api POST /messages returned 429: busy')
        with patch('notifier.subprocess.run', return_value=result) as send:
            self.assertEqual(box.flush(), 0)
            self.assertEqual(box.flush(), 0)
            send.assert_called_once()
        row = json.loads(next(box.pending.glob('*.json')).read_text(encoding='utf-8'))
        self.assertEqual(row['attempts'], 1)
        self.assertNotIn('delivery_state', row)

    def test_monitor_stays_responsive_during_cold_scan(self):
        from monitor import DesktopMonitor, MonitorConfig
        from winwatch import DirectoryChange
        for i in range(4):
            self.box.emit(replace(self.note, dedupe_key=f'task-{i}'))
        monitor = DesktopMonitor(MonitorConfig(codex_home=self.root / 'codex', data_dir=self.root))
        monitor.notifier = self.box
        first = DirectoryChange(self.root, None, 'wake')
        stop = DirectoryChange(self.root, None, 'stop')
        monitor.events.put(first)
        reads = []
        reader = Path.read_text

        def record(path, *args, **kwargs):
            if path.parent == self.box.pending:
                reads.append(path.name)
                if len(reads) == 1:
                    monitor.events.put(stop)
                    # Simulate one slow disk read taking the whole slice.
                    time.sleep(0.1)
            return reader(path, *args, **kwargs)

        def handle(event):
            if event is stop:
                monitor.exit_requested = True

        with (patch.object(monitor, 'start'), patch.object(monitor, '_reconcile'),
              patch.object(monitor, '_check_processes'), patch.object(monitor, '_handle_change', handle),
              patch.object(Path, 'read_text', record)):
            monitor.run(duration_seconds=2)
        self.assertTrue(monitor.exit_requested)
        self.assertEqual(len(reads), 1)
        self.assertFalse(self.sender.messages)

    def test_timeout_is_not_confirmed_rejection(self):
        box = NotificationDispatcher(self.root)
        box.emit(self.note)
        with patch('notifier.subprocess.run', side_effect=subprocess.TimeoutExpired('send', 15)) as send:
            self.assertEqual(box.flush(), 0)
        self.assertEqual(send.call_count, 1)
        self.assertEqual(notifications(self.root)['deliveries'][0]['state'], 'unknown')
        self.assertFalse(list(box.pending.glob('*.json')))
        self.box.emit(self.note)
        self.assertEqual(self.box.flush(), 0)

    def test_corrupt_trailing_journal_bytes_preserve_success_evidence(self):
        self.box.emit(self.note)
        pending = next(self.box.pending.glob('*.json'))
        success = dict(item=pending.name, success=True, event='delivery')
        for log in (self.box.delivery_log, self.box.log_path):
            with log.open('ab') as f:
                f.write(json.dumps(success).encode() + b'\n\xe4\xb8')
        restarted = NotificationDispatcher(self.root, sender=self.sender)
        self.assertEqual(restarted.flush(), 0)
        self.assertTrue((restarted.sent / pending.name).exists())
        self.assertEqual(self.sender.messages, [])

    def test_malformed_attempts_do_not_send(self):
        self.box.emit(self.note)
        pending = next(self.box.pending.glob('*.json'))
        item = json.loads(pending.read_text(encoding='utf-8'))
        atomic_write_json(pending, dict(item, attempts='?'))
        self.assertEqual(self.box.flush(), 0)
        self.assertEqual(self.sender.messages, [])
        self.assertTrue((self.box.failed / pending.name).exists())

    def test_dead_letter_cannot_be_revived_by_stale_copy(self):
        self.box.emit(self.note)
        pending = next(self.box.pending.glob('*.json'))
        (self.box.dead_letter / pending.name).write_bytes(pending.read_bytes())
        self.assertEqual(self.box.flush(), 0)
        self.assertEqual(self.sender.messages, [])
        self.assertFalse(pending.exists())

    def test_mixed_queue_reads_only_candidates_and_checks_current_contents(self):
        queued = []
        for index in range(24):
            note = replace(self.note, dedupe_key=str(index), title=f'item-{index}',
                           created_at=self.note.created_at + timedelta(seconds=index - 8))
            self.box.emit(note)
            queued.append(self.box.pending / self.box._item_name(note))
        self.assertEqual(self.box.flush(), 1)

        def change(index, **changes):
            p = queued[index]
            atomic_write_json(p, dict(json.loads(p.read_text(encoding='utf-8')), **changes))

        change(1, next_attempt_at=(self.note.created_at + timedelta(hours=1)).isoformat())
        change(2, recipient='someone-else')
        change(3, message='edited')
        queued[4].unlink()
        reads = []
        reader = Path.read_text

        def record(p, *args, **kwargs):
            if p.parent == self.box.pending:
                reads.append(p.name)
            return reader(p, *args, **kwargs)

        with patch.object(Path, 'read_text', record):
            self.assertEqual(self.box.flush(), 1)
            self.assertEqual(self.box.flush(), 1)
        self.assertEqual(self.sender.messages[1], 'edited')
        self.assertIn('item-5', self.sender.messages[2])
        self.assertTrue((self.box.held / queued[2].name).exists())
        self.assertLess(len(reads), 12)
