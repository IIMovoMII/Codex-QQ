from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / "src/codex_desktop_weixin"
sys.path.insert(0, str(PACKAGE))

from desktop_bridge import (
    DesktopBridge,
    MAX_FRAME_BYTES,
    serve,
    main,
    validate_request,
)
from resident_app import startup_command


class FakeApp:
    stopping = False
    gateway_stopped = True
    starts = 0
    stops = 0

    def __init__(self, _codex_home: Path, _data_dir: Path) -> None:
        self.worker = None

    def start(self) -> bool:
        type(self).starts += 1
        self.worker = object()
        return True

    def stop(self) -> None:
        type(self).stops += 1


class ProtocolOutputTests(unittest.TestCase):
    def test_unconfirmed_gateway_stop_keeps_configuration_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            bridge = DesktopBridge(base / 'home', base / 'data', base / 'test.exe')
            owner = Mock(stopping=False, gateway_stopped=False)
            owner.stop.return_value = True
            bridge.app = owner
            with patch.object(bridge.configuration, 'begin') as begin:
                result = bridge.handle(dict(requestId='rebind', version=1, command='begin_rebind', params={}))
                begin.assert_not_called()
            self.assertEqual(result['errorCode'], 'runtime_stop_not_confirmed')
            with (patch('desktop_bridge.request_stop', return_value={'cc_connect_stopped': False}),
                  self.assertRaisesRegex(Exception, 'runtime_stop_not_confirmed')):
                bridge._stop_runtime()

    def test_closed_owner_cannot_authorize_switch_over_new_instance(self):
        from runtime_io import acquire_file_lock
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            data = base / 'data'
            bridge = DesktopBridge(base / 'home', data, base / 'test.exe')
            bridge.app = Mock(stopping=False, gateway_stopped=True)
            bridge.app.stop.return_value = True
            lock = acquire_file_lock(data / 'state/app.lock')
            try:
                with self.assertRaisesRegex(Exception, 'runtime_stop_not_confirmed'):
                    bridge._stop_runtime()
            finally:
                os.close(lock[0])

    def test_shutdown_ack_and_eof_share_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            bridge = DesktopBridge(base / 'home', base / 'data', base / 'test.exe')
            source = io.BytesIO(b'{"version":1,"requestId":"bye","command":"shutdown","params":{}}\n')
            output = io.BytesIO()
            with (patch.object(bridge.configuration, 'close') as config,
                  patch.object(bridge.setup, 'close') as setup):
                self.assertEqual(serve(bridge, stdin=source, stdout=output), 0)
                config.assert_called_once_with()
                setup.assert_called_once_with()
            self.assertTrue(json.loads(output.getvalue())['data']['stopped'])

    def test_broken_host_pipe_always_closes_runtime_once(self):

        bridge = Mock()
        bridge.handle.return_value = {"status": "confirmed"}
        sink = Mock()
        sink.write.side_effect = BrokenPipeError('host closed')
        with self.assertRaises(BrokenPipeError):
            serve(bridge, stdin=io.BytesIO(b'{"command":"get_snapshot"}\n'), stdout=sink)
        bridge.close.assert_called_once_with()

    def test_close_still_releases_monitor_when_setup_cleanup_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            bridge = DesktopBridge(base / 'codex', base / 'data', base / 'test.exe')
            with (patch.object(bridge.configuration, 'close', side_effect=OSError('interrupted')),
                  patch.object(bridge.setup, 'close') as finish,
                  patch.object(bridge, '_stop_owned_runtime') as release):
                with self.assertRaises(OSError):
                    bridge.close()
                finish.assert_called_once_with()
                release.assert_called_once_with(closing=True)

    def test_unexpected_worker_exit_releases_runtime_while_host_stays_open(self):
        import queue
        from launcher import read_monitor_pid
        from resident_app import ResidentApplication

        fail = threading.Event()
        stopped = threading.Event()

        class BrokenMonitor:
            def __init__(self, config):
                self.events = queue.Queue()

            def run(self, on_started):
                on_started()
                fail.wait(5)
                raise RuntimeError('simulated monitor failure')

        def stop_gateway(*args, **kwargs):
            stopped.set()
            return {'cc_connect_stopped': True}

        with (tempfile.TemporaryDirectory() as tmp,
              patch('resident_app.DesktopMonitor', BrokenMonitor),
              patch('resident_app.persist_native_endpoint'),
              patch('resident_app.read_cc_connect_pid', return_value=None),
              patch('resident_app.stop_cc_connect_service', side_effect=stop_gateway) as stop):
            base = Path(tmp)
            data = base / 'data'
            bridge = DesktopBridge(base / 'home', data, base / 'test.exe')
            bridge._start_runtime()
            old = bridge.app
            try:
                fail.set()
                self.assertTrue(old.ended.wait(3))
                self.assertTrue(stopped.wait(2))
                self.assertIsNone(read_monitor_pid(data))
                self.assertEqual(old.error_type, 'RuntimeError')
                self.assertTrue(old.stop())
                self.assertFalse(json.loads((data / 'state/app.json').read_text('utf-8'))['ready'])
                stop.assert_called_once()
                fail.clear()
                contender = ResidentApplication(base / 'home', data)
                try:
                    self.assertTrue(contender.start())
                    bridge._stop_owned_runtime()
                    self.assertEqual(read_monitor_pid(data, require_ready=True), os.getpid())
                finally:
                    fail.set()
                    contender.stop()
            finally:
                fail.set()
                bridge._stop_owned_runtime()

    def test_slow_stop_keeps_ownership_until_worker_exits(self):
        from launcher import read_monitor_pid
        from resident_app import ResidentApplication
        import queue

        release = threading.Event()
        class SlowMonitor:
            def __init__(self, config):
                self.events = queue.Queue()
                self.exit_requested = False

            def run(self, on_started):
                on_started()
                release.wait(10)

        with (tempfile.TemporaryDirectory() as tmp,
              patch('resident_app.DesktopMonitor', SlowMonitor),
              patch('resident_app.persist_native_endpoint'),
              patch('resident_app.read_cc_connect_pid', return_value=None),
              patch('resident_app.stop_cc_connect_service', return_value={'cc_connect_stopped': True}) as stop):
            base = Path(tmp)
            data = base / 'data'
            bridge = DesktopBridge(base / 'home', data, base / 'test.exe')
            bridge._start_runtime()
            old = bridge.app
            join = old.worker.join
            try:
                with patch.object(old.worker, 'join', side_effect=lambda timeout=None: join(
                        0 if timeout is not None else None)):
                    with self.assertRaisesRegex(Exception, 'runtime_stop_not_confirmed'):
                        bridge._stop_runtime()
                    self.assertIs(bridge.app, old)
                    self.assertTrue(old.worker.is_alive())
                    self.assertIsNone(read_monitor_pid(data, require_ready=True))
                    self.assertEqual(read_monitor_pid(data), os.getpid())
                    guard = bridge.handle(dict(requestId='guard', version=1, command='get_update_guard', params={}))
                    self.assertEqual(guard['data']['guard'], {'allowed': False, 'reason': 'runtime_stopping'})
                    contender = ResidentApplication(base / 'home', data)
                    try:
                        self.assertFalse(contender.start())
                    finally:
                        contender.stop()
                    with self.assertRaisesRegex(Exception, 'runtime_stop_not_confirmed'):
                        bridge._start_runtime()
                    with patch.object(bridge.configuration, 'begin') as begin:
                        result = bridge.handle(dict(requestId='switch', version=1, command='begin_rebind', params={}))
                        self.assertEqual(result['errorCode'], 'runtime_stop_not_confirmed')
                        begin.assert_not_called()
                    stop.assert_not_called()
            finally:
                release.set()
                join(3)
                bridge._stop_owned_runtime()
            self.assertFalse(old.worker.is_alive())
            stop.assert_called_once()
            self.assertIsNone(read_monitor_pid(data))
            release.clear()
            try:
                bridge._start_runtime()
                self.assertIsNot(bridge.app, old)
                self.assertTrue(old.stop())
                self.assertEqual(read_monitor_pid(data, require_ready=True), os.getpid())
            finally:
                release.set()
                bridge._stop_owned_runtime()

    def test_resident_worker_event_cannot_poison_next_native_reply(self):
        class NoisyBridge:
            def handle(self, request):
                # Match Monitor._emit's worker-thread console event shape.
                worker = threading.Thread(target=lambda: print('{"state":"completed"}', flush=True))
                worker.start()
                worker.join()
                return {'requestId': request['requestId'], 'operationId': request['requestId'],
                        'status': 'confirmed', 'preview': False}

            def close(self):
                pass

        source = io.BytesIO(b'{"requestId":"first"}\n{"requestId":"after-completion"}\n')
        wire = io.BytesIO()
        console = io.StringIO()
        output = io.TextIOWrapper(wire, encoding='utf-8')
        try:
            with patch('desktop_bridge.DesktopBridge', return_value=NoisyBridge()), \
                    patch('sys.stdin', SimpleNamespace(buffer=source)), \
                    patch('sys.stdout', output), patch('sys.stderr', console):
                self.assertEqual(main(['--host-handshake', '--startup-executable', str(Path(__file__).resolve())]), 0)
            output.flush()
            replies = [json.loads(line) for line in wire.getvalue().splitlines()]
            self.assertEqual([reply['requestId'] for reply in replies], ['first', 'after-completion'])
            self.assertEqual(console.getvalue().count('"state":"completed"'), 2)
        finally:
            output.detach()


