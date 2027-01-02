from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import time
import threading
from concurrent.futures import ThreadPoolExecutor
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "codex_desktop_weixin"))
from control_router import ControlRouter
from control_context import CommandContext, build_card
from control_store import ControlStore
from control_catalog import LocalCatalog
from desktop_control import DesktopControlError

THREAD_A = "00000000-0000-7000-8000-000000000001"
THREAD_B = "00000000-0000-7000-8000-000000000002"


class FakeCatalog:
    def __init__(self):
        self.rows = {t: {"id": t, "name": "同名对话", "project_name": p} for t, p in ((THREAD_A, "甲"), (THREAD_B, "乙"))}
        self.aliases = {}

    def thread(self, t):
        return self.rows.get(t)

    def resolve_thread_id(self, t):
        return self.aliases.get(t, t)

    def threads(self, **kwargs):
        return list(self.rows.values())

    def projects(self):
        return [{"id": "project-a", "name": "甲", "cwd": "D:/test"}]

    label = staticmethod(LocalCatalog.label)

    def models(self):
        return {"source": "测试目录", "options": [
            {"model": "gpt-test", "name": "测试模型", "efforts": ["high", "max"]},
            {"model": "gpt-second", "name": "另一个模型", "efforts": ["low", "high"]},
        ]}


class FakeBackend:
    online = True

    def __init__(self):
        self.settings = {"model": "gpt-test", "effort": "max"}
        self.updates = []

    def probe(self):
        if not self.online:
            raise OSError("offline")
        return "same-process", 1.0

    def ensure_owner(self, t):
        self.probe()

    def open_thread(self, thread_id, connection, operation_id):
        return {'state': 'confirmed'}

    def submit_message(self, thread, text, connection, operation, queue_func):
        # Existing router tests isolate queue transport; native path cases live
        # in test_message_submission with framed owner responses.
        self.ensure_owner(thread)
        ok, detail = queue_func(thread, text)
        return {'state': 'confirmed', 'mode': 'queued', 'detail': detail} if ok else {
            'state': 'unknown' if '超时' in detail else 'rejected',
            'reply': '指令已发出，但没有收到确认，可能已经执行。不会自动重发，请先查看目标对话。'
                     if '超时' in detail else '未能提交：' + detail}

    def status(self, t):
        return "运行中" if t == THREAD_A else "空闲"

    def submission_status(self, receipt, catalog, connection):
        return {'status': 'queued', 'payload_verified': True}

    def snapshot(self, t):
        return {**self.settings, "permissions": {"sandboxPolicy": {"type": "dangerFullAccess"}, "approvalPolicy": "never"}, "runtime": {"type": "active"}}

    read_settings = snapshot

    def update_model_settings(self, thread_id, changes, expected):
        if any(self.settings[k] != expected[k] for k in ("model", "effort")):
            return {"state": "rejected", "reply": "对话设置已发生变化，未修改。"}
        self.updates.append((thread_id, changes))
        self.settings.update(changes)
        return {"state": "confirmed", "reply": "设置已保存并回读确认。", "settings": dict(self.settings)}

    def pause(self, t):
        return {"state": "confirmed", "reply": "已暂停"}


