"""Synthetic rollouts, isolated bindings and a gateway held by a real thread."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src/codex_desktop_weixin'))

from async_questions import batch_key
from delivery_fixtures import bind, example_notice
from models import TurnState
from monitor import DesktopMonitor, MonitorConfig
from notifier import NotificationDispatcher
from test_monitor import record, session_meta
from update_guard import can_update
from winwatch import DirectoryChange


class DeliveryWorkerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        bind(self.root)
        self.monitor = DesktopMonitor(MonitorConfig(self.root / 'home', self.root))
        self.monitor.session_root.mkdir(parents=True)
        self.box = self.monitor.notifier
        self.started = threading.Event()
        self.release = threading.Event()
        self.handled = threading.Event()
        self.fourth = threading.Event()
        self.note = example_notice()
        self.question = replace(self.note, state=TurnState.QUESTION_AVAILABLE,
                                question_call_id='call_test', question_count=2,
                                dedupe_key=batch_key('s', 'call_test'))
        self.calls = []
        self.errors = []

    def blocked(self):
        self.started.set()
        if not self.release.wait(8):
            self.errors.append('gateway never released')

    def stop(self):
        self.monitor.exit_requested = True
        self.monitor.events.put(DirectoryChange(self.root, None, 'stop'))

    @contextmanager
    def running(self, *, outcome=True, recovery=False, handle=None):
        monitor = self.monitor
        original = monitor._handle_change

        def receive(event):
            if event.action == 'tick':
                return
            (handle or original)(event)
            self.handled.set()

        def send(message):
            self.calls.append(message)
            if len(self.calls) == 4:
                self.fourth.set()
            if len(self.calls) == 1:
                if recovery:
                    return False, 'dial unix api.sock: unavailable'
                self.blocked()
            return outcome, 'reply'

        def recover(root):
            self.blocked()
            return True, 'ready'

        def run():
            try:
                monitor.run(duration_seconds=12)
            except BaseException as error:
                self.errors.append(error)

        with (patch.object(monitor, 'start'), patch.object(monitor, '_reconcile'),
              patch.object(monitor, '_check_processes'), patch.object(monitor, '_handle_change', receive),
              patch.object(self.box.sender, 'send', send),
              patch('notifier.recover_local_cc_connect', recover)):
            monitor.events.put(DirectoryChange(self.root, None, 'tick'))
            thread = threading.Thread(target=run)
            thread.start()
            try:
                self.assertTrue(self.started.wait(3))
                yield thread
            finally:
                self.stop()
                self.release.set()
                thread.join(5)
                self.assertFalse(thread.is_alive())
                self.assertEqual(self.errors, [])

    def event(self, path=None):
        self.handled.clear()
        self.monitor.events.put(DirectoryChange(self.monitor.session_root, path, 'added'))
        self.assertTrue(self.handled.wait(2), 'monitor blocked on gateway')

    def test_slow_send_allows_real_completion_to_commit_and_stop_preserves_next_notice(self):
        self.box.emit(self.note)
        sid = '50000000-0000-7000-8000-000000000025'
        transcript = self.monitor.session_root / f'rollout-{sid}.jsonl'
        with self.running() as thread:
            now = datetime.now(timezone.utc).isoformat()
            transcript.write_text(session_meta(sid) + record(
                {'type': 'task_complete', 'turn_id': 'second'}, timestamp=now), encoding='utf-8')
            self.event(transcript)
            self.assertEqual(self.monitor.control_status[sid]['state'], 'completed')
            self.assertTrue((self.root / 'state/cursors.json').exists())
            journal = Mock()
            journal.has_unresolved.return_value = False
            self.assertEqual(can_update(self.root, self.root, journal),
                             {'allowed': False, 'reason': 'delivery_pending', 'count': 2})
            self.event(transcript)
            self.assertEqual(len(self.calls), 1)
            self.stop()
            self.assertTrue(thread.is_alive())
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(list(self.box.sent.glob('*.json'))), 1)
        pending = json.loads(next(self.box.pending.glob('*.json')).read_text('utf-8'))
        self.assertEqual(pending['notification']['turn_id'], 'second')
        self.assertEqual(pending['attempts'], 0)

    def test_stop_during_recovery_never_starts_another_send(self):
        self.box.emit(self.note)
        with self.running(recovery=True):
            self.stop()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(list(self.box.pending.glob('*.json'))), 1)

    def test_executor_start_failure_preserves_unconfirmed_intent(self):
        self.box.emit(self.note)
        self.box.start_delivery(stopping=lambda: False, wake=lambda: None)
        try:
            with patch('threading.Thread.start', side_effect=RuntimeError('cannot start')):
                with self.assertRaisesRegex(RuntimeError, 'cannot start'):
                    self.box.flush()
        finally:
            self.box.stop_delivery()
        sender = Mock()
        reopened = NotificationDispatcher(self.root, sender=sender)
        reopened.flush()
        sender.send.assert_not_called()
        self.assertEqual(len(list(reopened.dead_letter.glob('*.json'))), 1)

    def test_expired_question_during_recovery_cannot_be_retried(self):
        self.box.emit(self.question)
        closed = []
        with self.running(recovery=True, handle=lambda _: closed.append(self.box.close_async_turn('s', 't'))):
            self.event()
            self.assertEqual(closed, [1])
            self.assertEqual(len(list(self.box.pending.glob('*.json'))), 1)
            self.release.set()
            self.event()
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(list(self.box.pending.glob('*.json')))
        self.assertFalse(list(self.box.dead_letter.glob('*.json')))
        self.assertEqual(len(list((self.root / 'outbox/obsolete').glob('*.json'))), 1)

    def test_partial_answer_during_rejection_survives_restart(self):
        self.box.emit(self.question)
        with self.running(outcome=False, handle=lambda _: self.box.resolve_async_answers(
                's', [{'call_id': 'call_test', 'index': 0}])):
            self.event()
        reopened = NotificationDispatcher(self.root)
        self.assertEqual(reopened.resolve_async_answers('s', [{'call_id': 'call_test', 'index': 1}]), 1)
        self.assertFalse(list(self.box.pending.glob('*.json')))

    def test_completed_answers_keep_real_success_or_unknown_result(self):
        for index, (result, target) in enumerate(((True, self.box.sent), (None, self.box.dead_letter))):
            call = f'call_{index}'
            note = replace(self.question, question_call_id=call, question_count=1,
                           dedupe_key=batch_key('s', call))
            self.box.emit(note)
            self.started.clear()
            self.release.clear()
            self.calls.clear()
            self.monitor = DesktopMonitor(MonitorConfig(self.root / 'home', self.root))
            self.box = self.monitor.notifier
            with self.running(outcome=result, handle=lambda _: self.box.resolve_async_answers(
                    's', [{'call_id': call, 'index': 0}])):
                self.event()
            self.assertEqual(len(self.calls), 1)
            self.assertTrue((target / self.box._item_name(note)).is_file())
            self.assertFalse(list(self.box.pending.glob('*.json')))

    def test_expired_inflight_question_recovers_as_unconfirmed_after_crash(self):
        self.box.emit(self.question)
        pending = next(self.box.pending.glob('*.json'))
        with self.running(handle=lambda _: self.box.close_async_turn('s', 't')):
            self.event()
            # Snapshot the durable files at the point of interruption.
            interrupted = pending.read_bytes()
        other = self.root / 'cold'
        other.mkdir()
        bind(other)
        sender = Mock()
        reopened = NotificationDispatcher(other, sender=sender)
        marker = self.root / 'outbox/obsolete' / pending.name
        (other / 'outbox/obsolete').mkdir(exist_ok=True)
        (other / 'outbox/obsolete' / marker.name).write_bytes(marker.read_bytes())
        (reopened.pending / pending.name).write_bytes(interrupted)
        reopened.flush()
        sender.send.assert_not_called()
        item = json.loads((reopened.dead_letter / pending.name).read_text('utf-8'))
        self.assertEqual(item['delivery_state'], 'unknown')

    def test_failed_expiry_write_does_not_requeue_a_live_question(self):
        self.box.emit(self.question)

        def answer(_):
            with patch('notifier.atomic_write_json', side_effect=OSError):
                self.box.close_async_turn('s', 't')

        with self.running(outcome=False, handle=answer):
            self.event()
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(list(self.box.pending.glob('*.json')))
        self.assertEqual(len(list(self.box.dead_letter.glob('*.json'))), 1)

    def test_binding_changed_during_recovery_does_not_send_again(self):
        self.box.emit(self.note)
        with self.running(recovery=True, handle=lambda _: bind(self.root, user='bob')):
            self.event()
            future = self.box._worker.active.future
            self.release.set()
            future.result(timeout=3)
        self.assertEqual(len(self.calls), 1)
        sender = Mock()
        reopened = NotificationDispatcher(self.root, sender=sender)
        reopened.flush()
        sender.send.assert_not_called()
        self.assertEqual(len(list(reopened.held.glob('*.json'))), 1)

    def test_real_resident_retains_lock_until_slow_sender_returns(self):
        from resident_app import ResidentApplication
        from runtime_io import acquire_file_lock

        self.box.emit(self.note)

        def send(_):
            self.blocked()
            return True, 'ok'

        app = ResidentApplication(self.root / 'home', self.root)
        with (patch.dict(os.environ), patch('resident_app.persist_native_endpoint'),
              patch('resident_app.read_cc_connect_pid', return_value=None),
              patch('resident_app.start_cc_connect_service', return_value={'cc_connect_api_status': 'ready'}),
              patch('resident_app.stop_cc_connect_service', return_value={'cc_connect_stopped': True}) as stop,
              patch('monitor.WindowsDirectoryWatcher'), patch('monitor.DesktopMonitor._check_processes'),
              patch('monitor.DesktopMonitor._reconcile'), patch('notifier.CCConnectSender.send', side_effect=send)):
            try:
                self.assertTrue(app.start())
                self.assertTrue(self.started.wait(4))
                join = app.worker.join
                with patch.object(app.worker, 'join', side_effect=lambda timeout=None: join(
                        0 if timeout is not None else None)):
                    self.assertFalse(app.stop())
                    self.assertIsNone(acquire_file_lock(self.root / 'state/app.lock'))
                    stop.assert_not_called()
            finally:
                self.release.set()
                if app.worker:
                    app.worker.join(5)
                self.assertTrue(app.stop())
            stop.assert_called_once()
            self.assertEqual(self.errors, [])
            lock = acquire_file_lock(self.root / 'state/app.lock')
            self.assertIsNotNone(lock)
            os.close(lock[0])
            self.assertEqual(len(list(self.box.sent.glob('*.json'))), 1)

    def test_capacity_evicts_only_waiting_items(self):
        self.box.emit(self.note)
        first = next(self.box.pending.glob('*.json'))

        def add(_):
            for n in ('second', 'third'):
                self.box.emit(replace(self.note, dedupe_key=n))
            self.box.prune()
        with patch('notifier.MAX_PENDING_FILES', 2), self.running(handle=add):
            self.event()
            self.assertEqual(json.loads(first.read_text('utf-8'))['delivery_state'], 'sending')
            self.assertEqual(len(list(self.box.pending.glob('*.json'))), 2)
            self.assertEqual(len(list(self.box.dead_letter.glob('*.json'))), 1)
        self.assertTrue((self.box.sent / first.name).exists())
        self.assertFalse((self.box.dead_letter / first.name).exists())

    def test_following_due_messages_use_creation_order_without_parallel_sends(self):
        self.box.emit(replace(self.note, created_at=self.note.created_at - timedelta(seconds=4)))

        def add(_):
            for i in (1, 2, 3):
                self.box.emit(replace(self.note, dedupe_key=f'item{i}', message=f'item{i}',
                                      created_at=self.note.created_at - timedelta(seconds=i)))
        with self.running(handle=add):
            self.event()
            self.event()
            self.assertEqual(len(self.calls), 1)
            self.release.set()
            self.assertTrue(self.fourth.wait(4))
        self.assertEqual(len(self.calls), 4)
        for i, message in enumerate(self.calls[1:]):
            self.assertIn(f'item{3-i}', message)
        self.assertEqual(len(list(self.box.sent.glob('*.json'))), 4)