class FakeRegistryKey:
    def __init__(self, registry, path):
        self.registry = registry
        self.path = path

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class FakeRegistry:
    HKEY_CURRENT_USER = object()
    KEY_READ = 1
    KEY_SET_VALUE = 2
    REG_SZ = 1
    REG_BINARY = 3

    def __init__(self):
        self.values = {}

    def OpenKey(self, _root, path, *_args):
        if path not in self.values:
            raise FileNotFoundError(path)
        return FakeRegistryKey(self, path)

    def CreateKeyEx(self, _root, path, *_args):
        self.values.setdefault(path, {})
        return FakeRegistryKey(self, path)

    def QueryValueEx(self, key, name):
        if name not in self.values[key.path]:
            raise FileNotFoundError(name)
        return self.values[key.path][name]

    def SetValueEx(self, key, name, _reserved, kind, value):
        self.values[key.path][name] = (value, kind)

    def DeleteValue(self, key, name):
        if name not in self.values[key.path]:
            raise FileNotFoundError(name)
        del self.values[key.path][name]


class RegistryStore:
    def __init__(self, registry): self.registry = registry
    def read(self):
        import base64, desktop_bridge as d
        run = self.registry.values.get(d.RUN_KEY, {}).get(d.RUN_VALUE)
        approval = self.registry.values.get(d.STARTUP_APPROVED_KEY, {}).get(d.RUN_VALUE)
        return {"run": {"kind": run[1], "value": run[0]} if run else None,
                "approval": {"kind": approval[1], "value": base64.b64encode(approval[0]).decode()} if approval else None}
    def write(self, value):
        import base64, desktop_bridge as d
        for field, path in (("run", d.RUN_KEY), ("approval", d.STARTUP_APPROVED_KEY)):
            item = value[field]
            values = self.registry.values.setdefault(path, {})
            if item is None: values.pop(d.RUN_VALUE, None)
            else: values[d.RUN_VALUE] = (base64.b64decode(item['value']) if field == 'approval' else item['value'], item['kind'])
        return self.read()

