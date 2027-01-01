"""Regression tests for project labels across the Desktop catalog and QQ."""
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src/codex_desktop_weixin"))
import test_control_router as fixture
from control_catalog import LocalCatalog
from metadata import ThreadMetadataResolver
from models import Confidence, Notification, TurnState
from monitor import DesktopMonitor, MonitorConfig
from notifier import format_notification


class ProjectCatalogTests(unittest.TestCase):
    request = fixture.ControlRouterTests.request
    send = fixture.ControlRouterTests.send

    def setUp(self):
        fixture.ControlRouterTests.setUp(self)
        self.root = Path(self.tmp.name)
        self.controller.catalog = self.catalog = LocalCatalog(self.root)
        self.state = {
            "local-projects": {"a": {"id": "a", "name": "工程甲", "rootPaths": ["D:/work", "E:/extra"]}},
            "app-server-project-id-by-legacy-project-id-by-host": {"local:" + str(self.root): {"a": "backend-a"}},
            "thread-project-assignments": {"moved": {"projectKind": "local", "projectId": "a"},
                                           "remote": {"projectKind": "remote", "projectId": "a"}},
            "thread-project-membership-host-ids": {"other": "ssh:remote"},
            "projectless-thread-ids": ["out", "cleared"],
        }
        self.save()
        with closing(sqlite3.connect(self.catalog.path)) as db, db:
            db.executescript(r"""
                CREATE TABLE projects(id TEXT PRIMARY KEY,name TEXT,position INT,updated_at_ms INT);
                CREATE TABLE project_roots(project_id TEXT,position INT,path TEXT);
                CREATE TABLE threads(id TEXT PRIMARY KEY,name TEXT,title TEXT,project_id TEXT,cwd TEXT,model TEXT,
                    reasoning_effort TEXT,approval_mode TEXT,sandbox_policy TEXT,source TEXT DEFAULT 'app',
                    agent_role TEXT,archived INT DEFAULT 0,updated_at_ms INT,recency_at_ms INT,first_user_message TEXT);
                INSERT INTO projects VALUES ('backend-a','旧名称',0,0),('b','工程乙',1,0);
                INSERT INTO project_roots VALUES ('backend-a',0,'D:/work'),('b',0,'D:/more'),
                    ('b',1,'\\server\share\other'),('b',2,'D:/shared'),('backend-a',1,'D:/shared');
            """)
            for i, (ident, project, cwd) in enumerate([
                ('moved', 'b', 'D:/more'), ('other', None, 'D:/work'), ('unc', None, r'\\?\UNC\Server\SHARE\Other'),
                ('extra', None, 'E:/extra'), ('explicit', 'backend-a', 'D:/more'), ('server', 'b', 'D:/work'),
                ('remote', None, 'D:/more'), ('stale', 'deleted', 'D:/work'), ('ambiguous', None, 'D:/shared'),
                ('unregistered', None, 'F:/work'), ('child', None, 'D:/work/subdir'),
                (fixture.THREAD_A, None, '\\\\?\\d:\\WORK\\'), (fixture.THREAD_B, None, 'd:/more'),
                ('out', None, 'D:/work'), ('cleared', 'backend-a', 'D:/work'),
            ]):
                db.execute("INSERT INTO threads(id,title,project_id,cwd,updated_at_ms) VALUES(?,?,?,?,?)",
                           (ident, "任务" if ident.startswith("0000") else ident, project, cwd, i))

    def save(self):
        self.catalog.global_path.write_text(json.dumps(self.state), encoding="utf-8")

    def test_quoted_reply_and_project_search_keep_exact_thread(self):
        before = self.catalog.path.read_bytes(), self.catalog.global_path.read_bytes()
        listing = self.send("项目")
        self.assertEqual(listing.count("工程甲"), 1)
        self.assertIn("工程乙", listing)
        project = self.send("1", quote=listing)
        results = self.send("搜索 任务", quote=project)
        self.assertIn("［工程甲］任务", results)
        self.assertNotIn("工程乙", results)
        card = self.send("1", quote=results)
        self.assertIn("［工程甲］任务", card)
        reply = self.send("继续", quote=card)
        self.assertIn("［工程甲］任务", reply)
        self.assertEqual(self.calls, [(fixture.THREAD_A, "继续")])
        self.assertEqual((self.catalog.path.read_bytes(), self.catalog.global_path.read_bytes()), before)

    def test_id_aliases_first_then_exact_unique_directory_before_limit(self):
        self.assertEqual([p['id'] for p in self.catalog.projects()], ['a', 'b'])
        for alias in ('a', 'backend-a'):
            self.assertEqual(self.catalog.threads(count=1, project_id=alias)[0]['id'], fixture.THREAD_A)
            self.assertEqual({r['id'] for r in self.catalog.threads(project_id=alias)},
                             {'extra', 'moved', 'explicit', fixture.THREAD_A})
        self.assertEqual({r['id'] for r in self.catalog.threads(project_id='b')},
                         {fixture.THREAD_B, 'unc', 'server'})
        for row in self.catalog.threads(count=50):
            self.assertEqual(self.catalog.label(row), self.catalog.label(self.catalog.thread(row['id'])))
        self.assertTrue(self.catalog.thread(fixture.THREAD_A)['project_inferred'])
        self.assertEqual(self.catalog.thread('explicit')['project_name'], '工程甲')
        self.assertEqual(self.catalog.thread('server')['project_name'], '工程乙')
        for ident in ('ambiguous', 'remote', 'other', 'child', 'out', 'cleared', 'unregistered', 'stale'):
            self.assertIsNone(self.catalog.thread(ident)['project_name'], ident)

    def test_only_one_catalog_and_directory_changes_are_not_cached(self):
        self.catalog.global_path.unlink()
        self.assertEqual(self.catalog.thread(fixture.THREAD_A)['project_name'], '旧名称')
        self.state['local-projects']['c'] = {'name': '新增', 'id': 'c', 'rootPaths': ['d:/work']}
        self.save()
        self.assertIsNone(self.catalog.thread(fixture.THREAD_A)['project_name'])
        self.assertEqual(self.catalog.thread('explicit')['project_name'], '工程甲')

    def test_independent_profiles_with_legacy_or_no_project_records(self):
        with tempfile.TemporaryDirectory() as tmp:
            other = LocalCatalog(Path(tmp))
            self.assertEqual(other.projects(), [])
            other.global_path.write_text(json.dumps({"local-projects": {
                "z": {"id": "z", "name": "独立项目", "rootPaths": ["D:/work"]}}}), encoding="utf-8")
            self.assertEqual([r["name"] for r in other.projects()], ["独立项目"])
            with closing(sqlite3.connect(other.path)) as db, db:
                db.executescript("""
                    CREATE TABLE threads(id TEXT,name TEXT,title TEXT,cwd TEXT,model TEXT,reasoning_effort TEXT,
                        approval_mode TEXT,sandbox_policy TEXT,source TEXT,agent_role TEXT,archived INT,updated_at_ms INT);
                    INSERT INTO threads VALUES('sample','','跨用户','d:/Work',NULL,NULL,NULL,NULL,'desktop',NULL,0,0);
                """)
            self.assertEqual(other.thread("sample")["project_name"], "独立项目")
            self.assertEqual(other.threads(project_id="z")[0]["id"], "sample")
            self.assertEqual(self.catalog.thread(fixture.THREAD_A)["project_name"], "工程甲")
            other.global_path.unlink()
            self.assertEqual(other.projects(), [])
            self.assertEqual(other.label(other.thread("sample")), "［无项目］跨用户")

    def test_alternate_sqlite_location_and_home_spelling_share_identity(self):
        sub = self.root / "sqlite"
        sub.mkdir()
        self.catalog.path.rename(sub / self.catalog.path.name)
        self.state["app-server-project-id-by-legacy-project-id-by-host"] = {
            "local:" + str(self.root).upper().replace("\\", "/"): {"a": "backend-a"}}
        self.save()
        catalog = LocalCatalog(self.root)
        self.assertEqual(len(catalog.projects()), 2)
        self.assertEqual(catalog.thread(fixture.THREAD_A)["project_name"], "工程甲")
        self.assertEqual(ThreadMetadataResolver(self.root).resolve(fixture.THREAD_A).project_name, "工程甲")

    def test_shared_root_beyond_display_limit_is_still_ambiguous(self):
        with closing(sqlite3.connect(self.catalog.path)) as db, db:
            db.executemany("INSERT INTO projects VALUES (?, '其他', ?, 0)",
                           [(str(i), i) for i in range(2, 65)])
            db.execute("INSERT INTO project_roots VALUES('64', 0, 'D:/Work')")
        self.assertEqual(len(self.catalog.projects()), 50)
        self.assertIn("项目待确认", self.catalog.label(self.catalog.thread(fixture.THREAD_A)))
        self.assertEqual(self.catalog.threads(project_id='a', search='任务'), [])

    def test_notification_uses_the_same_label_without_changing_message_or_footer(self):
        monitor = DesktopMonitor(MonitorConfig(codex_home=self.root, data_dir=self.root/'app'))
        for ident, expected in [(fixture.THREAD_A, '工程甲'), ('moved', '工程甲'), ('out', '无项目')]:
            note = Notification(ident, 'turn', TurnState.COMPLETED, Confidence.CERTAIN,
                                '任务完成', '正文', project_name='work')
            with patch.object(monitor.notifier, 'emit') as emit, patch('monitor.sys.stdout', None):
                monitor._emit([note])
            sent = emit.call_args.args[0]
            self.assertEqual(sent.project_name, expected)
            self.assertEqual(sent.message, '正文')
            self.assertIn(expected, sent.title)
            self.assertTrue(format_notification(sent).endswith('对话编号：' + ident))

    def test_unreadable_display_metadata_does_not_break_the_monitor(self):
        self.catalog.global_path.write_text('{', encoding='utf-8')
        self.assertEqual(ThreadMetadataResolver(self.root).resolve(fixture.THREAD_A).title, '任务')

    def test_durable_card_without_catalog_record_does_not_claim_projectless(self):
        card = self.send('/use ' + fixture.THREAD_A)
        with closing(sqlite3.connect(self.catalog.path)) as db, db:
            db.execute("UPDATE threads SET archived=1 WHERE id=?", (fixture.THREAD_A,))
        reply = self.send('继续', quote=card)
        self.assertNotIn('无项目', reply)
        self.assertEqual(self.calls, [(fixture.THREAD_A, '继续')])