class ControlRouterTests(unittest.TestCase):
    def fake_queue(self, thread_id, text):
        self.calls.append((thread_id, text))
        return True, f"Queued message 00000000-0000-4000-8000-000000000009 for thread {thread_id}."

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = patch.dict(os.environ, {"CC_SESSION_KEY": "qqbot:user", "CC_PROJECT": "test"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.store = ControlStore(Path(self.tmp.name) / "control.sqlite")
        self.backend = FakeBackend()
        self.calls = []
        self.controller = ControlRouter(
            self.store, FakeCatalog(), self.backend,
            lambda t, text: ControlRouterTests.fake_queue(self, t, text))
        self.index = 0

    def test_orphan_gateway_remembers_rejection_without_probing_closed_app(self):
        card = self.send('/use ' + THREAD_A)
        for ident, check in [('stopped', False), ('unreadable', OSError('state unreadable'))]:
            request = self.request('继续', quote=card, message_id=ident)
            with self.subTest(ident=ident):
                with (patch.object(self.controller, 'availability_check', side_effect=[check]),
                      patch.object(self.backend, 'probe') as probe):
                    first = self.controller.handle(request)
                    self.assertIn('作废', first)
                    probe.assert_not_called()
                reopened = ControlRouter(self.store, self.controller.catalog, self.backend,
                                         self.fake_queue, availability_check=lambda: True)
                self.assertEqual(reopened.handle(request), first)
                self.assertEqual(self.receipt(ident), ('rejected', first))
        self.assertEqual(self.calls, [])
        self.assertIn('已提交', self.send('继续', quote=card, message_id='ready-again'))
        self.assertEqual(self.calls, [(THREAD_A, '继续')])

    def test_previous_receipt_survives_shutdown_and_untrusted_input_cannot_claim_it(self):
        card = self.send('/use ' + THREAD_A)
        task = self.request('继续', quote=card, message_id='delivered')
        invalid = self.request('继续', quote=card, message_id='delivered')
        invalid['_meta']['cc_connect']['session_key'] = 'other'
        with patch.object(self.controller, 'availability_check', return_value=False):
            self.assertIn('可信', self.controller.handle(invalid))
        receipt = self.controller.handle(task)
        self.assertIn('已提交', receipt)
        with patch.object(self.controller, 'availability_check', return_value=False):
            self.assertEqual(self.controller.handle(task), receipt)
        self.assertEqual(self.calls, [(THREAD_A, '继续')])

    def request(self, text, quote="", message_id=None, timestamp=None):
        self.index += 1
        return {"_meta": {"cc_connect": {"version": 1, "platform": "qqbot", "session_key": "qqbot:user", "user_id": "user", "message_id": message_id or str(self.index), "sent_at_ms": (timestamp or time.time()) * 1000, "connection_ready_at_ms": 1000, "text": text, "quoted_text": quote}}}

    def send(self, text, **kwargs):
        return self.controller.handle(self.request(text, **kwargs))

    def receipt(self, ident):
        with self.store.connect() as db:
            row = db.execute('SELECT state, reply FROM receipts WHERE scope=? AND message_id=?',
                             ('test|qqbot:user|user', ident)).fetchone()
        self.assertIsNotNone(row)
        return tuple(row)

    def test_disconnect_bookkeeping_failure_never_abandons_the_receipt(self):
        card = self.send('/use ' + THREAD_A)
        for before in (True, False):
            ident = 'probe-failed' if before else 'call-failed'
            with (self.subTest(before=before),
                  patch.object(self.store, 'offline', side_effect=sqlite3.OperationalError('locked')),
                  patch.object(self.backend, 'probe' if before else 'submit_message',
                               side_effect=OSError('offline')) as attempt):
                request = self.request('继续', quote=card, message_id=ident)
                first = self.controller.handle(request)
                self.assertIn('连接状态', first)
                self.assertEqual(self.receipt(ident), ('rejected' if before else 'unknown', first))
                self.assertEqual(self.controller.handle(request), first)
                attempt.assert_called_once()
        self.assertEqual(self.calls, [])

    def test_post_submit_read_failure_keeps_matching_ack_and_never_resubmits(self):
        card = self.send('/use ' + THREAD_B)
        request = self.request('任务乙', quote=card, message_id='submitted')
        with patch.object(self.backend, 'submission_status',
                          side_effect=DesktopControlError('native-thread-target-unverified')):
            first = self.controller.handle(request)
        self.assertIn('00000000-0000-4000-8000-000000000009', first)
        self.assertIn('未确认', first)
        self.assertIn('不会重发', first)
        self.assertNotIn('未执行', first)
        self.assertEqual(self.receipt('submitted'), ('unknown', first))
        self.assertEqual(self.controller.handle(request), first)
        self.assertEqual(self.calls, [(THREAD_B, '任务乙')])
        self.assertIn('队列', self.send('状态', quote=first))
        self.assertEqual(len(self.calls), 1)

    def test_malformed_result_cannot_be_persisted_as_success_or_trigger_retry(self):
        card = self.send('/use ' + THREAD_A)
        for i, result in enumerate((
            {'state': 'unexpected', 'reply': '已暂停'},
            {'state': 'confirmed', 'reply': '   '},
            {'state': 'confirmed', 'reply': 'broken\ud800'},
            {'state': 'confirmed', 'reply': None},
        )):
            ident = f'bad-{i}'
            with self.subTest(i=i), patch.object(self.backend, 'pause', return_value=result) as attempt:
                req = self.request('暂停', quote=card, message_id=ident)
                reply = self.controller.handle(req)
                self.assertNotIn('已暂停', reply)
                self.assertTrue(reply.strip())
                reply.encode('utf8')
                self.assertEqual(self.receipt(ident), ('unknown', reply))
                self.assertEqual(self.controller.handle(req), reply)
                attempt.assert_called_once()
        self.assertEqual(self.calls, [])

    def test_invalid_numeric_selection_is_rejected_without_calling_desktop(self):
        listing = self.send('对话')
        for i, (text, quote) in enumerate((('²', listing), ('对话 ²', ''))):
            ident = 'invalid-number-' + str(i)
            reply = self.send(text, quote=quote, message_id=ident)
            self.assertEqual(self.receipt(ident), ('rejected', reply))
            self.assertNotIn('可能已到达', reply)
        self.assertEqual(self.calls, [])

    def test_keyword_only_connection_is_forwarded_once(self):
        card = self.send('/use ' + THREAD_A)
        seen = []
        def pause(thread_id, *, connection):
            seen.append((thread_id, connection))
            return {'state': 'confirmed', 'reply': '已暂停'}
        with patch.object(self.backend, 'pause', pause):
            req = self.request('暂停', quote=card)
            for _ in range(2):
                self.assertEqual(self.controller.handle(req), '已暂停')
        self.assertEqual(seen, [(THREAD_A, 'same-process')])

    def test_event_identity_and_time_must_be_encodable_and_finite(self):
        for name, value in [('sent_at_ms', 10 ** 400), ('message_id', '\ud800'),
                            ('user_id', '\udfff'), ('connection_ready_at_ms', True)]:
            req = self.request('对话')
            req['_meta']['cc_connect'][name] = value
            with self.subTest(name=name), patch.object(self.backend, 'probe') as probe:
                self.assertIn('未执行', self.controller.handle(req))
                probe.assert_not_called()
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM receipts').fetchone()[0], 0)

    def test_native_target_mismatch_finishes_receipt_and_never_dispatches(self):
        from control_backend import NativeBackend
        from native_app_tools import NativeAppTools
        connection = ('verified-current', 1.0, 'desktop-image')
        tools = NativeAppTools(hint_path=Path(self.tmp.name) / 'hint.json')
        tools.discover = Mock(return_value=(connection, {'read_thread', 'navigate_to_codex_page'}))
        self.controller.backend = NativeBackend(pipe_factory=Mock(side_effect=FileNotFoundError), app_tools=tools)
        card = build_card(self.store, 'test|qqbot:user|user', 'thread', {'thread_id': THREAD_B}, '乙')

        def answer(ident):
            return {'state': 'confirmed', 'data': {'thread': {
                'id': ident, 'kind': 'codex', 'hostId': 'local', 'status': {'type': 'idle'}}, 'turns': []}}

        with (patch('native_app_tools.desktop_identities', return_value=[connection]),
              patch('control_contract.supports_queue_command', return_value=True)):
            for text, replies in [('新建对话', [answer(THREAD_A)]),
                                  ('检查界面', [answer(THREAD_B), answer(THREAD_A)])]:
                tools.call = Mock(side_effect=replies)
                request = self.request(text, quote=card)
                result = self.controller.handle(request)
                self.assertIn('无法核对', result)
                self.assertEqual(self.controller.handle(request), result)
                self.assertEqual(tools.call.call_count, len(replies))
                self.assertTrue(all(c.args[0] == 'read_thread' for c in tools.call.call_args_list))
                self.assertEqual(self.calls, [])
            with self.store.connect() as db:
                self.assertEqual([row[0] for row in db.execute('SELECT state FROM receipts')],
                                 ['rejected', 'rejected'])

    def test_reissued_thread_reference_survives_eviction_in_its_scope(self):
        def card(ident):
            return self.store.reference('test', 'thread', {'thread_id': ident})

        with patch.object(self.store, 'MAX_THREAD_REFS_PER_SCOPE', 2), \
                patch('control_store.time.time', side_effect=[10, 20, 30, 40]):
            original = card(THREAD_A)
            oldest = card(THREAD_B)
            self.assertEqual(card(THREAD_A), original)
            latest = card('third')
        self.assertIsNotNone(self.store.get_reference('test', original))
        self.assertIsNone(self.store.get_reference('test', oldest))
        self.assertIsNotNone(self.store.get_reference('test', latest))
        self.assertIsNone(self.store.get_reference('other', original))

    def test_title_selection_uses_project_and_fixed_snapshot(self):
        listing = self.send("对话")
        self.assertIn("［甲］同名对话", listing)
        self.assertIn("空闲", listing)
        self.send("对话")
        card = self.send("2", quote=listing)
        self.assertIn("［乙］", card)
        self.send("你好😀", quote=card)
        self.assertEqual(self.calls, [(THREAD_B, "你好😀")])

    def test_current_desktop_recovers_quote_dispatch_when_the_follower_pipe_is_gone(self):
        from control_backend import NativeBackend
        connection = ('verified-current', 1.0, 'desktop-image')
        tools = Mock()
        tools.discover.return_value = (connection, {'read_thread', 'navigate_to_codex_page'})
        tools.thread.side_effect = [{'status': {'type': 'notLoaded'}},
                                    {'status': {'type': 'active'}}]
        tools.open_thread.return_value = {'state': 'confirmed'}
        tools.read_thread.return_value = {'thread': {'id': THREAD_B, 'status': {'type': 'active'}},
                                          'turns': [{'status': 'inProgress'}]}
        backend = NativeBackend(pipe_factory=Mock(side_effect=FileNotFoundError), app_tools=tools)
        self.controller.backend = backend
        self.controller.queue_func = Mock(return_value=(
            True, f"Queued message 00000000-0000-4000-8000-000000000009 for thread {THREAD_B}."))
        original = build_card(self.store, "test|qqbot:user|user", "thread",
                                         {"thread_id": THREAD_B}, "选择同名对话乙")
        with (patch('native_app_tools.desktop_identities', return_value=[connection]),
              patch('control_contract.supports_queue_command', return_value=True),
              patch.object(backend, 'submission_status', return_value={
                  'status': 'queued', 'payload_verified': True})):
            request = self.request("排队核对 😀", quote=original)
            reply = self.controller.handle(request)
            self.controller.handle(request)
        self.assertIn('正在排队', reply)
        self.assertEqual(tools.open_thread.call_count, 1)
        self.assertEqual(tools.open_thread.call_args.args[:2], (THREAD_B, connection[0]))
        self.controller.queue_func.assert_called_once_with(
            THREAD_B, '排队核对 😀', expected_connection=connection[0])

    def test_explicit_selection_opens_unloaded_chat_once_and_keeps_quote_valid(self):
        loaded = set()
        opened = []
        def owner(thread):
            if thread not in loaded:
                raise DesktopControlError('no-client-found')
        def open_thread(thread, connection, operation):
            opened.append((thread, connection))
            loaded.add(thread)
            return {'state': 'confirmed'}
        self.backend.ensure_owner = owner
        self.backend.open_thread = open_thread
        listing = self.send('对话')
        self.assertEqual(opened, [])
        card = self.send('1', quote=listing)
        self.assertIn('已打开并连接', card)
        self.assertEqual(opened, [(THREAD_A, 'same-process')])
        self.assertIn('已选定', self.send('', quote=card))
        self.assertEqual(self.calls, [])

    def test_old_quote_selects_only_this_message_without_a_default_target(self):
        a = self.send("/use " + THREAD_A)
        self.send("/use " + THREAD_B)
        self.send("引号测试", quote=a)
        self.assertIn("没有引用目标对话", self.send("新消息"))
        self.assertEqual(self.calls, [(THREAD_A, "引号测试")])

    def test_durable_thread_card_routes_when_catalog_row_is_temporarily_missing(self):
        card = self.send("/use " + THREAD_A)
        del self.controller.catalog.rows[THREAD_A]
        reply = self.send("继续", quote=card)
        self.assertIn("已提交", reply)
        self.assertEqual(self.calls, [(THREAD_A, "继续")])

    def test_legacy_thread_notice_routes_by_exact_id_when_catalog_row_is_missing(self):
        del self.controller.catalog.rows[THREAD_A]
        reply = self.send("继续", quote=f"旧提醒\n对话编号：{THREAD_A}")
        self.assertIn("已提交", reply)
        self.assertEqual(self.calls, [(THREAD_A, "继续")])

    def test_old_split_rollout_alias_is_canonicalized_before_native_dispatch(self):
        alias = "00000000-0000-7000-8000-000000000099"
        self.controller.catalog.aliases[alias] = THREAD_A
        token = self.store.reference("test|qqbot:user|user", "thread", {"thread_id": alias})
        reply = self.send("继续", quote=f"引用标识：{token}", message_id="split-rollout-alias")
        self.assertIn("已提交", reply)
        self.assertEqual(self.calls, [(THREAD_A, "继续")])

    def test_missing_catalog_row_keeps_exact_reference_when_native_load_fails(self):
        card = self.send("/use " + THREAD_A)
        del self.controller.catalog.rows[THREAD_A]
        self.backend.ensure_owner = lambda _thread: (_ for _ in ()).throw(DesktopControlError("no-client-found"))
        self.backend.open_thread = lambda *_args: {
            'state': 'rejected', 'reply': '原生对话无法载入，未发送。'}
        reply = self.send("继续", quote=card)
        self.assertIn("原生对话无法载入", reply)
        self.assertNotIn("已选定", reply)
        self.assertIn("引用标识：", reply)
        self.assertEqual(self.calls, [])

    def test_missing_catalog_row_loads_silently_before_routing_quoted_message(self):
        card = self.send("/use " + THREAD_A)
        del self.controller.catalog.rows[THREAD_A]
        opened = []
        owner_calls = []

        def owner(thread):
            owner_calls.append(thread)
            if len(owner_calls) == 1:
                raise DesktopControlError("no-client-found")

        def open_thread(thread, connection, operation):
            opened.append((thread, connection))
            return {'state': 'confirmed'}

        self.backend.ensure_owner = owner
        self.backend.open_thread = open_thread
        reply = self.send("继续", quote=card)
        self.assertIn("已提交", reply)
        self.assertNotIn("已选定", reply)
        self.assertEqual(opened, [(THREAD_A, 'same-process')])
        self.assertEqual(self.calls, [(THREAD_A, "继续")])

    def test_all_thread_operations_require_a_quote_even_with_legacy_selection(self):
        with self.store.connect() as db:
            db.execute("INSERT INTO selections VALUES(?,?)", ("test|qqbot:user|user", THREAD_A))
        self.send("/use " + THREAD_B)
        with patch.object(self.backend, "read_settings") as read, patch.object(self.backend, "pause") as pause:
            for text in ("设置", "/current", "正文", "继续", "/continue", "暂停", "/pause", "发送 正文", "引导 正文", "队列", "模型", "思考档位", "权限", "改名 新名字", "压缩上下文", "分支"):
                with self.subTest(text=text):
                    self.assertIn("没有引用目标对话", self.send(text))
            read.assert_not_called()
            pause.assert_not_called()
        self.assertIn("最近对话", self.send("对话"))
        self.assertIn("项目", self.send("项目"))
        self.assertIn("搜索结果", self.send("搜索 同名"))
        self.assertIn("QQ 控制", self.send("帮助"))
        self.assertEqual(self.calls, [])

    def test_duplicate_event_does_not_repeat_but_same_text_new_event_does(self):
        card = self.send("/use " + THREAD_A)
        first = self.send("继续", message_id="id-one", quote=card)
        self.assertEqual(self.send("继续", message_id="id-one", quote=card), first)
        self.send("继续", message_id="id-two", quote=card)
        self.assertEqual(len(self.calls), 2)

    def test_offline_reject_and_reconnect_cutoff_never_replays(self):
        card = self.send("/use " + THREAD_A)
        self.backend.online = False
        self.assertIn("作废", self.send("继续", message_id="offline", quote=card))
        self.backend.online = True
        self.assertIn("作废", self.send("继续", timestamp=time.time() - 10, quote=card))
        self.assertIn("作废", self.send("继续", message_id="offline", quote=card))
        self.assertEqual(self.calls, [])
        self.assertIn("已提交", self.send("继续", message_id="fresh-after-reconnect", quote=card))
        self.assertEqual(self.calls, [(THREAD_A, '继续')])

    def test_gateway_replay_uses_new_reply_time_not_old_quote_time(self):
        card = self.send("/use " + THREAD_A)
        params = self.request("继续", quote=card)
        params["_meta"]["cc_connect"]["connection_ready_at_ms"] = time.time() * 1000 + 2000
        self.assertIn("作废", self.controller.handle(params))
        self.assertIn("已提交", self.send("继续", quote=card))

    def test_lazy_bridge_accepts_first_event_after_gateway_and_desktop_ready(self):
        # The real gateway receives this event before starting its ACP child.
        cold = ControlRouter(ControlStore(Path(self.tmp.name) / 'cold.sqlite'),
                             FakeCatalog(), self.backend,
                             lambda t, text: ControlRouterTests.fake_queue(self, t, text))
        token = cold.store.reference('test|qqbot:user|user', 'thread', {'thread_id': THREAD_A})
        params = self.request('继续', quote=f'引用标识：{token}',
                              message_id='cold-start-event')
        self.assertIn('已提交', cold.handle(params))
        self.assertEqual(self.calls, [(THREAD_A, '继续')])

    def test_legacy_plain_thread_reference_is_rejected_without_scope(self):
        params = self.request('继续', quote=f'旧提醒\n对话编号：{THREAD_A}', message_id='legacy-cross-user')
        params['_meta']['cc_connect']['user_id'] = 'other-member'
        reply = self.controller.handle(params)
        self.assertIn('引用信息不完整', reply)
        self.assertEqual(self.calls, [])

    def test_legacy_notice_is_rejected_in_group_scope_even_for_same_member(self):
        params = self.request('继续', quote=f'旧提醒\n对话编号：{THREAD_A}', message_id='legacy-group')
        params['_meta']['cc_connect']['session_key'] = 'qqbot:group-openid'
        with patch.dict(os.environ, {'CC_SESSION_KEY': 'qqbot:group-openid'}, clear=False):
            reply = self.controller.handle(params)
        self.assertIn('引用信息不完整', reply)
        self.assertEqual(self.calls, [])

    def test_bridge_recreation_keeps_live_events_and_receipt_deduplication(self):
        card = self.send('/use ' + THREAD_A)
        for index in range(3):
            params = self.request('继续', quote=card, message_id=f'before-acp-start-{index}')
            restarted = ControlRouter(
                self.store, FakeCatalog(), self.backend,
                lambda t, text: ControlRouterTests.fake_queue(self, t, text))
            reply = restarted.handle(params)
            self.assertIn('已提交', reply)
            self.assertEqual(restarted.handle(params), reply)
        self.assertEqual(self.calls, [(THREAD_A, '继续')] * 3)

    def test_lazy_bridge_still_rejects_events_before_actual_ready_boundaries(self):
        for boundary in ('gateway', 'desktop'):
            with self.subTest(boundary=boundary):
                sent = time.time() - 1
                params = self.request('继续', quote=f'对话编号：{THREAD_A}',
                                      message_id=boundary, timestamp=sent)
                if boundary == 'gateway':
                    params['_meta']['cc_connect']['connection_ready_at_ms'] = (sent + 0.5) * 1000
                backend = FakeBackend()
                if boundary == 'desktop':
                    backend.probe = lambda: ('new-desktop', sent + 0.5)
                cold = ControlRouter(ControlStore(Path(self.tmp.name) / (boundary + '.sqlite')),
                                     FakeCatalog(), backend,
                                     lambda t, text: ControlRouterTests.fake_queue(self, t, text))
                self.assertIn('作废', cold.handle(params))
        self.assertEqual(self.calls, [])

    def test_bridge_state_store_failure_fails_closed_before_dispatch(self):
        with patch.object(self.store, 'begin_bridge_session', side_effect=sqlite3.OperationalError('locked')):
            with patch.object(self.backend, 'probe') as probe:
                self.assertIn('写入 QQ 网关 READY 边界失败', self.send('继续'))
                probe.assert_not_called()
        self.assertEqual(self.calls, [])

    def test_backend_call_forwards_expected_connection_alias(self):
        observed = []
        class ExpectedConnectionBackend:
            def read_settings(self, thread_id, expected_connection=None):
                observed.append((thread_id, expected_connection))
                return {}
        ctx = CommandContext('test', 'generation-a', self.store, FakeCatalog(), ExpectedConnectionBackend())
        self.assertEqual(ctx.call('read_settings', THREAD_A), {})
        self.assertEqual(observed, [(THREAD_A, 'generation-a')])

    def test_bridge_restart_for_one_qq_session_does_not_invalidate_another(self):
        with patch.dict(os.environ, {'CC_SESSION_KEY': 'qqbot:other'}, clear=False):
            other = ControlRouter(
                self.store, FakeCatalog(), self.backend,
                lambda t, text: ControlRouterTests.fake_queue(self, t, text))
            other_card_params = self.request('/use ' + THREAD_A, message_id='other-select')
            other_card_params['_meta']['cc_connect'].update({'session_key': 'qqbot:other', 'user_id': 'other'})
            other_card = other.handle(other_card_params)
            event_time = time.time()
            other_params = self.request('继续', quote=other_card, message_id='other-session-event',
                                        timestamp=event_time + 0.01)
            other_params['_meta']['cc_connect'].update({'session_key': 'qqbot:other', 'user_id': 'other'})
            other_reply = other.handle(other_params)
            self.assertIn('已提交', other_reply)
        self.assertEqual(self.calls, [(THREAD_A, '继续')])

    def test_missing_metadata_fake_body_identity_and_wrong_user_quote_rejected(self):
        self.assertIn("缺少", self.controller.handle({"prompt": [{"text": "/continue"}]}))
        card = self.send("/use " + THREAD_A)
        params = self.request("继续", quote=card)
        params["_meta"]["cc_connect"]["user_id"] = "other"
        self.assertIn("过期", self.controller.handle(params))
        self.assertEqual(self.calls, [])

    def test_malformed_metadata_and_quote_return_clear_rejection(self):
        for envelope in (None, [], "invalid"):
            self.assertIn("缺少", self.controller.handle({"_meta": envelope}))
        params = self.request("继续")
        params["_meta"]["cc_connect"]["quoted_text"] = ["fake"]
        self.assertIn("引用信息格式", self.controller.handle(params))
        self.assertEqual(self.calls, [])

    def test_unloaded_target_does_not_invalidate_another_online_owner(self):
        a = self.send("/use " + THREAD_A)
        b = self.send("/use " + THREAD_B)
        with patch.object(self.backend, "ensure_owner", side_effect=DesktopControlError("no-client-found")):
            self.assertIn("无法连接该对话", self.send("继续", quote=a))
        self.assertIn("已提交", self.send("继续", quote=b))
        self.assertEqual(self.calls, [(THREAD_B, "继续")])

    def test_timeout_is_unknown_without_retry(self):
        card = self.send("/use " + THREAD_A)
        self.controller.queue_func = lambda t, text: (False, "codex queue 超时。")
        reply = self.send("继续", message_id="uncertain", quote=card)
        self.assertIn("可能已经执行", reply)
        self.assertEqual(self.send("继续", message_id="uncertain", quote=card), reply)

    def test_native_idle_start_returns_immediate_receipt_and_duplicate_does_not_send(self):
        card = self.send('/use ' + THREAD_A)
        with patch.object(self.backend, 'submit_message', return_value={
                'state': 'confirmed', 'mode': 'started', 'turn_id': 'new-turn'}) as submit:
            reply = self.send('暂停后的新消息', quote=card, message_id='native-start')
            self.assertIn('这条新消息没有排队', reply)
            self.assertIn('模型、思考档位和权限', reply)
            self.assertEqual(self.send('暂停后的新消息', quote=card, message_id='native-start'), reply)
            submit.assert_called_once()
            self.assertEqual(self.calls, [])

    def test_runtime_with_unsupported_state_schema_stays_alive_and_fails_closed(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            data = root / 'CodexCC'; data.mkdir()
            db = sqlite3.connect(data / 'control-state.sqlite')
            db.execute('PRAGMA user_version=99'); db.close()
            original = (data / 'control-state.sqlite').read_bytes()
            with patch.dict(os.environ, {'CC_DATA_DIR': str(data), 'LOCALAPPDATA': str(root),
                                         'CODEX_HOME': str(root / '.codex')}):
                router = ControlRouter.runtime(lambda *_: (False, ''))
                reply = router.handle({})
            self.assertIn('control-state.sqlite 无法打开或版本不受支持', reply)
            self.assertEqual((data / 'control-state.sqlite').read_bytes(), original)

    def test_native_busy_queue_returns_visible_queue_card(self):
        card = self.send('/use ' + THREAD_A)
        entry = {'id': '00000000-0000-4000-8000-000000000009', 'summary': '忙时消息',
                 'status': 'queued', 'digest': 'digest', 'paused': False}
        with patch.object(self.backend, 'submit_message', return_value={
                'state': 'confirmed', 'mode': 'queued', 'native': True,
                'queue_id': entry['id'], 'entry': entry}) as submit:
            reply = self.send('忙时消息', quote=card, message_id='native-queue')
            self.assertIn('可见待发送列表', reply)
            self.assertIn(entry['id'], reply)
            self.assertIn('队列', reply)
            submit.assert_called_once()
            self.assertEqual(self.calls, [])

    def test_busy_message_returns_queue_number_and_status_card(self):
        listing = self.send('对话')
        card = self.send('1', quote=listing)
        reply = self.send('忙时要处理的消息', quote=card)
        self.assertIn('已提交给 Codex', reply)
        self.assertIn('正在排队', reply)
        self.assertIn('00000000-0000-4000-8000-000000000009', reply)
        self.assertIn('删除', reply)
        self.assertEqual(self.calls, [(THREAD_A, '忙时要处理的消息')])

    def test_queue_success_without_exact_ack_is_reported_as_unconfirmed(self):
        card = self.send('/use ' + THREAD_A)
        with patch.object(self.backend, 'submit_message', return_value={
                'state': 'confirmed', 'mode': 'queued', 'detail': 'queue returned success'}):
            reply = self.send('不要重复发送的消息', quote=card, message_id='queue-without-id')
        self.assertIn('没有返回可匹配的队列编号', reply)
        self.assertIn('无法确认这条消息是否入队或开始执行', reply)
        self.assertIn('不会重发', reply)
        self.assertNotIn('已提交给 Codex', reply)
        self.assertNotIn('已进入对话', reply)
        self.assertEqual(self.calls, [])

    def test_window_error_does_not_mask_version_mismatch_or_unknown_native_state(self):
        card = self.send('/use ' + THREAD_A)
        for error, hint in (('no-client-found', '未载入'),
                            ('request-version-mismatch', '接口版本不匹配'),
                            ('invalid-response', '错误码 invalid-response')):
            with self.subTest(error=error), patch.object(self.backend, 'read_settings', side_effect=DesktopControlError(error)):
                reply = self.send('设置', quote=card)
                self.assertIn(hint, reply)
        self.assertEqual(self.calls, [])

    def test_reserved_command_can_be_forced_to_normal_text(self):
        card = self.send("/use " + THREAD_A)
        self.assertIn("已暂停", self.send("暂停", quote=card))
        self.send("发送 暂停", quote=card)
        self.assertEqual(self.calls, [(THREAD_A, "暂停")])

    def test_settings_show_actual_values_and_never_use_global_defaults(self):
        card = self.send("/use " + THREAD_A)
        reply = self.send("设置", quote=card)
        self.assertIn("gpt-test", reply)
        self.assertIn("max", reply)
        self.assertIn("完全访问", reply)
        self.assertEqual(self.calls, [])

    def test_settings_do_not_invent_default_permission_values_for_missing_fields(self):
        card = self.send('/use ' + THREAD_A)
        with patch.object(self.backend, 'control_state', create=True, return_value={
                **self.backend.settings, 'permissions': {'activePermissionProfile': None},
                'permissions_known': True, 'snapshot_complete': True}):
            reply = self.send('设置', quote=card)
        self.assertIn('未返回 sandboxPolicy', reply)
        self.assertIn('未返回 approvalPolicy', reply)
        self.assertNotIn('权限：原生默认', reply)
        self.assertEqual(self.calls, [])

    def test_effort_options_and_direct_value_write_only_quoted_thread(self):
        card = self.send("/use " + THREAD_B)
        options = self.send("思考档位", quote=card)
        self.assertIn("1. high", options)
        reply = self.send("1", quote=options)
        self.assertIn("回读确认", reply)
        self.assertEqual(self.backend.updates, [(THREAD_B, {"effort": "high"})])
        self.assertIn("未修改", self.send("2", quote=options))
        self.assertIn("回读确认", self.send("思考档位 max", quote=card))
        self.assertEqual(self.backend.settings['effort'], 'max')
        self.assertEqual(self.calls, [])

    def test_model_change_requires_supported_effort_and_never_downgrades(self):
        card = self.send("/use " + THREAD_A)
        options = self.send("模型", quote=card)
        self.assertIn("不会自动降档", self.send("2", quote=options))
        self.assertEqual(self.backend.updates, [])
        reply = self.send("2 high", quote=options)
        self.assertIn("gpt-second", reply)
        self.assertEqual(self.backend.settings, {"model": "gpt-second", "effort": "high"})
        self.assertEqual(self.calls, [])

    def test_setting_option_cache_is_rechecked_before_modification(self):
        card = self.send("/use " + THREAD_A)
        options = self.send("思考档位", quote=card)
        with patch.object(self.controller.catalog, "models", side_effect=ValueError("stale")):
            self.assertIn("未修改", self.send("1", quote=options))
        self.assertEqual(self.backend.updates, [])

    def test_legacy_setting_options_without_connection_are_rejected(self):
        card = self.send('/use ' + THREAD_A)
        token = self.store.reference('test|qqbot:user|user', 'setting_options', {
            'thread_id': THREAD_A, 'field': 'effort', 'options': [{'effort': 'high'}],
            'remaining': [], 'offset': 0, 'source': 'legacy',
            'baseline': {'model': 'gpt-test', 'effort': 'max'},
        })
        quote = f'引用标识：{token}'
        self.assertIn('旧连接', self.send('1', quote=quote))
        self.assertEqual(self.backend.updates, [])

    def test_long_setting_options_use_fixed_pages_without_cutting_controls(self):
        card = self.send("/use " + THREAD_A)
        options = [{"model": f'model-{i}', "name": '较长的模型名称' * 9, "efforts": ['high', 'max']} for i in range(40)]
        catalog = {"source": "测试目录", "options": options}
        with patch.object(self.controller.catalog, "models", return_value=catalog):
            first = self.send("模型", quote=card)
            self.assertIn("下一页", first)
            self.assertTrue(first.rstrip().splitlines()[-1].startswith('引用标识：'))
            second = self.send("下一页", quote=first)
            import re
            number = re.search(r'(?m)^(\d+)\. ', second).group(1)
            reply = self.send(number, quote=second)
            self.assertIn("回读确认", reply)
            self.assertEqual(self.backend.settings['model'], f'model-{int(number)-1}')

    def test_restart_ignores_obsolete_routes_and_preserves_scoped_cards(self):
        root = Path(self.tmp.name)
        route = root / "qq-desktop-routes.json"
        route.write_bytes(b"{")
        scope = "test|qqbot:user|user"
        store = ControlStore(root / "control-state.sqlite")
        with store.connect() as db:
            db.executemany("INSERT INTO selections VALUES(?,?)", [(scope, THREAD_A), ("other", THREAD_B)])
        card = ControlRouter(store, self.controller.catalog, self.backend, self.fake_queue).handle(self.request("/use " + THREAD_B))
        with patch.dict(os.environ, {"CC_DATA_DIR": str(root), "CODEX_HOME": str(root)}):
            router = ControlRouter.runtime(self.fake_queue)
        router.availability_check = lambda: True
        router.backend, router.catalog = self.backend, self.controller.catalog
        self.assertIn("没有引用目标对话", router.handle(self.request("继续")))
        self.assertIn("已清除", router.handle(self.request("/forget")))
        self.assertIn("已提交", router.handle(self.request("继续", quote=card)))
        self.assertEqual(self.calls, [(THREAD_B, "继续")])
        self.assertEqual(route.read_bytes(), b"{")
        with store.connect() as db:
            self.assertEqual([tuple(row) for row in db.execute("SELECT * FROM selections")], [("other", THREAD_B)])

    def test_post_write_card_failure_is_unknown_not_offline_rejection(self):
        card = self.send('/use ' + THREAD_A)
        with patch.object(self.store, 'reference', side_effect=OSError('disk-error')):
            reply = self.send('思考档位 high', quote=card)
        self.assertIn('原生请求可能已到达', reply)
        self.assertEqual(len(self.backend.updates), 1)

    def test_duplicate_across_router_instances_during_and_after_submission(self):
        card = self.send('/use ' + THREAD_A)
        req = self.request('并发正文', quote=card, message_id='concurrent')
        other = ControlRouter(ControlStore(Path(self.tmp.name) / 'control.sqlite'), FakeCatalog(),
                              FakeBackend(), self.controller.queue_func)
        entered, release = threading.Event(), threading.Event()
        def slow_queue(thread_id, text):
            entered.set()
            if not release.wait(10):
                raise TimeoutError('test-timeout')
            return self.fake_queue(thread_id, text)

        self.controller.queue_func = slow_queue
        with ThreadPoolExecutor(max_workers=1) as pool:
            task = pool.submit(self.controller.handle, req)
            try:
                self.assertTrue(entered.wait(5))
                with patch.object(other.backend, 'probe') as probe:
                    reply = other.handle(req)
                    probe.assert_not_called()
                    self.assertIn('没有再次分派', reply)
            finally:
                release.set()
            first = task.result(timeout=10)
        self.assertEqual(other.handle(req), first)
        self.assertEqual(self.calls, [(THREAD_A, '并发正文')])

    def test_state_store_failure_never_replays_native_operation(self):
        card = self.send('/use ' + THREAD_A)
        with patch.object(self.store, 'begin', side_effect=sqlite3.OperationalError('locked')):
            self.assertIn('未执行', self.send('继续', quote=card))
        self.assertEqual(self.calls, [])
        with patch.object(self.store, 'finish', side_effect=sqlite3.OperationalError('locked')):
            self.assertIn('未能保存', self.send('继续', quote=card, message_id='claimed'))
        reopened = ControlRouter(ControlStore(Path(self.tmp.name) / 'control.sqlite'),
                                 FakeCatalog(), FakeBackend(), self.controller.queue_func)
        with patch.object(reopened.backend, 'probe') as probe:
            reply = reopened.handle(self.request('继续', quote=card, message_id='claimed'))
            self.assertIn('中断', reply)
            self.assertIn('没有再次分派', reply)
            probe.assert_not_called()
        self.assertEqual(len(self.calls), 1)


if __name__ == "__main__":
    unittest.main()