class DesktopBridgeTests(unittest.TestCase):
    def setUp(self) -> None:
        FakeApp.starts = 0
        FakeApp.stops = 0
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.bridge = DesktopBridge(root / "codex", root / "data", root / "launcher.exe",
                                     app_factory=FakeApp)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_expired_unknown_receipts_keep_deduplication_without_using_active_capacity(self):
        from ui_operations import OperationConflict
        journal = self.bridge.operations
        fingerprint = journal.fingerprint('open_codex', {})
        with journal._connect() as db:
            db.executemany('INSERT INTO operations VALUES (?,?,?,?)', (
                (str(i), fingerprint, 0, json.dumps({'status': 'unknown', 'errorCode': 'unconfirmed'}))
                for i in range(4096)))
        self.assertIsNone(journal.begin('next', 'patch_preferences', {'theme': 'dark'}))
        self.assertEqual(journal.begin('4', 'open_codex', {})['errorCode'], 'unconfirmed')
        self.assertEqual(journal.get('4')['status'], 'unknown')
        with self.assertRaisesRegex(OperationConflict, 'operation_id_reused'):
            journal.begin('4', 'patch_preferences', {})
        self.assertFalse(journal.has_unresolved())
        with journal._connect() as db:
            db.execute('UPDATE operations SET response=NULL')
        self.assertTrue(journal.has_unresolved())
        with self.assertRaisesRegex(OperationConflict, 'operation_journal_full'):
            journal.begin('another', 'open_codex', {})

    def test_recent_unknown_results_remain_queryable_without_filling_the_journal(self):
        from ui_operations import OperationConflict
        journal = self.bridge.operations
        fingerprint = journal.fingerprint('send_test_message', {})
        with journal._connect() as db:
            db.executemany('INSERT INTO operations VALUES (?,?,?,?)', (
                (str(i), fingerprint, 9999999999, json.dumps({'status': 'unknown', 'errorCode': 'uncertain'}))
                for i in range(4096)))
        self.assertIsNone(journal.begin('save', 'patch_preferences', {'theme': 'dark'}))
        self.assertEqual(journal.begin('1', 'send_test_message', {})['errorCode'], 'uncertain')
        with self.assertRaisesRegex(OperationConflict, 'operation_id_reused'):
            journal.begin('1', 'patch_preferences', {})

    def test_legacy_lookup_does_not_require_live_qq_settings(self):
        self._legacy_reservation('old-external', 'open_allowed_url', {'url': 'https://q.qq.com/'})
        self._legacy_reservation('foreign', 'open_allowed_url', {'url': 'https://example.org/'})
        with patch.object(self.bridge, '_settings', side_effect=ValueError('unavailable')):
            self.assertEqual(self._recover_host()['status'], 'confirmed')
        with self.bridge.operations._connect() as db:
            self.assertEqual(list(db.execute('SELECT id FROM operations WHERE response IS NULL')), [('foreign',)])

    def test_open_folder_interruption_never_prevents_install_or_replays(self):
        params = {'folder': 'logs'}
        journal = self.bridge.operations
        journal.begin('folder', 'open_known_folder', params)
        self.assertFalse(journal.has_unresolved())
        self.assertEqual(journal.begin('folder', 'open_known_folder', params)['status'], 'unknown')
        self._legacy_reservation('old-folder', 'open_known_folder', params)
        self._legacy_reservation('old-export', 'export_diagnostics', {})
        self._legacy_reservation('real-binding', 'complete_binding', {})
        self.assertEqual(self._recover_host()['status'], 'confirmed')
        with journal._connect() as db:
            rows = list(db.execute('SELECT id FROM operations WHERE response IS NULL'))
        self.assertEqual(rows, [('real-binding',)])
        self.assertEqual(journal.get('old-export')['status'], 'unknown')
        self.assertEqual(journal.get('old-folder')['status'], 'unknown')

    def test_interrupted_preferences_leave_receipt_but_do_not_freeze_updates(self):
        request = dict(version=1, requestId='theme', command='patch_preferences',
                       params={'theme': 'dark'})
        with patch.object(self.bridge.operations, 'finish', side_effect=OSError):
            self.assertEqual(self.bridge.handle(request)['status'], 'unknown')
        base = Path(self.temp.name)
        reopened = DesktopBridge(base / 'codex', base / 'data', base / 'launcher.exe')
        self.assertEqual(reopened.preferences()['theme'], 'dark')
        revision = reopened.preferences()['revision']
        self.assertEqual(reopened.handle(request)['status'], 'unknown')
        self.assertEqual(reopened.preferences()['revision'], revision)
        with patch('process_watch.get_codex_desktop_process_status',
                   return_value=SimpleNamespace(desktop_alive=False)):
            def check(ident):
                return reopened.handle(dict(version=1, requestId=ident,
                                            command='get_update_guard'))['data']['guard']
            self.assertTrue(check('before')['allowed'])
            self._legacy_reservation('install', 'begin_update', {})
            self.assertEqual(check('after')['reason'], 'operation_pending')

    def _legacy_reservation(self, ident, command, params):
        journal = self.bridge.operations
        with journal._connect() as db:
            db.execute('INSERT INTO operations VALUES (?,?,?,NULL)',
                       (ident, journal.fingerprint(command, params), 0))

    def _recover_host(self, ident='new-host'):
        with (patch.object(self.bridge, '_startup_status', return_value={'verified': False}),
              patch.object(self.bridge.login_evidence, 'observe_launch')):
            return self.bridge.handle(dict(version=1, command='host_ready', requestId=ident))

    def test_legacy_preference_and_ready_receipts_survive_recovery_without_replay(self):
        self.bridge.preference_path.parent.mkdir(exist_ok=True)
        original = b'{"version":1,"theme":"dark","revision":8}'
        self.bridge.preference_path.write_bytes(original)
        saved = {'theme': 'dark', 'expectedRevision': 7}
        self._legacy_reservation('theme-old', 'patch_preferences', saved)
        self._legacy_reservation('boot-old', 'host_ready', {})
        journal = self.bridge.operations
        self.assertTrue(journal.has_unresolved())
        self.assertEqual(self._recover_host()['status'], 'confirmed')
        self.assertFalse(journal.has_unresolved())
        for operation in ('boot-old', 'theme-old'):
            self.assertEqual(journal.get(operation)['status'], 'unknown')
        reply = self.bridge.handle(dict(version=1, command='patch_preferences',
                                        requestId='theme-old', params=saved))
        self.assertEqual(reply['errorCode'], 'operation_interrupted_check_result')
        self.assertEqual(self.bridge.preference_path.read_bytes(), original)
        with journal._connect() as db:
            # An older application must still be able to write its four columns.
            db.execute('INSERT INTO operations VALUES (?,?,?,NULL)', ('other', 'unknown', 0))
        self.assertTrue(journal.has_unresolved())

    def test_recovery_preserves_install_binding_and_unproven_preferences(self):
        self.bridge.preference_path.parent.mkdir(exist_ok=True)
        self.bridge.preference_path.write_text('{"version":1,"theme":"dark","revision":8}', 'utf8')
        pending = {
            'install': ('begin_update', {}),
            'binding': ('begin_rebind', {}),
            'unknown': ('unknown', {}),
            'wrong-value': ('patch_preferences', {'theme': 'light', 'expectedRevision': 7}),
            'old-revision': ('patch_preferences', {'theme': 'dark', 'expectedRevision': 1}),
            'missing-field': ('patch_preferences', {'motion': True, 'expectedRevision': 7}),
            'no-revision': ('patch_preferences', {'theme': 'dark'}),
        }
        for ident, (command, params) in pending.items():
            self._legacy_reservation(ident, command, params)
        self.bridge.operations.begin('tracked', 'begin_rebind', {}, setup=True)
        self._legacy_reservation('matched', 'patch_preferences', {'theme': 'dark', 'expectedRevision': 7})
        self.assertEqual(self._recover_host()['status'], 'confirmed')
        self.assertTrue(self.bridge.operations.has_unresolved())
        with self.bridge.operations._connect() as db:
            remaining = {row[0] for row in db.execute('SELECT id FROM operations WHERE response IS NULL')}
        self.assertEqual(remaining, set(pending))
        self.assertEqual(self.bridge.operations.begin('tracked', 'begin_rebind', {})['status'], 'unknown')

    def test_failed_recovery_leaves_all_reservations_intact(self):
        self._legacy_reservation('boot-old', 'host_ready', {})
        with patch.object(self.bridge.configuration.transaction, 'recover', side_effect=OSError):
            self.assertEqual(self._recover_host()['status'], 'unknown')
        self.assertTrue(self.bridge.operations.has_unresolved())

    def test_corrupt_preferences_never_enable_install_or_get_overwritten(self):
        self.bridge.preference_path.parent.mkdir(exist_ok=True)
        for i, raw in enumerate((b'{', b'{"version":2,"theme":"dark"}',
                                 b'{"version":1,"automaticUpdates":"false","revision":1}',
                                 b'{"version":1,"theme":"dark","revision":true}')):
            with self.subTest(i=i):
                self.bridge.preference_path.write_bytes(raw)
                self.assertIs(self.bridge.preferences()['automaticUpdates'], False)
                response = self.bridge.handle(dict(version=1, requestId='save-' + str(i),
                    command='patch_preferences', params={'motion': False}))
                self.assertEqual(response['errorCode'], 'preferences_unreadable')
                self.assertEqual(self.bridge.preference_path.read_bytes(), raw)

    def test_operation_lookup_rechecks_durable_state_even_for_the_same_request_id(self):
        query = dict(version=1, requestId='read-state', command='get_operation',
                     params={'operationId': 'update'})
        self.bridge.operations.begin('update', 'begin_update', {})
        self.assertEqual(self.bridge.handle(query)['data']['operation']['status'], 'unknown')
        self.bridge.operations.finish('update', {'status': 'confirmed', 'operationId': 'update'})
        self.assertEqual(self.bridge.handle(query)['data']['operation']['status'], 'confirmed')

    def test_invalid_preference_types_are_rejected_before_writing(self):
        for index, (params, expected) in enumerate((
                ({'theme': [], 'expectedRevision': 0}, 'preferences_value_invalid'),
                ({'motion': 1}, 'preferences_value_invalid'),
                ({'theme': 'dark', 'expectedRevision': False}, 'preferences_revision_conflict'))):
            result = self.bridge.handle(dict(version=1, command='patch_preferences',
                requestId='invalid-' + str(index), params=params))
            self.assertEqual(result.get('errorCode'), expected)
            self.assertFalse(self.bridge.preference_path.exists())

    def test_startup_handshake_is_local_to_each_service_instance(self):
        base = Path(self.temp.name)
        request = dict(version=1, command='host_ready', requestId='host-132-1')
        for _ in range(2):
            instance = DesktopBridge(base / 'codex', base / 'data', base / 'launcher.exe')
            instance.packaged = True
            with (patch.object(instance, '_startup_status', return_value={'verified': False}),
                  patch.object(instance.login_evidence, 'observe_launch'),
                  patch.object(instance.configuration.transaction, 'recover') as recover):
                result = instance.handle(request)
                self.assertEqual(result['status'], 'confirmed')
                self.assertTrue(result['data']['ready'])
                self.assertEqual(instance.handle(request), result)
                recover.assert_called_once()
                self.assertTrue(instance._auto_start)

    def test_setup_returns_fresh_qq_status_after_waiting_for_formal_gateway(self):
        data = self.bridge.data_dir
        data.mkdir(exist_ok=True)
        config = data / 'cc-connect.toml'
        config.write_text('[[projects]]\nname="example"\n[[projects.platforms]]\n'
                          'type="qqbot"\n[projects.platforms.options]\napp_id="12345678"\nallow_from="owner_example"\n')
        (data / 'settings.json').write_text(json.dumps({
            'mode': 'cc-connect', 'project': 'example', 'config_path': str(config),
            'session': 'qqbot:owner_example', 'data_dir': str(data / 'qq'), 'executable': 'gateway.exe',
        }))
        with patch('desktop_bridge.read_monitor_pid', return_value=42), \
                patch('desktop_bridge.qq_connection_status', side_effect=['offline', 'ready', 'ready']), \
                patch('desktop_bridge.cc_connect_api_status', return_value='ready'), \
                patch('desktop_bridge.codex_connection_status', return_value='offline'), \
                patch.object(self.bridge, '_startup_status', return_value={
                    'enabled': False, 'verified': True, 'systemEnabled': False}):
            result = self.bridge.handle({'version': 1, 'requestId': 'runtime-ready',
                                         'command': 'advance_setup', 'params': {'step': 6}})
        self.assertEqual(result['status'], 'confirmed')
        self.assertEqual(result['data']['setup']['step'], 6)
        self.assertEqual(result['data']['snapshot']['qq'], 'ready')
        self.assertEqual(result['data']['snapshot']['qqApi'], 'ready')

    def test_setup_missing_codex_config_is_actionable_and_does_not_create_files(self):
        result = self.bridge.handle({'version': 1, 'requestId': 'hooks', 'command': 'install_hooks'})
        self.assertEqual(result['status'], 'unknown')
        self.assertEqual(result['errorCode'], 'codex_config_missing')
        self.assertFalse((self.bridge.codex_home / 'config.toml').exists())
        self.assertFalse((self.bridge.codex_home / 'hooks.json').exists())

    def test_host_ready_arms_existing_enabled_install_without_erasing_logon_detection(self):
        from desktop_login import LoginEvidence
        exe = self.bridge.startup_executable
        exe.write_bytes(b'installed-program')
        evidence = LoginEvidence(self.bridge.data_dir, exe,
                                 context=lambda:dict(id='old', logonAt=100, kind=2), now=lambda:200)
        self.bridge.login_evidence = evidence
        with patch.object(self.bridge, '_startup_status', return_value={
                'enabled': True, 'verified': True, 'systemEnabled': True}):
            result = self.bridge.handle({'version': 1, 'requestId': 'manual-host', 'command': 'host_ready'})
            self.assertEqual(result['status'], 'confirmed')
            self.assertEqual(evidence.read()['stage'], 'awaiting_login')
            evidence.context = lambda:dict(id='new', logonAt=250, kind=2)
            evidence.now = lambda:260
            self.bridge.login_start = True
            result = self.bridge.handle({'version': 1, 'requestId': 'login-host', 'command': 'host_ready'})
            self.assertEqual(result['status'], 'confirmed')
            self.assertEqual(evidence.read()['stage'], 'login_detected')
            self.assertTrue(evidence.verified(startup=True, runtime_ready=True, qq_ready=True))

    def test_host_ready_does_not_arm_disabled_or_unconfirmed_startup(self):
        from desktop_login import LoginEvidence
        exe = self.bridge.startup_executable
        exe.write_bytes(b'installed-program')
        evidence = LoginEvidence(self.bridge.data_dir, exe,
                                 context=lambda:dict(id='old', logonAt=100, kind=2), now=lambda:200)
        self.bridge.login_evidence = evidence
        for index, status in enumerate((
                {'enabled': True, 'verified': True, 'systemEnabled': False},
                {'enabled': False, 'verified': True, 'systemEnabled': False},
                {'enabled': False, 'verified': False, 'systemEnabled': False})):
            with self.subTest(status=status), patch.object(self.bridge, '_startup_status', return_value=status):
                self.assertEqual(self.bridge.handle({'version': 1, 'requestId': f'disabled-{index}',
                    'command': 'host_ready'})['status'], 'confirmed')
                self.assertFalse(evidence.path.exists())

    def test_request_requires_version_id_command_and_object_params(self) -> None:
        with self.assertRaisesRegex(Exception, "protocol_version_invalid"):
            validate_request({"version": 2})
        with self.assertRaisesRegex(Exception, "command_not_allowed"):
            validate_request({"version": 1, "requestId": "x", "command": "run_shell"})
        with self.assertRaisesRegex(Exception, "params_invalid"):
            validate_request({"version": 1, "requestId": "x", "command": "set_startup", "params": []})

    def test_fresh_packaged_profile_does_not_migrate_shared_hooks(self) -> None:
        self.bridge.packaged = True
        with patch('desktop_bridge.managed_hooks_need_path_update', return_value=True) as hooks:
            self.assertFalse(self.bridge._migration_is_required())
            hooks.assert_not_called()

    def test_snapshot_reports_observable_hook_config_without_claiming_trust(self) -> None:
        with patch('desktop_bridge.hook_install_status', return_value={
                'features_hooks_enabled': True, 'managed_hooks_installed': True}), \
             patch('desktop_bridge.codex_connection_status', return_value='ready'), \
             patch('desktop_bridge.read_monitor_pid', return_value=None):
            snapshot = self.bridge.snapshot()
        self.assertEqual(snapshot['hooks'], 'ready')
        self.assertTrue(snapshot['hooksEnabled'])
        self.assertTrue(snapshot['hooksInstalled'])
        self.assertEqual(snapshot['hooksTrust'], 'unknown')

    def test_check_connections_refreshes_codex_before_snapshot_cache_expires(self) -> None:
        with patch('desktop_bridge.codex_connection_status', side_effect=['limited', 'ready']) as probe:
            self.assertEqual(self.bridge.snapshot()['codex'], 'limited')
            self.assertEqual(self.bridge.snapshot()['codex'], 'limited')
            result = self.bridge.handle({'version': 1, 'requestId': 'refresh', 'command': 'check_connections'})
        self.assertEqual(result['status'], 'confirmed')
        self.assertEqual(result['data']['snapshot']['codex'], 'ready')
        self.assertEqual(probe.call_count, 2)

    def test_takeover_waits_for_resident_lock_after_monitor_pid_disappears(self) -> None:
        from runtime_io import acquire_file_lock
        lock_path = self.bridge.data_dir / 'state/app.lock'
        child = subprocess.Popen([
            sys.executable, '-c',
            'import os,sys,time; from pathlib import Path; '
            'from runtime_io import acquire_file_lock; '
            'lock=acquire_file_lock(Path(sys.argv[1])); '
            'assert lock is not None; print("locked",flush=True); '
            'sys.stdin.readline(); time.sleep(0.3); os.close(lock[0]); '
            'print("released",flush=True)', str(lock_path),
        ], env={**os.environ, 'PYTHONPATH': str(PACKAGE)},
           stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(child.stdout.readline().strip(), 'locked')
            def request(*_args, **_kwargs):
                child.stdin.write('stop\n')
                child.stdin.flush()
            with patch('desktop_bridge.request_stop', side_effect=request), \
                 patch('desktop_bridge.read_monitor_pid', return_value=None), \
                 patch('desktop_bridge.acquire_file_lock', wraps=acquire_file_lock) as acquire:
                self.bridge._stop_runtime()
            self.assertGreaterEqual(acquire.call_count, 2)
            self.assertEqual(child.stdout.readline().strip(), 'released')
            self.assertEqual(child.wait(timeout=5), 0)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)
            child.stdin.close()
            child.stdout.close()

    def test_takeover_refuses_to_continue_while_resident_lock_remains_busy(self) -> None:
        with patch('desktop_bridge.request_stop'), \
             patch('desktop_bridge.read_monitor_pid', return_value=None), \
             patch('desktop_bridge.acquire_file_lock', return_value=None), \
             patch('desktop_bridge.time.monotonic', side_effect=[0, 0, 16]), \
             patch('desktop_bridge.time.sleep'):
            with self.assertRaisesRegex(Exception, 'runtime_stop_not_confirmed'):
                self.bridge._stop_runtime()

    def test_duplicate_request_id_reuses_original_reply(self) -> None:
        request = {"version": 1, "requestId": "same", "command": "patch_preferences",
                   "params": {"theme": "dark"}}
        first = self.bridge.handle(request)
        second = self.bridge.handle(request)
        self.assertEqual(first, second)
        self.assertEqual(first["data"]["preferences"]["theme"], "dark")
        self.assertEqual(first["data"]["preferences"]["revision"], 1)

    def test_preference_patch_rejects_secret_like_unknown_fields(self) -> None:
        response = self.bridge.handle({"version": 1, "requestId": "x", "command": "patch_preferences",
                                       "params": {"appSecret": "must-not-be-stored"}})
        self.assertEqual(response["status"], "unknown")
        self.assertFalse(self.bridge.preference_path.exists())

    def test_frame_limit_closes_bridge_and_owned_runtime(self) -> None:
        self.bridge.app = FakeApp(Path("."), Path("."))
        source = io.BytesIO(b"x" * (MAX_FRAME_BYTES + 1))
        sink = io.BytesIO()
        result = serve(self.bridge, stdin=source, stdout=sink)
        self.assertEqual(result, 2)
        self.assertEqual(FakeApp.stops, 1)
        self.assertEqual(sink.getvalue(), b"")

    def test_protocol_responses_are_one_json_line(self) -> None:
        source = io.BytesIO((json.dumps({"version": 1, "requestId": "x", "command": "patch_preferences",
                                         "params": {"motion": False}}) + "\n").encode())
        sink = io.BytesIO()
        self.assertEqual(serve(self.bridge, stdin=source, stdout=sink), 0)
        result = json.loads(sink.getvalue().decode().splitlines()[0])
        self.assertEqual(result["status"], "confirmed")
        self.assertFalse(result["preview"])
        self.assertFalse(result["data"]["preferences"]["motion"])

    def test_startup_migration_updates_only_known_old_entry_and_enables_windows_state(self) -> None:
        import desktop_bridge

        executable = self.bridge.startup_executable
        executable.touch()
        legacy = executable.parent / "old" / "CodexQQ助手.exe"
        registry = FakeRegistry()
        registry.values[desktop_bridge.RUN_KEY] = {
            desktop_bridge.RUN_VALUE: (os.fspath(legacy), FakeRegistry.REG_SZ),
        }
        registry.values[desktop_bridge.STARTUP_APPROVED_KEY] = {
            desktop_bridge.RUN_VALUE: ((3).to_bytes(4, "little") + b"approved", FakeRegistry.REG_BINARY),
        }

        self.bridge.startup_service.store = RegistryStore(registry)
        with patch("desktop_bridge.os.name", "nt"), patch.dict(sys.modules, {"winreg": registry}):
            result = self.bridge._ensure_startup(legacy)
            state = self.bridge._startup_status()

        self.assertTrue(result["changed"])
        self.assertTrue((Path(result["backupDir"]) / "registry-before.json").is_file())
        self.assertEqual(registry.values[desktop_bridge.RUN_KEY][desktop_bridge.RUN_VALUE],
                         (startup_command(executable, start_hidden=True), FakeRegistry.REG_SZ))
        approval = registry.values[desktop_bridge.STARTUP_APPROVED_KEY][desktop_bridge.RUN_VALUE][0]
        self.assertEqual(int.from_bytes(approval[:4], "little"), 2)
        self.assertTrue(state["enabled"])
        self.assertTrue(state["systemEnabled"])

    def test_startup_migration_preserves_foreign_entry(self) -> None:
        import desktop_bridge

        executable = self.bridge.startup_executable
        executable.touch()
        registry = FakeRegistry()
        registry.values[desktop_bridge.RUN_KEY] = {
            desktop_bridge.RUN_VALUE: ("C:\\Other\\unrelated.exe", FakeRegistry.REG_SZ),
        }
        original = dict(registry.values[desktop_bridge.RUN_KEY])

        self.bridge.startup_service.store = RegistryStore(registry)
        with patch("desktop_bridge.os.name", "nt"), patch.dict(sys.modules, {"winreg": registry}):
            with self.assertRaisesRegex(Exception, "startup_entry_conflict_preserved"):
                self.bridge._ensure_startup(executable.parent / "old" / "CodexQQ助手.exe")

        self.assertEqual(registry.values[desktop_bridge.RUN_KEY], original)


if __name__ == "__main__":
    unittest.main()
