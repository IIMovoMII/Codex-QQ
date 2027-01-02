"""Message activity governs updates, regardless of Desktop task state."""
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src/codex_desktop_weixin'))
from update_guard import can_update


class UpdateGuardTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.journal = Mock()
        self.journal.has_unresolved.return_value = False

    def check(self):
        return can_update(self.root, self.root, self.journal)

    def test_only_queued_messages_count_across_both_formats(self):
        legacy = self.root / '.codex-global-state.json'
        queue = self.root / 'queue_1.sqlite'
        self.assertTrue(self.check()['allowed'])
        self.assertFalse(queue.exists())
        legacy.write_text(json.dumps({'queued-follow-ups': {'other': [{}]}}))
        self.assertEqual(self.check()['count'], 1)
        with closing(sqlite3.connect(queue)) as db:
            db.execute('CREATE TABLE queued_items (id TEXT)')
            db.execute("INSERT INTO queued_items VALUES ('queued')")
            db.commit()
            self.assertEqual(self.check(), dict(allowed=False, reason='task_queued', count=2))
            legacy.unlink()
            self.assertEqual(self.check()['count'], 1)
            db.execute('DELETE FROM queued_items')
            db.commit()
        self.assertTrue(self.check()['allowed'])

    def test_only_a_live_qq_prompt_blocks_the_update(self):
        from qq_desktop_bridge import BridgeServer
        controller = Mock()

        def receive(params):
            self.assertEqual(self.check()['reason'], 'reply_pending')
            return 'ok'

        controller.handle.side_effect = receive
        with (patch('runtime_io.default_data_dir', return_value=self.root),
              patch('sys.stdin', io.StringIO('{"method":"session/prompt","id":1}\n')),
              patch('sys.stdout', io.StringIO())):
            BridgeServer(controller=controller).run()
        controller.handle.assert_called_once()
        self.assertTrue(self.check()['allowed'])

    def test_unreadable_queue_or_outbox_does_not_look_empty(self):
        with patch('update_guard.os.scandir', side_effect=PermissionError):
            self.assertEqual(self.check()['reason'], 'delivery_unknown')
        (self.root / 'queue_1.sqlite').write_bytes(b'corrupt')
        self.assertEqual(self.check()['reason'], 'queue_unknown')
