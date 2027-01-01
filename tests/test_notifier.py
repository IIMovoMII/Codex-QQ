from __future__ import annotations

import sys
import json
import io
import re
import tempfile
import unittest
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch


PACKAGE_DIR = Path(__file__).resolve().parents[1] / "src" / "codex_desktop_weixin"
sys.path.insert(0, str(PACKAGE_DIR))

from models import Confidence, Notification, TurnState
from notifier import reply_label, image_plan, prefers_image, notification_pages, CCConnectSender, DeliverySettings, NotificationDispatcher, format_notification, save_delivery_settings, is_local_api_delivery_error


class FakeSender:
    def __init__(self, success: bool = True) -> None:
        self.success = success
        self.messages: list[str] = []

    def send(self, message: str) -> tuple[bool, str]:
        self.messages.append(message)
        return self.success, "ok" if self.success else "offline"


class RecoveringSender:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def send(self, message: str) -> tuple[bool, str]:
        self.messages.append(message)
        if len(self.messages) == 1:
            return False, "failed to connect: dial unix api.sock: invalid argument"
        return True, "ok"


class NotificationDispatcherTests(unittest.TestCase):
    def note(self) -> Notification:
        return Notification(
            session_id="s",
            turn_id="t",
            state=TurnState.COMPLETED,
            confidence=Confidence.CERTAIN,
            title="【项目】Codex 任务已完成",
            message="完成内容",
            model="gpt-test",
            dedupe_key="s:t:completed",
        )

    def test_shadow_mode_never_calls_sender(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            sender = FakeSender()
            dispatcher = NotificationDispatcher(Path(temporary), sender=sender)
            dispatcher.emit(self.note())
            dispatcher.flush()
            self.assertEqual(sender.messages, [])
            self.assertTrue(dispatcher.log_path.exists())

    def test_corrupt_settings_are_visible_errors_not_silent_shadow(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = root / 'settings.json'
            settings.write_text('{broken', encoding='utf-8')
            with self.assertRaises(ValueError):
                DeliverySettings.load(settings)
            settings.write_text(json.dumps({'mode': 'mystery'}), encoding='utf-8')
            with self.assertRaises(ValueError):
                DeliverySettings.load(settings)

    def test_doctor_reports_invalid_delivery_configuration_as_unhealthy(self):
        import cli
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'settings.json').write_text('{broken', encoding='utf-8')
            output = io.StringIO()
            with patch('cli.hook_install_status', return_value={}), patch('sys.stdout', output):
                result = cli.command_doctor(root / '.codex', root)
            self.assertEqual(result, 1)
            self.assertEqual(json.loads(output.getvalue())['delivery_mode'], 'invalid')

    def test_successful_delivery_is_not_resent_if_sent_archive_move_fails(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            save_delivery_settings(root / 'settings.json', DeliverySettings(mode='cc-connect'))
            sender = FakeSender()
            dispatcher = NotificationDispatcher(root, sender=sender)
            note = self.note(); dispatcher.emit(note)
            original_replace = __import__('notifier').os.replace
            def fail_sent(source, destination):
                if Path(destination).parent == dispatcher.sent:
                    raise PermissionError('locked archive')
                return original_replace(source, destination)
            with patch('notifier.os.replace', side_effect=fail_sent):
                self.assertEqual(dispatcher.flush(), 1)
            pending = list(dispatcher.pending.glob('*.json'))
            self.assertEqual(len(sender.messages), 1)
            self.assertTrue((dispatcher.sent_state / pending[0].name).exists())
            restarted_sender = FakeSender()
            restarted = NotificationDispatcher(root, sender=restarted_sender)
            self.assertEqual(restarted.flush(), 0)
            self.assertEqual(restarted_sender.messages, [])
            self.assertEqual(list(restarted.sent.glob('*.json'))[0].name, pending[0].name)

    def test_pending_notices_flush_in_created_time_order(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            save_delivery_settings(root / 'settings.json', DeliverySettings(mode='cc-connect'))
            sender = FakeSender(); dispatcher = NotificationDispatcher(root, sender=sender)
            now = self.note().created_at
            notes = [replace(self.note(), turn_id=f't{i}', title=f'notice-{i}',
                             dedupe_key=f'event-{i}', created_at=now - timedelta(seconds=5 - i))
                     for i in range(6)]
            for note in reversed(notes):
                dispatcher.emit(note)
            self.assertEqual(dispatcher.flush(max_items=10), 6)
            self.assertEqual([next(f'notice-{i}' for i in range(6) if f'notice-{i}' in message)
                              for message in sender.messages], [f'notice-{i}' for i in range(6)])

    def test_process_exit_notices_are_disabled_and_legacy_pending_is_retired(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            save_delivery_settings(root / 'settings.json', DeliverySettings(mode='cc-connect'))
            sender = FakeSender()
            dispatcher = NotificationDispatcher(root, sender=sender)
            crash = replace(self.note(), state=TurnState.CRASHED, dedupe_key='s:t:crashed')
            dispatcher.emit(crash)
            self.assertEqual(list(dispatcher.pending.glob('*.json')), [])
            self.assertFalse(dispatcher.log_path.exists())
            # Simulate a notice persisted by the old implementation.
            name = dispatcher._item_name(crash)
            (dispatcher.pending / name).write_text(json.dumps({
                'notification': crash.to_dict(), 'message': '不应发出的旧退出提醒',
                'attempts': 0, 'next_attempt_at': crash.created_at.isoformat()}), encoding='utf-8')
            dispatcher.emit(self.note())
            self.assertEqual(dispatcher.flush(max_items=10), 1)
            self.assertEqual(sender.messages, [format_notification(self.note())])
            self.assertFalse((dispatcher.pending / name).exists())
            retired = json.loads((root / 'outbox' / 'obsolete' / name).read_text(encoding='utf-8'))
            self.assertEqual(retired['reason'], 'process-exit-notifications-disabled')

    def test_notification_contains_full_thread_reference_for_qq_quote(self) -> None:
        rendered = format_notification(self.note())
        self.assertIn("对话编号：s", rendered)

    def test_completion_pages_keep_body_and_route(self):
        text = "## 结果\n\n" + ("- **重点**\n    缩进😀\n" * 300) + "尾部"
        note = replace(self.note(), message=text)
        pages = notification_pages(note, "token")
        self.assertGreater(len(pages), 2)
        for i, page in enumerate(pages, 1):
            self.assertLessEqual(len(page), 1800)
            self.assertIn(f" · {i}/{len(pages)}", page)
            self.assertTrue(page.endswith("对话编号：s\n引用标识：token"))
        self.assertEqual("".join(page.split("\n\n", 1)[1].split("\n\n模型：")[0] for page in pages), text)

    def test_label_follows_session_and_turn_not_title(self):
        note = self.note()
        label = reply_label(note)
        self.assertRegex(label, r"^[A-Z2-7]{4}-[A-Z2-7]{3}$")
        self.assertEqual(label, reply_label(replace(note, title="重命名", message="正文")))
        other = reply_label(replace(note, turn_id="other"))
        self.assertEqual(label[:4], other[:4])
        self.assertNotEqual(label, other)
        self.assertNotEqual(label[:4], reply_label(replace(note, session_id="other"))[:4])
        pages = notification_pages(replace(note, message="长" * 4000))
        for i, page in enumerate(pages, 1):
            self.assertTrue(page.startswith(f"✅ {label} · {i}/3 "))

    def test_two_sessions_serialize_across_restart_but_allow_approval(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            save_delivery_settings(root / "settings.json", DeliverySettings(mode="cc-connect"))
            sender = FakeSender()
            dispatcher = NotificationDispatcher(root, sender=sender)
            first = replace(self.note(), message="甲" * 2200)
            second = replace(first, session_id="other", message="乙" * 2300, dedupe_key="second",
                             created_at=first.created_at + timedelta(microseconds=1))
            dispatcher.emit(first)
            dispatcher.emit(second)
            dispatcher.flush(max_items=10)
            self.assertEqual(sender.messages, notification_pages(first)[:1])
            dispatcher = NotificationDispatcher(root, sender=sender)
            urgent = replace(second, state=TurnState.WAITING_APPROVAL, dedupe_key="approval", message="请确认")
            dispatcher.emit(urgent)
            dispatcher.flush(max_items=10)
            self.assertEqual(sender.messages[1:], [format_notification(urgent)])
            for name in (first, second):
                path = dispatcher.pending / dispatcher._item_name(name)
                item = json.loads(path.read_text(encoding="utf8"))
                item["next_attempt_at"] = first.created_at.isoformat()
                path.write_text(json.dumps(item), encoding="utf8")
                dispatcher.flush(max_items=10)
            self.assertEqual(sender.messages[2:], notification_pages(first)[1:] + notification_pages(second))

    def test_retry_backoff_releases_other_completions(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            save_delivery_settings(root / "settings.json", DeliverySettings(mode="cc-connect"))
            sender = FakeSender()
            dispatcher = NotificationDispatcher(root, sender=sender)
            note = replace(self.note(), message="长" * 2200)
            dispatcher.emit(note)
            dispatcher.flush()
            path, = dispatcher.pending.glob("*.json")
            item = json.loads(path.read_text(encoding="utf8"))
            item["next_attempt_at"] = note.created_at.isoformat()
            path.write_text(json.dumps(item), encoding="utf8")
            sender.success = False
            dispatcher.flush()
            sender.success = True
            other = replace(self.note(), session_id="other", dedupe_key="next")
            dispatcher.emit(other)
            self.assertEqual(dispatcher.flush(), 1)
            self.assertEqual(sender.messages[-1], format_notification(other))

    def test_reply_preferences(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict("os.environ", {"CODEX_QQ_REPLY_IMAGES":"1"}):
            root = Path(tmp)
            save_delivery_settings(root / "settings.json", DeliverySettings(mode="cc-connect"))
            dispatcher = NotificationDispatcher(root)
            with patch.object(dispatcher, "_reference_token", return_value="abcdefgh1234"), patch(
                    "notifier.render_pages", return_value=["cGFnZTE="]) as render:
                for mode, long_mode, body, image in [
                        ("auto", "summary", "长"*6000, False), ("auto", "split", "长"*6000, False),
                        ("image", "image", "短", True), ("markdown", "image", "$$x$$", False),
                        ("plain", "image", "长"*6000, False), ("auto", "image", "$$x$$", True)]:
                    (root / "ui-preferences.json").write_text(json.dumps(
                        dict(replyFormat=mode, longReply=long_mode, imageTheme="dark")), encoding="utf8")
                    note = replace(self.note(), session_id="s"*36, message=body, dedupe_key=mode+long_mode)
                    dispatcher.emit(note)
                    item = json.loads((dispatcher.pending / dispatcher._item_name(note)).read_text(encoding="utf8"))
                    self.assertEqual(bool(item.get("images")), image)
                    if image:
                        render.assert_called_with(note, "dark")
                    if long_mode == "summary":
                        self.assertFalse(item["remaining_pages"])
                        self.assertIn("仅显示摘要", item["message"])

    def test_image_selection(self):
        self.assertFalse(prefers_image("| 名称 | 数量 |\n|---|---|\n| A | 2 |"))
        self.assertFalse(prefers_image("```py\nprint(42)\n```"))
        self.assertTrue(prefers_image("长" * 5001))
        self.assertTrue(prefers_image("```py\n" + "pass\n" * 16 + "```"))
        self.assertTrue(prefers_image("$$x^2$$"))
        with patch("notifier.render_pages", side_effect=OSError) as render:
            note = replace(self.note(), session_id="s" * 36, message="$$x^2$$")
            self.assertEqual(image_plan(note, "../bad"), {})
            render.assert_not_called()
            self.assertEqual(image_plan(note, "abcdefgh1234"), {})
            render.assert_called_once()

    def test_image_queue_restart_and_fallback(self):
        class MediaSender(FakeSender):
            images = []
            def send_image(self, data, thread, token):
                self.images.append((data, thread, token))
                return data == b"page1", "media"

        with tempfile.TemporaryDirectory() as temporary, patch.dict("os.environ", {"CODEX_QQ_REPLY_IMAGES": "1"}):
            root = Path(temporary)
            save_delivery_settings(root / "settings.json", DeliverySettings(mode="cc-connect"))
            note = replace(self.note(), session_id="s" * 36, message="## 示例\n\n$$x^2$$")
            sender = MediaSender()
            dispatcher = NotificationDispatcher(root, sender=sender)
            with patch.object(dispatcher, "_reference_token", return_value="abcdefgh1234"), patch(
                    "notifier.render_pages", return_value=["cGFnZTE=", "cGFnZTI="]):
                dispatcher.emit(note)
            path, = dispatcher.pending.glob("*.json")
            other = replace(self.note(), session_id="other", dedupe_key="other")
            dispatcher.emit(other)
            for delivered in [0, 0, 1]:
                item = json.loads(path.read_text(encoding="utf8"))
                item["next_attempt_at"] = note.created_at.isoformat()
                path.write_text(json.dumps(item), encoding="utf8")
                active = NotificationDispatcher(root, sender=sender)
                self.assertEqual(active.flush(), delivered)
                if not delivered:
                    self.assertEqual(active.flush(max_items=10), 0)
            self.assertEqual(sender.images, [(page, note.session_id, "abcdefgh1234") for page in (b"page1", b"page2")])
            self.assertIn("2 张图", sender.messages[0])
            self.assertIn(reply_label(note), sender.messages[0])
            self.assertEqual(sender.messages[1:], notification_pages(note, "abcdefgh1234"))
            self.assertFalse(path.exists())

    def test_image_success_discards_text_fallback(self):
        item = {"images": ["one", "two"], "image_token": "token", "remaining_pages": ["backup"]}
        self.assertTrue(NotificationDispatcher._advance_page(item))
        self.assertFalse(NotificationDispatcher._advance_page(item))
        self.assertEqual(item, {"remaining_pages": []})

    def test_split_code_fence(self):
        pages = notification_pages(replace(self.note(), message="```py\n" + "    pass\n" * 500 + "```"))
        self.assertGreater(len(pages), 1)
        for page in pages:
            self.assertEqual(page.count("```"), 2)

    def test_resume_completion_after_restart(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            save_delivery_settings(root / "settings.json", DeliverySettings(mode="cc-connect"))
            sender = FakeSender()
            note = replace(self.note(), message="中" * 2100 + "end")
            dispatcher = NotificationDispatcher(root, sender=sender)
            dispatcher.emit(note)
            self.assertEqual(dispatcher.flush(), 0)
            path, = dispatcher.pending.glob("*.json")
            def due():
                item = json.loads(path.read_text(encoding="utf8"))
                item["next_attempt_at"] = note.created_at.isoformat()
                path.write_text(json.dumps(item), encoding="utf8")
            due()
            sender.success = False
            self.assertEqual(NotificationDispatcher(root, sender=sender).flush(), 0)
            sender.success = True
            due()
            restarted = NotificationDispatcher(root, sender=sender)
            restarted.emit(note)
            self.assertEqual(restarted.flush(), 1)
            self.assertEqual(sender.messages, [*notification_pages(note), notification_pages(note)[1]])
            self.assertFalse(path.exists())

    def test_long_notification_keeps_full_route_footer(self) -> None:
        note = replace(self.note(), message="完整中文😀" * 1000, session_id="00000000-0000-7000-8000-000000000001")
        rendered = format_notification(note)
        self.assertLessEqual(len(rendered), 2000)
        self.assertTrue(rendered.endswith("对话编号：" + note.session_id))

    def test_long_waiting_notice_retains_action_hint_and_route(self):
        note = replace(self.note(), state=TurnState.WAITING_INPUT, message='长问题😀' * 1000)
        rendered = format_notification(note)
        self.assertIn('发送“待办”', rendered)
        self.assertLessEqual(len(rendered), 2000)
        self.assertTrue(rendered.endswith('对话编号：s'))

    def test_redacted_missing_socket_error_still_allows_one_local_recovery(self):
        self.assertTrue(is_local_api_delivery_error('Error: cc-connect is not running (socket not found: <本地路径>'))
        self.assertFalse(is_local_api_delivery_error('qqbot api returned 400'))

    def test_cc_connect_sender_sends_plain_text_without_internal_marker(self) -> None:
        settings = DeliverySettings(mode="cc-connect", executable="cc-connect")
        sender = CCConnectSender(settings)
        completed = type("Completed", (), {"returncode": 0, "stdout": "", "stderr": ""})()
        with patch("notifier.subprocess.run", return_value=completed) as run:
            ok, _detail = sender.send("【测试】提醒")
        self.assertTrue(ok)
        self.assertEqual(run.call_args.kwargs["input"], "【测试】提醒")

    def test_cc_connect_mode_queues_delivers_and_deduplicates(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            save_delivery_settings(root / "settings.json", DeliverySettings(mode="cc-connect"))
            sender = FakeSender()
            dispatcher = NotificationDispatcher(root, sender=sender)
            dispatcher.emit(self.note())
            dispatcher.emit(self.note())
            self.assertEqual(len(list(dispatcher.pending.glob("*.json"))), 1)
            self.assertEqual(dispatcher.flush(), 1)
            self.assertEqual(len(sender.messages), 1)
            self.assertIn("完成内容", sender.messages[0])
            self.assertEqual(len(list(dispatcher.sent.glob("*.json"))), 1)

    def test_second_waiting_request_in_same_turn_has_a_distinct_delivery_key(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            save_delivery_settings(root / 'settings.json', DeliverySettings(mode='cc-connect'))
            sender = FakeSender(); dispatcher = NotificationDispatcher(root, sender=sender)
            first = replace(self.note(), state=TurnState.WAITING_APPROVAL,
                            dedupe_key='s:t:waiting_approval:0')
            second = replace(first, dedupe_key='s:t:waiting_approval:1')
            dispatcher.emit(first); self.assertEqual(dispatcher.flush(), 1)
            dispatcher.emit(second); self.assertEqual(dispatcher.flush(), 1)
            dispatcher.emit(first)
            self.assertEqual(dispatcher.flush(), 0)
            self.assertEqual(len(sender.messages), 2)

    def test_same_event_key_is_not_resent_when_rendered_text_changes(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            save_delivery_settings(root / "settings.json", DeliverySettings(mode="cc-connect"))
            sender = FakeSender()
            dispatcher = NotificationDispatcher(root, sender=sender)
            original = self.note()
            rerendered = Notification(
                session_id=original.session_id,
                turn_id=original.turn_id,
                state=original.state,
                confidence=original.confidence,
                title="【稍后解析出的标题】Codex 任务已完成",
                message="同一事件在重启后得到更完整的摘要",
                model=original.model,
                dedupe_key=original.dedupe_key,
            )

            dispatcher.emit(original)
            self.assertEqual(dispatcher.flush(), 1)
            dispatcher.emit(rerendered)
            self.assertEqual(dispatcher.flush(), 0)
            self.assertEqual(len(sender.messages), 1)
            self.assertEqual(len(list(dispatcher.sent.glob("*.json"))), 1)

    def test_local_api_failure_recovers_once_and_retries_same_message(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            save_delivery_settings(root / "settings.json", DeliverySettings(mode="cc-connect"))
            sender = RecoveringSender()
            dispatcher = NotificationDispatcher(root, sender=sender)
            dispatcher.emit(self.note())

            with patch("notifier.recover_local_cc_connect", return_value=(True, "restarted")) as recover:
                self.assertEqual(dispatcher.flush(), 1)

            recover.assert_called_once_with(root)
            self.assertEqual(len(sender.messages), 2)
            self.assertEqual(len(list(dispatcher.pending.glob("*.json"))), 0)
            self.assertEqual(len(list(dispatcher.sent.glob("*.json"))), 1)

    def test_pending_queue_enters_dead_letter_at_bounded_limit(self) -> None:
        with tempfile.TemporaryDirectory() as temporary, patch('notifier.MAX_PENDING_FILES', 2):
            root = Path(temporary)
            save_delivery_settings(root / 'settings.json', DeliverySettings(mode='cc-connect'))
            sender = FakeSender(success=False)
            dispatcher = NotificationDispatcher(root, sender=sender)
            for index in range(3):
                dispatcher.emit(replace(self.note(), turn_id=f't-{index}', dedupe_key=f'event-{index}'))
            pending = list(dispatcher.pending.glob('*.json'))
            dead = list(dispatcher.dead_letter.glob('*.json'))
            self.assertEqual(len(pending), 2)
            self.assertEqual(len(dead), 1)
            self.assertEqual(json.loads(dead[0].read_text(encoding='utf-8'))['dead_letter_reason'], 'pending-capacity')
            self.assertTrue(dispatcher.ledger.contains(dead[0].name))
            dispatcher.flush(max_items=10)
            self.assertEqual(len(list(dispatcher.pending.glob('*.json'))), 2)

    def test_dead_letter_is_terminal_for_repeated_emit_and_restart(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            save_delivery_settings(root / 'settings.json', DeliverySettings(mode='cc-connect'))
            dispatcher = NotificationDispatcher(root, sender=FakeSender())
            note = self.note()
            dispatcher.emit(note)
            pending = next(dispatcher.pending.glob('*.json'))
            dispatcher._dead_letter(pending, 'test-terminal')
            dispatcher.emit(note)
            self.assertFalse((dispatcher.pending / pending.name).exists())
            self.assertTrue((dispatcher.dead_letter / pending.name).exists())

            restarted = NotificationDispatcher(root, sender=FakeSender())
            restarted.emit(note)
            self.assertFalse((restarted.pending / pending.name).exists())
            self.assertTrue((restarted.dead_letter / pending.name).exists())

    def test_bound_notification_contains_scoped_reference_token(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            cc_data = root / 'cc-data'
            save_delivery_settings(root / 'settings.json', DeliverySettings(
                mode='cc-connect', project='codex-qq', session='qqbot:user-openid', data_dir=str(cc_data)))
            sender = FakeSender()
            dispatcher = NotificationDispatcher(root, sender=sender)
            dispatcher.emit(self.note())
            item = json.loads(next(dispatcher.pending.glob('*.json')).read_text(encoding='utf-8'))
            match = re.search(r'引用标识：([A-Za-z0-9_-]{12})', item['message'])
            self.assertIsNotNone(match)
            from control_store import ControlStore
            store = ControlStore(cc_data / 'control-state.sqlite')
            self.assertEqual(store.get_reference(
                'codex-qq|qqbot:user-openid|user-openid', match.group(1))['data']['thread_id'], 's')


if __name__ == "__main__":
    unittest.main()
