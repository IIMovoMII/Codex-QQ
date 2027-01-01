from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from contextlib import closing

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "codex_desktop_weixin"))
from control_catalog import LocalCatalog


class CatalogTests(unittest.TestCase):
    def test_sqlite_queue_alone_does_not_require_the_old_map(self):
        from test_submission_receipts import QueueFixture, THREAD_A, QUEUE
        with tempfile.TemporaryDirectory() as tmp:
            catalog = LocalCatalog(Path(tmp))
            catalog.global_path.write_text('{}')
            with self.assertRaises(ValueError):
                catalog.saved_queue(THREAD_A)
            QueueFixture(catalog.queue_path)
            self.assertEqual([v["id"] for v in catalog.saved_queue(THREAD_A)], [QUEUE])
            catalog.global_path.unlink()
            self.assertEqual([v["id"] for v in catalog.saved_queue(THREAD_A)], [QUEUE])
            catalog.global_path.write_text('{"queued-follow-ups": null}')
            with self.assertRaises(ValueError):
                catalog.saved_queue(THREAD_A)

    def test_resolve_thread_id_only_maps_proven_split_rollout_suffix(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            sessions = root / 'sessions' / '2026' / '10' / '26'
            sessions.mkdir(parents=True)
            canonical = '11111111-1111-7111-8111-111111111111'
            alias = '22222222-2222-7222-8222-222222222222'
            path = sessions / f'rollout-2026-10-26T03-20-51-{canonical}_{alias}.jsonl'
            path.write_text(json.dumps({'type': 'session_meta', 'payload': {
                'id': canonical, 'source': 'vscode'}}) + '\n', encoding='utf-8')
            catalog = LocalCatalog(root)
            self.assertEqual(catalog.resolve_thread_id(alias), canonical)
            self.assertEqual(catalog.resolve_thread_id('33333333-3333-7333-8333-333333333333'),
                             '33333333-3333-7333-8333-333333333333')

    def test_saved_queue_is_bounded_readonly_and_not_all_history(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            state = {'queued-follow-ups': {'target': [{'id': 'stable-id', 'text': '中文😀', 'submission': {'hostId': 'local', 'status': 'queued'}}], 'other': []}}
            path = root / '.codex-global-state.json'
            path.write_text(json.dumps(state), encoding='utf-8')
            original = path.read_bytes()
            catalog = LocalCatalog(root)
            rows = catalog.saved_queue('target')
            self.assertEqual(rows[0]['id'], 'stable-id')
            self.assertEqual(rows[0]['summary'], '中文😀')
            self.assertEqual(catalog.saved_queue('other'), [])
            self.assertEqual(path.read_bytes(), original)

    def test_saved_queue_rows_preserve_native_fields_and_reject_cross_host_rows(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / '.codex-global-state.json'
            row = {'id': 'stable-id', 'text': '中文😀', 'createdAt': 17,
                   'submission': {'hostId': 'local', 'status': 'queued'},
                   'futureField': {'kept': True}}
            path.write_text(json.dumps({'queued-follow-ups': {'target': [row]}}, ensure_ascii=False), encoding='utf-8')
            catalog = LocalCatalog(root)
            returned = catalog.saved_queue_rows('target')
            self.assertEqual(returned, [row])
            returned[0]['futureField']['kept'] = False
            self.assertEqual(catalog.saved_queue_rows('target')[0]['futureField']['kept'], True)
            path.write_text(json.dumps({'queued-follow-ups': {'target': [
                {**row, 'submission': {'hostId': 'remote', 'status': 'queued'}}]}}, ensure_ascii=False), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'cross-host-queue'):
                catalog.saved_queue_rows('target')

    def test_current_cli_queue_is_listed_with_saved_rows_without_writing_either(self):
        from test_submission_receipts import QueueFixture, THREAD_A, QUEUE, CLIENT, TEXT
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            queue = QueueFixture(root / 'queue_1.sqlite')
            queue.add(payload={'UserInput': {'content': [{'type': 'text', 'text': TEXT, 'text_elements': []}],
                                             'client_id': CLIENT}})
            path = root / '.codex-global-state.json'
            saved = {'id': 'saved-row', 'text': 'existing', 'submission': {'hostId': 'local', 'status': 'queued'}}
            path.write_text(json.dumps({'queued-follow-ups': {THREAD_A: [saved]}}), encoding='utf-8')
            before = path.read_bytes(), queue.path.read_bytes()
            rows = LocalCatalog(root).saved_queue(THREAD_A)
            self.assertEqual([row['id'] for row in rows], ['saved-row', QUEUE])
            self.assertEqual(rows[1]['summary'], TEXT)
            self.assertEqual(rows[1]['server_client_id'], CLIENT)
            self.assertEqual((path.read_bytes(), queue.path.read_bytes()), before)
            self.assertEqual(LocalCatalog(root).saved_queue(QUEUE), [])
            queue.add(payload={'UserInput': {'content': [], 'client_id': CLIENT}})
            with self.assertRaisesRegex(ValueError, 'unsupported-native-queue-payload'):
                LocalCatalog(root).saved_queue(THREAD_A)

    def test_queue_duplicate_identity_and_future_schema_never_hide_server_items(self):
        from test_submission_receipts import QueueFixture, THREAD_A, QUEUE
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            queue = QueueFixture(root / 'queue_1.sqlite')
            path = root / '.codex-global-state.json'
            path.write_text(json.dumps({'queued-follow-ups': {THREAD_A: [{'id': QUEUE, 'text': 'other'}]}}), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'ambiguous-queued-message'):
                LocalCatalog(root).saved_queue(THREAD_A)
            path.write_text(json.dumps({'queued-follow-ups': {}}), encoding='utf-8')
            with closing(sqlite3.connect(queue.path)) as db, db:
                db.execute('ALTER TABLE queued_items ADD COLUMN future TEXT')
            with self.assertRaisesRegex(ValueError, 'unsupported-native-queue-schema'):
                LocalCatalog(root).saved_queue(THREAD_A)

    def test_models_use_explicit_catalog_and_reject_duplicate_identifiers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            model_file = root / 'models.json'
            (root / 'config.toml').write_text('model_catalog_json = ' + json.dumps(str(model_file)) + '\n', encoding='utf-8')
            model = {'slug': 'not-hardcoded', 'display_name': '本机模型', 'supported_reasoning_levels': [{'effort': 'high'}, {'effort': 'max'}]}
            hidden = {**model, 'slug': 'hidden', 'visibility': 'hide'}
            model_file.write_text(json.dumps({'models': [model, hidden]}), encoding='utf-8')
            catalog = LocalCatalog(root)
            self.assertEqual(catalog.models()['options'], [{'model': 'not-hardcoded', 'name': '本机模型', 'efforts': ['high', 'max']}])
            model_file.write_text(json.dumps({'models': [model, model]}), encoding='utf-8')
            with self.assertRaises(ValueError):
                catalog.models()

    def test_explicit_projects_with_shared_directory_are_not_guessed_from_cwd(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = sqlite3.connect(root / "state_5.sqlite")
            db.executescript("""CREATE TABLE projects(id TEXT,name TEXT,position INT,updated_at_ms INT);
                CREATE TABLE project_roots(project_id TEXT,position INT,path TEXT);
                CREATE TABLE threads(id TEXT,name TEXT,title TEXT,project_id TEXT,cwd TEXT,model TEXT,
                reasoning_effort TEXT,approval_mode TEXT,sandbox_policy TEXT,source TEXT,agent_role TEXT,
                archived INT,updated_at_ms INT,recency_at_ms INT);""")
            for i, t in enumerate(("thread-a", "thread-b", "unassigned")):
                db.execute("INSERT INTO threads VALUES(?,?,?,NULL,'D:/shared','model','max','never','{}','vscode',NULL,0,?,?)", (t, "同名对话", "旧标题", 10+i, 10+i))
            db.commit()
            db.close()
            (root / ".codex-global-state.json").write_text(json.dumps({
                "local-projects": {"a": {"id": "a", "name": "项目甲", "rootPaths": ["D:/shared"]}, "b": {"id": "b", "name": "项目乙", "rootPaths": ["D:/shared"]}},
                "thread-project-assignments": {"thread-a": {"projectKind": "local", "projectId": "a"}, "thread-b": {"projectKind": "local", "projectId": "b"}},
                "thread-project-membership-host-ids": {"thread-a": "local", "thread-b": "local"},
            }), encoding="utf-8")
            catalog = LocalCatalog(root)
            self.assertEqual(catalog.thread("thread-a")["project_name"], "项目甲")
            self.assertEqual(catalog.thread("thread-b")["project_name"], "项目乙")
            self.assertIsNone(catalog.thread("unassigned")["project_name"])
            self.assertEqual([r["id"] for r in catalog.threads(project_id="a")], ["thread-a"])
            self.assertEqual({r["id"] for r in catalog.projects()}, {"a", "b"})

    def test_effective_project_filter_is_applied_before_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with sqlite3.connect(root / "state_5.sqlite") as db:
                db.executescript("""CREATE TABLE projects(id TEXT,name TEXT,position INT,updated_at_ms INT);
                    CREATE TABLE project_roots(project_id TEXT,position INT,path TEXT);
                    CREATE TABLE threads(id TEXT,name TEXT,title TEXT,project_id TEXT,cwd TEXT,model TEXT,
                    reasoning_effort TEXT,approval_mode TEXT,sandbox_policy TEXT,source TEXT,agent_role TEXT,
                    archived INT,updated_at_ms INT,recency_at_ms INT);""")
                for i, t in enumerate(("valid", "moved", "projectless")):
                    db.execute("INSERT INTO threads VALUES(?,?,?,'backend-a','D:/shared','model','max','never','{}','vscode',NULL,0,?,?)", (t, t, t, i, i))
            db.close()
            (root / ".codex-global-state.json").write_text(json.dumps({
                "local-projects": {"a": {"id": "a", "name": "甲"}, "b": {"id": "b", "name": "乙"}},
                "thread-project-assignments": {"moved": {"projectKind": "local", "projectId": "b"}},
                "projectless-thread-ids": ["projectless"],
                "app-server-project-id-by-legacy-project-id-by-host": {"local:" + str(root): {"a": "backend-a"}},
            }), encoding="utf-8")
            catalog = LocalCatalog(root)
            self.assertEqual([r["id"] for r in catalog.threads(count=1, project_id="a")], ["valid"])
            self.assertEqual([r["id"] for r in catalog.threads(count=1, project_id="b")], ["moved"])
            self.assertIsNone(catalog.thread("projectless")["project_id"])


if __name__ == "__main__":
    unittest.main()
