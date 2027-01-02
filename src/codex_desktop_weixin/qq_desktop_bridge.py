"""CC Connect ACP transport and native Codex queue command.

The controller alone resolves trusted QQ metadata, quoted targets and receipts.
"""

from __future__ import annotations

import json
import tempfile
from contextlib import nullcontext
import os
import re
import shutil
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

PACKAGE_DIR = Path(__file__).resolve().parent
if str(PACKAGE_DIR) not in sys.path:
    sys.path.insert(0, str(PACKAGE_DIR))

from control_router import ControlRouter

THREAD_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{20,100}$")


def valid_thread_id(value: str) -> bool:
    return bool(THREAD_ID_PATTERN.fullmatch(value.strip()))


def _desktop_codex_command(expected_connection: str | None = None) -> list[str] | None:
    """Use the CLI shipped with the verified Desktop process, independent of PATH.

    Explorer may inherit an older npm shim even though the open Desktop uses
    a newer queue contract. Resolve only within its verified bundle; never
    install, update, or run a different CLI after a submission has begun.
    """
    from control_backend import NativeBackend
    from control_contract import bundled_codex_cli
    from desktop_control import DesktopControlError

    try:
        backend = NativeBackend()
        identity, _ = backend.probe()
        if expected_connection is not None and identity != expected_connection:
            return None
        return [str(bundled_codex_cli(backend.process_image or ''))]
    except (DesktopControlError, OSError, ValueError, TimeoutError):
        pass
    return None


def _codex_command(expected_connection: str | None = None) -> list[str] | None:
    if expected_connection is not None:
        return _desktop_codex_command(expected_connection)
    configured = os.environ.get("CODEX_QUEUE_BIN", "").strip()
    if configured:
        resolved = shutil.which(configured) or (configured if Path(configured).is_file() else '')
        return [resolved] if resolved else None
    if os.name == 'nt':
        return _desktop_codex_command()
    for candidate in ("codex.exe", "codex.cmd", "codex"):
        resolved = shutil.which(candidate) or (candidate if Path(candidate).exists() else "")
        if resolved:
            return [resolved]
    return None


def queue_to_desktop(thread_id: str, message: str, *, timeout_seconds: float = 20.0,
                     expected_connection: str | None = None) -> tuple[bool | None, str]:
    if not valid_thread_id(thread_id):
        return False, "线程编号格式不正确。"
    if not message.strip():
        return False, "消息不能为空。"
    try:
        message.encode("utf-8", errors="strict")
    except UnicodeEncodeError:
        return False, "消息包含损坏的字符，未发送；请重新输入原文。"
    command = _codex_command() if expected_connection is None else _codex_command(expected_connection)
    if command is None:
        return False, "未能核对当前 Codex 连接和配套队列程序。请重新检查连接。"
    # The equals form keeps a reply beginning with a dash inside the value.
    command.extend(["queue", "--thread", thread_id, "--message=" + message])
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        result = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
            creationflags=flags,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return None, "codex queue 命令超时"
    except OSError as error:
        return False, f"启动 codex queue 失败：{type(error).__name__}。"
    if result.returncode != 0:
        # Failure after process startup can follow native admission. CLI error
        # bodies may also contain the user's prompt or local installation paths.
        return None, f"Codex 队列命令退出码为 {result.returncode}"
    # Keep the exact native acknowledgement. A zero exit code alone says
    # nothing about whether the queued message has begun model execution.
    return True, (result.stdout or '').strip()[:4096]


class BridgeServer:
    def __init__(self, *, controller: ControlRouter) -> None:
        self.controller = controller
        self.session_id = f"qq-desktop-{uuid.uuid4().hex}"

    @staticmethod
    def _response(request_id: Any, result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    @staticmethod
    def _error(request_id: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}

    def handle_rpc(self, request: dict[str, Any]) -> list[dict[str, Any]]:
        method = request.get("method")
        request_id = request.get("id")
        params = request.get("params")
        if not isinstance(method, str):
            return []
        if method == "initialize":
            return [
                self._response(
                    request_id,
                    {
                        "protocolVersion": 1,
                        "agentCapabilities": {"loadSession": False},
                        "agentInfo": {
                            "name": "codex-desktop-qq-bridge",
                            "version": "0.2.0",
                        },
                    },
                )
            ]
        if method == "session/new":
            return [self._response(request_id, {"sessionId": self.session_id})]
        if method == "session/load":
            return [self._error(request_id, -32601, "session/load is not supported")]
        if method == "session/set_mode":
            return [self._response(request_id, {})]
        if method == "session/cancel":
            return [self._response(request_id, {})]
        if method == "session/prompt":
            reply = self.controller.handle(params)
            return [
                {
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": self.session_id,
                        "update": {
                            "sessionUpdate": "agent_message_chunk",
                            "content": {"type": "text", "text": reply},
                        },
                    },
                },
                self._response(request_id, {"stopReason": "end_turn"}),
            ]
        if request_id is None:
            return []
        return [self._error(request_id, -32601, f"method not implemented: {method}")]

    def run(self) -> int:
        for raw_line in sys.stdin:
            try:
                request = json.loads(raw_line)
            except json.JSONDecodeError:
                continue
            if not isinstance(request, dict):
                continue
            # A resident ACP process may be idle for hours. Only mark a live
            # request, through the final reply flush. Windows removes the
            # temporary file when the handle closes, including on process exit.
            busy = nullcontext()
            if request.get("method") == "session/prompt":
                from runtime_io import default_data_dir
                state = default_data_dir() / "state"
                state.mkdir(parents=True, exist_ok=True)
                busy = tempfile.NamedTemporaryFile(dir=state, prefix="qq-receive-", suffix=".busy")
            with busy:
                for response in self.handle_rpc(request):
                    sys.stdout.write(json.dumps(response, ensure_ascii=False, separators=(",", ":")) + "\n")
                    sys.stdout.flush()
        return 0


def _configure_protocol_stdio() -> None:
    # ACP 管道传递 UTF-8。Windows 的默认 GBK 不能用来读写该协议；
    # 这里直接设置流编码，避免只在某个启动终端设置环境变量后才工作。
    sys.stdin.reconfigure(encoding="utf-8", errors="strict")
    sys.stdout.reconfigure(encoding="utf-8", errors="strict", newline="\n", line_buffering=True)
    sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")


def main() -> int:
    _configure_protocol_stdio()
    return BridgeServer(controller=ControlRouter.runtime(queue_to_desktop)).run()


if __name__ == "__main__":
    raise SystemExit(main())
