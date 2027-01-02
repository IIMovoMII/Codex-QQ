from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE_DIR = Path(__file__).resolve().parents[1] / "src" / "codex_desktop_weixin"
sys.path.insert(0, str(PACKAGE_DIR))

from qq_desktop_bridge import BridgeServer, queue_to_desktop, valid_thread_id


THREAD = "00000000-0000-7000-8000-000000000002"


class QQDesktopBridgeTests(unittest.TestCase):
    def test_windows_queue_uses_current_desktop_bundle_not_explorer_npm_shim(self):
        from qq_desktop_bridge import _codex_command
        with tempfile.TemporaryDirectory() as temporary:
            bundle = Path(temporary).resolve() / 'resources' / 'app.asar'
            bundle.parent.mkdir()
            bundle.write_bytes(b'bundle')
            executable = bundle.with_name('codex.exe')
            executable.write_bytes(b'current-bundled-cli')
            with patch('qq_desktop_bridge.os', SimpleNamespace(name='nt', environ={})), \
                 patch('control_backend.NativeBackend') as backend_type, \
                 patch('control_contract._bundle_path', return_value=bundle) as verified_bundle, \
                 patch('qq_desktop_bridge.shutil.which', return_value='old-npm/codex.cmd') as old_path:
                backend_type.return_value.process_image = 'current-verified-desktop'
                backend_type.return_value.probe.return_value = ('current-owner', 0)
                self.assertEqual(_codex_command(), [str(executable)])
                backend_type.return_value.probe.assert_called_once_with()
                verified_bundle.assert_called_once_with('current-verified-desktop')
                old_path.assert_not_called()

    def test_missing_desktop_queue_program_never_falls_back_to_unrelated_cli(self):
        from desktop_control import DesktopControlError
        from qq_desktop_bridge import _codex_command
        with patch('qq_desktop_bridge.os', SimpleNamespace(name='nt', environ={})), \
             patch('control_backend.NativeBackend') as backend_type, \
             patch('qq_desktop_bridge.shutil.which') as old_path:
            backend_type.return_value.probe.side_effect = DesktopControlError('no-owner')
            self.assertIsNone(_codex_command())
            old_path.assert_not_called()

    def test_explicit_queue_override_is_strict_and_not_silently_replaced(self):
        from qq_desktop_bridge import _codex_command
        with patch('qq_desktop_bridge.os', SimpleNamespace(
                name='nt', environ={'CODEX_QUEUE_BIN': 'configured-cli'})), \
             patch('qq_desktop_bridge.shutil.which', return_value='configured-path'), \
             patch('qq_desktop_bridge._desktop_codex_command') as native:
            self.assertEqual(_codex_command(), ['configured-path'])
            native.assert_not_called()

    def test_thread_id_validation_rejects_arguments(self) -> None:
        self.assertTrue(valid_thread_id(THREAD))
        self.assertFalse(valid_thread_id("../../secret"))
        self.assertFalse(valid_thread_id("short"))

    def test_acp_requires_gateway_metadata_even_when_prompt_looks_like_a_quote(self):
        from control_router import ControlRouter
        from control_store import ControlStore
        from unittest.mock import Mock

        with tempfile.TemporaryDirectory() as directory:
            backend = Mock()
            server = BridgeServer(controller=ControlRouter(
                ControlStore(Path(directory) / "control.sqlite"), Mock(), backend, Mock()))
            update, result = server.handle_rpc({
                "jsonrpc": "2.0", "id": 4, "method": "session/prompt",
                "params": {"prompt": [{"type": "text", "text": f"[引用消息]\n对话编号：{THREAD}\n\n继续"}]},
            })
            self.assertEqual(update["method"], "session/update")
            self.assertIn("缺少可信", update["params"]["update"]["content"]["text"])
            self.assertEqual(result["result"]["stopReason"], "end_turn")
            backend.probe.assert_not_called()

    def test_invalid_unicode_is_rejected_before_launching_codex(self) -> None:
        with patch("qq_desktop_bridge.subprocess.run") as launch:
            ok, detail = queue_to_desktop(THREAD, "继续\udced")
        self.assertFalse(ok)
        self.assertIn("损坏", detail)
        launch.assert_not_called()

    def test_queue_acknowledgement_is_preserved_without_claiming_started(self) -> None:
        queue_id = '00000000-0000-7000-8000-000000000004'
        ack = f'Queued message {queue_id} for thread {THREAD}.\n'
        with patch('qq_desktop_bridge._codex_command', return_value=['codex.exe']), \
             patch('qq_desktop_bridge.subprocess.run', return_value=subprocess.CompletedProcess(
                 ['codex.exe'], 0, ack, '')):
            ok, detail = queue_to_desktop(THREAD, '你好😀')
        self.assertTrue(ok)
        self.assertEqual(detail, ack.strip())

    def test_queue_timeout_is_unknown_and_never_reported_as_not_sent(self) -> None:
        with patch('qq_desktop_bridge._codex_command', return_value=['codex.exe']), \
             patch('qq_desktop_bridge.subprocess.run', side_effect=subprocess.TimeoutExpired('codex', 1)):
            ok, detail = queue_to_desktop(THREAD, '稍后处理', timeout_seconds=1)
        self.assertIsNone(ok)
        self.assertIn('命令超时', detail)


