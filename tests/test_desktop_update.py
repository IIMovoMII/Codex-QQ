from __future__ import annotations
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src/codex_desktop_weixin'))
from desktop_bridge import DesktopBridge
from package_install import InstallTransaction
from runtime_io import acquire_file_lock


class IsolatedUpdateTest(unittest.TestCase):
    def setUp(self):
        process = patch('process_watch.get_codex_desktop_process_status')
        self.process = process.start()
        self.addCleanup(process.stop)
        self.process.return_value.desktop_alive = False


class UpdateHandoffTests(IsolatedUpdateTest):
    def setUp(self):
        super().setUp()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.data = root / 'data'
        (root / 'build-manifest.json').write_text('{"version":"1.0.0","files":{}}', 'utf8')
        self.bridge = DesktopBridge(root / 'home', self.data, root / 'app.exe')
        self.bridge.packaged = True
        self.params = dict(version='1.0.1', sourceVersion='1.0.0', sha256='a' * 64)
        self.app = Mock(stopping=False, gateway_stopped=True)
        self.app.worker.is_alive.return_value = True
        self.app.stop.return_value = True
        self.bridge.app = self.app
        self.resume = Mock()
        self.bridge._start_runtime = self.resume

    def apply(self, ident='apply'):
        return self.bridge.handle(dict(version=1, requestId=ident, command='begin_update', params=self.params))

    def assert_wait(self, reply, reason):
        self.assertEqual(reply['status'], 'confirmed')
        result = reply['data']['update']
        self.assertEqual(result['status'], 'waiting')
        self.assertIs(result['guard']['allowed'], False)
        self.assertEqual(result['guard']['reason'], reason)
        self.assertFalse(self.bridge.update_receipt.path.exists())
        self.assertFalse(self.bridge.operations.has_unresolved())

    def test_delivery_arriving_during_stop_resumes_listener_and_allows_fresh_attempt(self):
        pending = self.data / 'outbox/pending/late.json'

        def stop():
            pending.parent.mkdir(parents=True)
            pending.write_text('{}')
            return True

        self.app.stop.side_effect = stop
        response = self.apply()
        self.assert_wait(response, 'delivery_pending')
        self.assertEqual(response['data']['update']['guard']['count'], 1)
        self.resume.assert_called_once_with()
        self.assertTrue(pending.exists())
        pending.unlink()
        self.assertEqual(self.apply(), response)
        self.app.stop.assert_called_once()
        self.assertEqual(self.apply('retry')['data']['update']['status'], 'prepared')
        self.assertTrue(self.bridge.operations.has_unresolved())

    def test_closed_desktop_does_not_skip_notification_created_during_probe(self):
        self.bridge.app = None

        def probe():
            pending = self.data / 'outbox/pending'
            pending.mkdir(parents=True)
            (pending / 'late.json').write_text('{}')
            return Mock(desktop_alive=False)

        self.process.side_effect = probe
        self.assert_wait(self.apply(), 'delivery_pending')
        self.resume.assert_not_called()

    def test_busy_before_stop_leaves_listener_running(self):
        (self.data / 'outbox/pending').mkdir(parents=True)
        (self.data / 'outbox/pending/ready.json').write_text('{}')
        self.assert_wait(self.apply(), 'delivery_pending')
        self.app.stop.assert_not_called()
        self.resume.assert_not_called()

    def test_desktop_changes_during_stop(self):
        def stop():
            self.process.return_value.desktop_alive = None
            return True

        self.app.stop.side_effect = stop
        self.assert_wait(self.apply(), 'task_state_unknown')
        self.resume.assert_called_once()

    def test_unconfirmed_stop_cannot_prepare_or_start_another_listener(self):
        self.app.stop.return_value = False
        self.app.worker.is_alive.return_value = False
        self.assert_wait(self.apply(), 'runtime_stopping')
        self.assertIs(self.bridge.app, self.app)
        self.resume.assert_not_called()

    def timeout(self):
        release = threading.Event()
        self.app.worker.join.side_effect = lambda: release.wait(4)
        self.app.stop.return_value = False
        self.assert_wait(self.apply(), 'runtime_stopping')
        self.resume.assert_not_called()
        thread = self.bridge._pending_resume
        self.assertIsNotNone(thread)
        self.addCleanup(thread.join, 5)
        self.addCleanup(release.set)

        def finish():
            self.app.worker.is_alive.return_value = False
            self.app.stop.return_value = True
            release.set()
            thread.join(4)
            self.assertFalse(thread.is_alive())
        return finish

    def test_late_exit_after_update_timeout_restores_previous_listener_once(self):
        finish = self.timeout()
        finish()
        self.resume.assert_called_once_with()
        self.assert_wait(self.apply(), 'runtime_stopping')
        self.resume.assert_called_once_with()

    def test_explicit_stop_cancels_delayed_restart_even_if_still_stopping(self):
        finish = self.timeout()
        reply = self.bridge.handle(dict(version=1, command='stop_runtime', requestId='stop'))
        self.assertEqual(reply['errorCode'], 'runtime_stop_not_confirmed')
        finish()
        self.resume.assert_not_called()

    def test_shutdown_cancels_delayed_restart(self):
        finish = self.timeout()
        self.bridge.close()
        finish()
        self.resume.assert_not_called()

    def test_external_stop_cancels_delayed_restart(self):
        finish = self.timeout()
        (self.data / 'stop.request').write_text('{}')
        finish()
        self.resume.assert_not_called()

    def test_late_exit_never_restarts_over_another_owner(self):
        finish = self.timeout()
        lock = acquire_file_lock(self.data / 'state/app.lock')
        self.addCleanup(os.close, lock[0])
        finish()
        self.resume.assert_not_called()

    def test_late_exit_with_unconfirmed_gateway_does_not_restart(self):
        finish = self.timeout()
        self.app.gateway_stopped = False
        finish()
        self.resume.assert_not_called()

    def test_unconfirmed_gateway_stop_cannot_prepare(self):
        self.app.gateway_stopped = False
        self.assert_wait(self.apply(), 'runtime_busy')
        self.resume.assert_not_called()

    def test_external_instance_is_never_stopped(self):
        self.bridge.app = None
        lock = acquire_file_lock(self.data / 'state/app.lock')
        self.addCleanup(os.close, lock[0])
        with patch('desktop_bridge.request_stop') as stop:
            response = self.bridge.handle(dict(version=1, requestId='probe', command='get_update_guard'))
            self.assertEqual(response['data']['guard'], {'allowed': False, 'reason': 'runtime_busy'})
            self.assert_wait(self.apply(), 'runtime_busy')
        stop.assert_not_called()
        self.resume.assert_not_called()

    def test_preparation_holds_instance_lock_and_restores_listener_on_write_error(self):
        def fail(*_):
            lock = acquire_file_lock(self.data / 'state/app.lock')
            if lock:
                os.close(lock[0])
                self.fail('another listener could acquire the slot')
            raise OSError('disk full')

        with patch('desktop_update.atomic_write_json', side_effect=fail):
            self.assertEqual(self.apply()['status'], 'unknown')
        self.assertFalse(self.bridge.operations.has_unresolved())
        self.resume.assert_called_once()
        lock = acquire_file_lock(self.data / 'state/app.lock')
        self.assertIsNotNone(lock)
        os.close(lock[0])

    def test_recovery_failure_is_not_a_normal_wait(self):
        from desktop_bridge import BridgeError

        def stop():
            (self.data / 'setup-pending.json').write_text('{}')
            return True

        self.app.stop.side_effect = stop
        self.resume.side_effect = BridgeError('runtime_start_failed')
        reply = self.apply()
        self.assertEqual(reply['status'], 'unknown')
        self.assertEqual(reply['errorCode'], 'runtime_start_failed')
        self.assertFalse(self.bridge.update_receipt.path.exists())
        self.assertFalse(self.bridge.operations.has_unresolved())

    def test_invalid_package_does_not_interrupt_monitor(self):
        self.params['sha256'] = ''
        self.assertEqual(self.apply()['status'], 'unknown')
        self.app.stop.assert_not_called()

    def test_process_exit_during_intent_publication_keeps_recoverable_receipt(self):
        import subprocess

        child = """
import os, sys, json
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, sys.argv[1])
from ui_operations import OperationJournal
from desktop_update import UpdateReceipt
from runtime_io import atomic_write_json
data = Path(sys.argv[2])
op = sys.argv[3]
params = json.loads(sys.argv[4])
journal = OperationJournal(data/'state/ui-operations.sqlite3')
receipt = UpdateReceipt(data, data.parent/'app.exe', journal)
assert journal.begin(op,'begin_update',params) is None

def interrupt(path, value):
    if op == 'after-file':
        atomic_write_json(path, value)
    os._exit(81)

with patch('desktop_update.atomic_write_json', side_effect=interrupt):
    receipt.prepare(op, params)
"""
        for ident in ('before-file', 'after-file'):
            with self.subTest(crash=ident):
                result = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-c', child,
                                         str(Path(__file__).resolve().parents[1] / 'src/codex_desktop_weixin'),
                                         str(self.data), ident, json.dumps(self.params)],
                                        timeout=12)
                self.assertEqual(result.returncode, 81)
                if ident == 'after-file':
                    self.assertEqual(self.bridge.update_receipt.read()['status'], 'pending')
                self.bridge.update_receipt.reconcile()
                if ident == 'after-file':
                    self.assertEqual(self.bridge.update_receipt.read()['status'], 'interrupted')
                self.assertFalse(self.bridge.operations.has_unresolved())
                self.assertEqual(self.apply(ident)['status'], 'unknown')
                self.app.stop.assert_not_called()
                self.bridge.update_receipt.validate(self.params)
        self.assertEqual(self.apply('fresh')['data']['update']['status'], 'prepared')
        self.bridge.update_receipt.reconcile()
        self.assertTrue(self.bridge.operations.has_unresolved())
        self.assertEqual(self.bridge.update_receipt.read()['status'], 'pending')

    def test_interrupted_publish_cannot_clear_a_different_or_legacy_intent(self):
        from runtime_io import atomic_write_json
        journal = self.bridge.operations
        journal.begin('prior', 'begin_update', self.params)
        marker = dict(operationId='prior', sourceVersion=self.params['sourceVersion'],
                      targetVersion=self.params['version'], sha256=self.params['sha256'],
                      preparedAt=1, status='pending')
        receipt = self.bridge.update_receipt
        for value in (marker, dict(marker, journalCommitRequired=True, sha256='b' * 64),
                      dict(marker, journalCommitRequired=True, targetVersion='1.0.2'),
                      dict(marker, journalCommitRequired=True, operationId='absent')):
            atomic_write_json(receipt.path, value)
            receipt.reconcile()
            self.assertEqual(receipt.read(), value)
            with self.assertRaisesRegex(ValueError, 'update_already_pending'):
                receipt.validate(self.params)

    def test_recovery_does_not_overwrite_a_newer_preparation(self):
        from runtime_io import atomic_write_json
        receipt = self.bridge.update_receipt
        marker = dict(operationId='first', sourceVersion=self.params['sourceVersion'],
                      targetVersion=self.params['version'], sha256=self.params['sha256'],
                      status='pending', journalCommitRequired=True, preparedAt=1)
        self.bridge.operations.begin('first', 'begin_update', self.params)
        latest = dict(marker, operationId='second', preparedAt=2)
        atomic_write_json(receipt.path, latest)
        with patch.object(receipt, 'read', side_effect=[marker, latest]):
            receipt.reconcile()
        self.assertEqual(receipt.read(), latest)
        self.assertEqual(self.bridge.operations.get('first')['status'], 'unknown')

    def stage(self, ident='deferred'):
        self.params['confirmOnShutdown'] = True
        self.assertEqual(self.apply(ident)['data']['update']['status'], 'prepared')
        return self.bridge.update_receipt.read()

    def reopen(self):
        bridge = DesktopBridge(self.data.parent / 'home', self.data, self.bridge.startup_executable)
        bridge.packaged = True
        return bridge

    def shutdown_for_install(self, operation='deferred'):
        return self.bridge.handle(dict(version=1, requestId='close-' + operation, command='shutdown',
                                       params={'updateOperationId': operation}))

    def test_host_exit_before_shutdown_releases_only_unarmed_request(self):
        self.stage()
        reopened = self.reopen()
        reopened.update_receipt.reconcile()
        self.assertFalse(reopened.operations.has_unresolved())
        self.assertEqual(reopened.update_receipt.read()['status'], 'interrupted')
        self.assertEqual(reopened.operations.get('deferred')['status'], 'unknown')
        self.assertEqual(self.apply('deferred')['status'], 'unknown')
        self.assertEqual(self.shutdown_for_install()['status'], 'unknown')
        self.assertFalse(reopened.operations.has_unresolved())
        self.assertEqual(reopened.handle(dict(version=1, requestId='fresh', command='begin_update',
                                              params=self.params))['data']['update']['status'], 'prepared')

    def test_authorized_handoff_is_not_cleared_on_restart_or_by_plain_shutdown(self):
        self.stage()
        self.assertEqual(self.shutdown_for_install()['data'], {'stopped': True, 'updateOperationId': 'deferred'})
        reopened = self.reopen()
        reopened.update_receipt.reconcile()
        self.assertTrue(reopened.operations.has_unresolved())
        self.assertEqual(reopened.update_receipt.read()['status'], 'pending')
        self.assertEqual(reopened._update_guard(), {'allowed': False, 'reason': 'update_pending'})
        retry = reopened.handle(dict(version=1, requestId='new', command='begin_update', params=self.params))
        self.assertEqual(retry['data']['update']['guard']['reason'], 'update_pending')
        self.assertEqual(reopened.handle(dict(version=1, requestId='quit', command='shutdown'))['data'],
                         {'stopped': True})
        self.assertTrue(reopened.operations.has_unresolved())

    def test_regular_shutdown_cannot_authorize_an_update(self):
        self.stage()
        result = self.bridge.handle(dict(version=1, requestId='close', command='shutdown'))
        self.assertEqual(result['data'], {'stopped': True})
        reopened = self.reopen()
        reopened.update_receipt.reconcile()
        self.assertFalse(reopened.operations.has_unresolved())
        self.assertEqual(reopened.update_receipt.read()['status'], 'interrupted')

    def test_another_bridge_cannot_authorize_preparation(self):
        self.stage()
        other = self.reopen()
        result = other.handle(dict(version=1, requestId='close', command='shutdown',
                                   params={'updateOperationId': 'deferred'}))
        self.assertEqual(result['status'], 'unknown')
        self.assertFalse(other.operations.has_unresolved())

    def test_shutdown_requires_original_preparation_and_id(self):
        from runtime_io import atomic_write_json
        marker = self.stage()
        receipt = self.bridge.update_receipt
        atomic_write_json(receipt.path, dict(marker, sha256='b' * 64))
        self.assertEqual(self.shutdown_for_install()['status'], 'unknown')
        self.assertFalse(self.bridge.operations.has_unresolved())
        self.assertEqual(receipt.read()['sha256'], 'b' * 64)

    def test_shutdown_with_wrong_operation_does_not_arm_install(self):
        self.stage()
        self.assertEqual(self.shutdown_for_install('different')['status'], 'unknown')
        self.assertFalse(self.bridge.operations.has_unresolved())

    def test_last_moment_delivery_blocks_shutdown_authorization(self):
        self.stage()
        pending = self.data / 'outbox/pending'
        pending.mkdir(parents=True, exist_ok=True)
        (pending / 'late.json').write_text('{}')
        self.assertEqual(self.shutdown_for_install()['status'], 'unknown')
        self.assertFalse(self.bridge.operations.has_unresolved())
        self.assertTrue((pending / 'late.json').exists())

    def test_process_crash_on_either_side_of_shutdown_authorization(self):
        import subprocess

        script = """
import os, sys, json
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, sys.argv[1])
from desktop_bridge import DesktopBridge
root = Path(sys.argv[2])
bridge = DesktopBridge(root/'home', root/'data', root/'app.exe')
bridge.packaged = True
op = sys.argv[3]
with patch('process_watch.get_codex_desktop_process_status') as probe:
    probe.return_value.desktop_alive = False
    reply = bridge.handle(dict(version=1, requestId=op, command='begin_update', params=json.loads(sys.argv[4])))
    assert reply['data']['update']['status']=='prepared'
    if op=='after':
        ack=bridge.handle(dict(version=1, requestId='quit', command='shutdown', params={'updateOperationId':op}))
        assert ack['data']['updateOperationId']==op
    os._exit(82)
"""
        for stage in ('before', 'after'):
            with self.subTest(stage=stage):
                result = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-c', script,
                                         str(Path(__file__).resolve().parents[1] / 'src/codex_desktop_weixin'),
                                         str(self.data.parent), stage, json.dumps(dict(self.params, confirmOnShutdown=True))],
                                        timeout=12)
                self.assertEqual(result.returncode, 82)
                reopened = self.reopen()
                reopened.update_receipt.reconcile()
                self.assertEqual(reopened.operations.has_unresolved(), stage == 'after')
                self.assertEqual(reopened.operations.get(stage)['status'], 'unknown')
                self.assertEqual(reopened.update_receipt.read()['status'],
                                 'pending' if stage == 'after' else 'interrupted')

    def test_interrupted_abort_is_reconciled_from_the_exact_saved_reply(self):
        self.stage()
        self.assertEqual(self.shutdown_for_install()['status'], 'confirmed')
        restarted = self.reopen()
        with patch('desktop_update.atomic_write_json', side_effect=OSError('full')):
            with self.assertRaises(OSError):
                restarted.update_receipt.fail('deferred')
        self.assertEqual(restarted.operations.get('deferred')['errorCode'], 'update_install_not_confirmed')
        self.assertTrue(restarted.update_receipt.pending())
        other = self.reopen()
        other.update_receipt.reconcile()
        self.assertFalse(other.update_receipt.pending())
        self.assertEqual(other.update_receipt.read()['status'], 'failed')
        self.assertEqual(other.operations.get('deferred')['status'], 'unknown')
        other.update_receipt.validate(self.params)

    def test_final_result_never_changes_an_unrelated_operation_or_later_marker(self):
        from runtime_io import atomic_write_json

        self.stage()
        self.assertEqual(self.shutdown_for_install()['status'], 'confirmed')
        reopened = self.reopen()
        receipt = reopened.update_receipt
        original = receipt.read()
        journal = reopened.operations
        journal.begin('change', 'begin_rebind', {})
        for bad in (dict(original, operationId='change'), dict(original, sha256='e' * 64),
                    dict(original, targetVersion='2.0.0'), dict(original, operationId='missing')):
            atomic_write_json(receipt.path, bad)
            self.assertFalse(receipt.finish(bad, 'installed'))
            self.assertEqual(receipt.read(), bad)
            self.assertEqual(journal.get('change')['status'], 'unknown')
            self.assertEqual(journal.get('deferred')['status'], 'unknown')
        newer = dict(original, operationId='other')
        atomic_write_json(receipt.path, newer)
        self.assertFalse(receipt.finish(original, 'installed'))
        self.assertEqual(receipt.read(), newer)
        self.assertEqual(journal.get('deferred')['status'], 'unknown')

    def test_recovery_preserves_another_preparation_after_the_original_abort(self):
        self.stage()
        self.assertEqual(self.shutdown_for_install()['status'], 'confirmed')
        receipt = self.reopen().update_receipt
        original = receipt.read()
        receipt.fail('deferred')
        later = self.reopen()
        request = dict(version=1, command='begin_update', requestId='next', params=self.params)
        self.assertEqual(later.handle(request)['data']['update']['status'], 'prepared')
        self.assertFalse(receipt.finish(original, 'failed', 'update_install_not_confirmed'))
        self.assertEqual(receipt.read()['operationId'], 'next')
        self.assertTrue(receipt.pending())

    def test_lock_contention_prevents_authorization(self):
        self.stage()
        lock = acquire_file_lock(self.data / 'state/app.lock')
        self.assertIsNotNone(lock)
        try:
            self.assertEqual(self.shutdown_for_install()['status'], 'unknown')
        finally:
            os.close(lock[0])
        self.assertFalse(self.bridge.operations.has_unresolved())

    def test_staged_release_excludes_other_reservations_at_shutdown(self):
        self.stage()
        journal = self.bridge.operations
        journal.begin('binding', 'begin_rebind', {})
        self.assertEqual(self.shutdown_for_install()['status'], 'unknown')
        journal.finish('binding', {'status': 'confirmed'})
        self.assertFalse(journal.has_unresolved())
        self.reopen().update_receipt.reconcile()
        self.assertFalse(self.bridge.update_receipt.pending())

    def test_silent_protocol_downgrade_is_rejected_before_stopping(self):
        for index, flag in enumerate((False, 'true', 1, None)):
            self.params['confirmOnShutdown'] = flag
            self.assertEqual(self.apply(str(index))['status'], 'unknown')
        self.app.stop.assert_not_called()

    def test_aborted_update_can_finish_even_if_journal_capacity_is_exhausted(self):
        self.assertEqual(self.apply('old')['data']['update']['status'], 'prepared')
        journal = self.bridge.operations
        with journal._connect() as db:
            db.executemany("INSERT INTO operations VALUES (?,?,?,?)", (
                (str(i), 'x', 9999999999, json.dumps({'status': 'confirmed'})) for i in range(4095)))
        reopened = self.reopen()
        request = dict(version=1, requestId='abort', command='fail_update', params={'operationId': 'old'})
        self.assertEqual(reopened.handle(request)['status'], 'confirmed')
        self.assertFalse(journal.has_unresolved())
        self.assertEqual(journal.get('old')['status'], 'unknown')
        self.assertEqual(reopened.update_receipt.read()['status'], 'failed')

    def test_preflight_crash_retains_deduplication_without_stalling_updates(self):
        journal = self.bridge.operations
        self.assertIsNone(journal.begin('apply', 'begin_update', self.params))
        self.assertFalse(journal.has_unresolved())
        self.assertEqual(self.apply()['status'], 'unknown')
        self.app.stop.assert_not_called()

    def test_competing_operation_blocks_intent_even_after_last_guard(self):
        journal = self.bridge.operations
        journal.begin('apply', 'begin_update', self.params)
        publish = Mock()
        journal.begin('change', 'begin_rebind', {})
        with self.assertRaises(ValueError):
            journal.arm_update('apply', self.params, publish)
        self.assertTrue(journal.has_unresolved())
        journal.finish('change', {'status': 'confirmed'})
        self.assertFalse(journal.has_unresolved())
        with self.assertRaises(ValueError):
            journal.arm_update('apply', {**self.params, 'sha256': 'b' * 64}, publish)
        publish.assert_not_called()
        journal.arm_update('apply', self.params, publish)
        publish.assert_called_once_with()
        self.assertTrue(journal.has_unresolved())
        with self.assertRaises(ValueError):
            journal.arm_update('apply', self.params, publish)


