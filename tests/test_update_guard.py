"""Update checks must work with both current App Tools and older follower pipes."""
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src/codex_desktop_weixin'))
from control_catalog import LocalCatalog
from submission_receipts import QUEUE_COLUMNS
from update_guard import can_update


class UpdateGuardTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.catalog = LocalCatalog(self.root)
        self.catalog.global_path.write_text('{}')
        with sqlite3.connect(self.catalog.queue_path) as db:
            fields = ['id TEXT PRIMARY KEY', *QUEUE_COLUMNS[1:]]
            db.execute('CREATE TABLE queued_items (' + ','.join(fields) + ')')
        db.close()
        self.journal = Mock()
        self.journal.has_unresolved.return_value = False
        self.backend = Mock(app_tools_connection='desktop')
        self.backend.probe.return_value = ('desktop', 0)
        self.read = self.backend.native_tools.return_value.read_thread
        self.read.return_value = self.task()
        self.enter_patch('control_backend.NativeBackend', return_value=self.backend)
        self.process = self.enter_patch('process_watch.get_codex_desktop_process_status')
        self.process.return_value.desktop_alive = True
        self.rows = self.enter_patch('control_catalog.LocalCatalog._query',
                                     return_value=[{'id': 'sample', 'updated_at_ms': 42}])

    def enter_patch(self, name, **kwargs):
        obj = patch(name, **kwargs)
        self.addCleanup(obj.stop)
        return obj.start()

    def task(self, status='idle', turn='completed'):
        return {'thread': {'status': {'type': status}},
                'turns': [{'status': turn}] if turn else []}

    def check(self):
        return can_update(self.root, self.root, self.journal)

    def test_current_desktop_without_legacy_queue_key(self):
        for kind, turn in [('notLoaded', None), ('notLoaded', 'failed'), ('idle', 'interrupted'),
                           ('idle', 'completed')]:
            self.read.return_value = self.task(kind, turn)
            self.assertEqual(self.check(), {'allowed': True, 'reason': 'idle'})
        self.read.assert_called_with('sample', 'desktop')
        self.backend.snapshot.assert_not_called()

    def test_active_inconsistent_and_unreadable(self):
        for task in [self.task('active'), self.task('idle', 'inProgress'), self.task('unknown'),
                     self.task('notLoaded', 'inProgress'), {}, {'thread': {'status': {'type': 'idle'}}}]:
            self.read.return_value = task
            self.assertFalse(self.check()['allowed'])
        self.read.side_effect = OSError()
        self.assertEqual(self.check()['reason'], 'task_state_unknown')

    def test_both_queue_formats(self):
        self.catalog.global_path.write_text(json.dumps({'queued-follow-ups': {'other': [{}]}}))
        self.assertEqual(self.check()['reason'], 'task_queued')
        self.catalog.global_path.write_text('{}')
        with sqlite3.connect(self.catalog.queue_path) as db:
            db.execute("INSERT INTO queued_items(id) VALUES ('queued')")
        db.close()
        self.assertEqual(self.check()['reason'], 'task_queued')
        self.read.assert_not_called()

    def test_missing_queue_must_not_be_created(self):
        self.catalog.queue_path.unlink()
        self.assertFalse(self.check()['allowed'])
        self.assertFalse(self.catalog.queue_path.exists())

    def test_recheck_after_slow_scan(self):
        self.backend.probe.side_effect = [('desktop', 0), ('replacement', 1)]
        self.assertFalse(self.check()['allowed'])
        self.backend.probe.side_effect = None
        self.rows.side_effect = [[{'id': 'sample'}], [{'id': 'other'}]]
        self.assertFalse(self.check()['allowed'])
        self.rows.side_effect = None
        self.journal.has_unresolved.side_effect = [False, True]
        self.assertEqual(self.check()['reason'], 'operation_pending')

    def test_unreadable_outbox_is_not_an_empty_queue(self):
        self.process.return_value.desktop_alive = False
        with patch('update_guard.os.scandir', side_effect=PermissionError):
            self.assertEqual(self.check(), {'allowed': False, 'reason': 'delivery_unknown'})

    def test_legacy_pipe_and_pending_delivery(self):
        self.backend.app_tools_connection = None
        self.backend._message_route.return_value = 'started'
        self.backend.snapshot.return_value = {'requests_known': True}
        with patch.object(LocalCatalog, 'saved_queue', return_value=[]):
            self.assertTrue(self.check()['allowed'])
        self.process.return_value.desktop_alive = False
        self.assertTrue(self.check()['allowed'])
        pending = self.root / 'outbox/pending/test.json'
        pending.parent.mkdir(parents=True)
        pending.write_text('{}')
        self.assertEqual(self.check()['reason'], 'delivery_pending')

    def test_activity_reports_only_counts_and_local_project_labels(self):
        self.rows.return_value = [{'id': k} for k in ('one', 'two', 'three', 'four')]
        with sqlite3.connect(self.catalog.path) as db:
            db.execute('CREATE TABLE threads(id TEXT, cwd TEXT, title TEXT)')
            db.executemany("INSERT INTO threads VALUES (?, ?, 'private task')",
                           [(k, r'C:\local\private') for k in ('one', 'two', 'three')])
        db.close()
        self.catalog.global_path.write_text(json.dumps({'local-projects': {
            'project': {'name': 'Example', 'rootPaths': [r'C:\local\private'], 'id': 'project'}}}))
        self.read.side_effect = [self.task('active'), self.task('active'), self.task(), self.task('unknown')]
        self.assertEqual(self.check(), dict(allowed=False, reason='task_active', count=2,
                                            projects=['Example'], uncertain=1))

    def test_unknown_limit_timeout_and_queue_never_install(self):
        self.rows.return_value = [{'id': 'sample'}] * 201
        self.assertEqual(self.check()['reason'], 'task_limit')
        self.rows.return_value = [{'id': 'sample'}]
        with patch('update_guard.time.monotonic', side_effect=[0, 13]):
            self.assertEqual(self.check()['reason'], 'task_timeout')
        with patch('update_guard._native_queue_count', side_effect=[0, 2]):
            self.assertEqual(self.check(), dict(allowed=False, reason='task_queued', count=2))
        (self.root / 'setup-pending.json').touch()
        self.assertEqual(self.check()['reason'], 'configuration_pending')