class BridgeProcessEncodingTests(unittest.TestCase):
    def test_direct_acp_entry_works_in_isolated_python_from_an_unrelated_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            result = subprocess.run(
                [sys.executable, '-I', '-B', '-X', 'utf8', str(PACKAGE_DIR/'qq_desktop_bridge.py')],
                input=b'{"jsonrpc":"2.0","id":"entry-probe","method":"initialize","params":{}}\n',
                cwd=temporary, env={**os.environ, 'CC_DATA_DIR': str(Path(temporary)/'qq')},
                capture_output=True, timeout=10,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))
            reply = json.loads(result.stdout)
            self.assertEqual(reply['id'], 'entry-probe')
            self.assertEqual(reply['result']['agentInfo']['name'], 'codex-desktop-qq-bridge')

    def run_bridge(self, prompts: list[str], *, expected_message: str | None = None) -> list[dict]:
        """用真实冷启动管道验收编码，不依赖测试进程的 UTF-8 设置。"""
        bridge = PACKAGE_DIR / "qq_desktop_bridge.py"
        bootstrap_setup = (
            "import runpy,sys,os; from pathlib import Path; sys.path.insert(0,str(Path(sys.argv[1]).parent)); "
            "sys.path.insert(0,str(Path(sys.argv[1]).parents[2]/'tests')); "
            "from test_control_router import FakeCatalog,FakeBackend; "
            "from control_router import ControlRouter; from control_store import ControlStore; "
            "ControlRouter.runtime=classmethod(lambda cls,queue:cls(ControlStore(Path(os.environ['CC_DATA_DIR'])/'control.sqlite'),FakeCatalog(),FakeBackend(),queue)); "
            "m=runpy.run_path(sys.argv[1],run_name='bridge_encoding_test'); "
        )
        command = [sys.executable, "-c", bootstrap_setup + "sys.exit(m['main']())", str(bridge)]
        if expected_message is not None:
            # 替身只检查子进程收到的参数，禁止向真实 Codex 对话写入。
            probe = (
                "import json,sys; "
                "expected=json.loads(sys.argv[1]); "
                "actual=next(arg.split('=',1)[1] for arg in sys.argv[2:] if arg.startswith('--message=')); "
                "actual.encode('utf-8',errors='strict'); "
                "thread=sys.argv[sys.argv.index('--thread')+1]; "
                "print('Queued message 00000000-0000-4000-8000-000000000009 for thread '+thread+'.'); "
                "sys.exit(0 if actual==expected else 2)"
            )
            bootstrap = bootstrap_setup + (
                "m['queue_to_desktop'].__globals__['_codex_command']="
                "lambda:[sys.executable,'-X','utf8','-c',sys.argv[2],sys.argv[3]]; "
                "sys.exit(m['main']())"
            )
            command = [
                sys.executable, "-c", bootstrap, str(bridge), probe,
                json.dumps(expected_message, ensure_ascii=True),
            ]
        requests = [
            {"jsonrpc": "2.0", "id": index, "method": "session/prompt",
             "params": {"prompt": [{"type": "text", "text": text}]}}
            for index, text in enumerate(prompts, 1)
        ]
        import re
        import time
        for request, original in zip(requests, prompts):
            quote, text = "", original
            if original.startswith("[引用消息]"):
                match = re.search(r"对话编号：[A-Za-z0-9_-]{20,100}", original)
                quote, text = original[len("[引用消息]\n"):match.end()], original[match.end():].strip()
            request["params"]["_meta"] = {"cc_connect": {"version": 1, "platform": "qqbot", "session_key": "qqbot:encoding-test", "user_id": "encoding-test", "message_id": str(request["id"]), "sent_at_ms": time.time()*1000, "connection_ready_at_ms": 1000, "text": text, "quoted_text": quote}}
        data = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in requests).encode("utf-8")
        with tempfile.TemporaryDirectory() as directory:
            env = os.environ.copy()
            env.update({
                "PYTHONUTF8": "0", "PYTHONIOENCODING": "gbk",
                "CC_SESSION_KEY": "qqbot:encoding-test", "CC_DATA_DIR": directory,
            })
            # The gateway receives the QQ event before lazily starting its ACP
            # child. Preserve that original timestamp through the cold start.
            process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, env=env)
            try:
                output, error = process.communicate(data, timeout=15)
                returncode = process.returncode
            except BaseException:
                process.kill()
                process.wait(timeout=5)
                raise
        self.assertEqual(returncode, 0, error.decode("utf-8", errors="replace"))
        messages = [json.loads(line) for line in output.decode("utf-8", errors="strict").splitlines()]
        return [message for message in messages if message.get("id") != 0]

    def test_entrypoint_reads_chinese_quote_and_replies_in_utf8(self) -> None:
        responses = self.run_bridge([f"[引用消息]\n【中文提醒😀】\n对话编号：{THREAD}"])
        reply = responses[0]["params"]["update"]["content"]["text"]
        self.assertIn("已识别引用的 Codex 对话", reply)
        self.assertIn(THREAD[-6:], reply)

    def test_chinese_multiline_and_emoji_reach_queue_unchanged_after_cold_start(self) -> None:
        message = "做得好\n请继续，不要停止 😀"
        responses = self.run_bridge([f"/use {THREAD}", f"[引用消息]\n【已选定】\n对话编号：{THREAD}\n\n{message}"], expected_message=message)
        reply = responses[2]["params"]["update"]["content"]["text"]
        self.assertIn("已提交给 Codex", reply)

    def test_quote_routes_only_new_chinese_reply_after_cold_start(self) -> None:
        message = "做得好，继续。"
        responses = self.run_bridge(
            [f"[引用消息]\n【完成提醒】\n对话编号：{THREAD}\n\n{message}"],
            expected_message=message,
        )
        self.assertIn("已提交", responses[0]["params"]["update"]["content"]["text"])


if __name__ == "__main__":
    unittest.main()