class DesktopUpdateTests(IsolatedUpdateTest):
    def test_update_receipt_survives_restart_and_requires_matching_committed_install(self):
        with tempfile.TemporaryDirectory() as temporary, patch('package_install.registry_snapshot', return_value={}):
            root = Path(temporary)
            with patch.dict(os.environ, {'LOCALAPPDATA': str(root / 'local')}):
                program = root / 'program'
                program.mkdir()
                manifest = program / 'build-manifest.json'
                manifest.write_text(json.dumps({'version':'1.0.0', 'files':{}}))
                bridge = DesktopBridge(root/'codex', root/'data', program/'codex-qq-desktop.exe')
                bridge.packaged = True
                request = dict(version=1, requestId='upgrade', command='begin_update',
                               params=dict(version='1.0.1', sourceVersion='1.0.0', sha256='a'*64))
                self.assertEqual(bridge.handle(request)['status'], 'confirmed')
                self.assertTrue(bridge.operations.has_unresolved())
                self.assertEqual(bridge.handle(request)['status'], 'unknown')
                reopened = DesktopBridge(root/'codex', root/'data', program/'codex-qq-desktop.exe')
                reopened.update_receipt.reconcile()  # No installer was started.
                self.assertEqual(reopened.operations.get('upgrade')['status'], 'unknown')
                incoming = root / 'incoming.json'
                incoming.write_text(json.dumps({'version':'1.0.1', 'files':{}}))
                bootstrap = root/'bootstrap'
                bootstrap.mkdir()
                tx = InstallTransaction(program)
                tx.prepare(incoming, bootstrap, 123, watch=False)
                manifest.write_text(json.dumps({'version':'1.0.1', 'files':{}}))
                reopened.update_receipt.reconcile()  # New files alone do not prove commit.
                self.assertTrue(reopened.operations.has_unresolved())
                tx.commit()
                reopened.update_receipt.reconcile()
                self.assertEqual(reopened.operations.get('upgrade')['data']['update']['status'], 'installed')
                self.assertFalse(reopened.operations.has_unresolved())

    @patch('package_install.registry_restore')
    @patch('package_install.registry_snapshot', return_value={})
    def test_rollback_finishes_original_intent_without_reinstalling(self, *_):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with patch.dict(os.environ, {'LOCALAPPDATA': str(root/'local')}):
                program = root/'program'
                program.mkdir()
                (program/'build-manifest.json').write_text(json.dumps({'version':'1.0.0', 'files':{}}))
                bridge = DesktopBridge(root/'codex', root/'data', program/'codex-qq-desktop.exe')
                bridge.packaged = True
                request = dict(version=1, requestId='rollback', command='begin_update',
                               params=dict(version='1.0.1', sourceVersion='1.0.0', sha256='a'*64))
                request['params']['confirmOnShutdown'] = True
                self.assertEqual(bridge.handle(request)['data']['update']['status'], 'prepared')
                ack = bridge.handle(dict(version=1, requestId='close', command='shutdown',
                                         params={'updateOperationId': 'rollback'}))
                self.assertEqual(ack['data'], {'stopped': True, 'updateOperationId': 'rollback'})
                bridge = DesktopBridge(root/'codex', root/'data', program/'codex-qq-desktop.exe')
                bridge.packaged = True
                incoming = root/'incoming.json'
                incoming.write_text(json.dumps({'version':'1.0.1', 'files':{}}))
                bootstrap=root/'bootstrap'
                bootstrap.mkdir()
                tx=InstallTransaction(program)
                tx.prepare(incoming, bootstrap, 123, watch=False)
                (program/'build-manifest.json').write_text(json.dumps({'version':'1.0.1', 'files':{}}))
                tx.rollback()
                bridge.update_receipt.reconcile()
                self.assertEqual(bridge.operations.get('rollback')['errorCode'], 'update_rolled_back')
                self.assertFalse(bridge.operations.has_unresolved())
                self.assertEqual(bridge.handle(request)['errorCode'], 'update_rolled_back')
