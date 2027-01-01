"""Deterministic QQ commands, stable references and bounded native dispatch."""

from __future__ import annotations

import json
import inspect
import math
import os
import re
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from control_backend import NativeBackend
from control_catalog import LocalCatalog
from control_store import ControlStore
from desktop_control import DesktopControlError, public_error_code
from mobile_copy import help_text


REFERENCE = re.compile(r"^引用标识：([A-Za-z0-9_-]{12})$", re.MULTILINE)
THREAD = re.compile(r"^对话编号：[A-Za-z0-9_-]{20,100}$", re.MULTILINE)
ASYNC_NOTICE = re.compile(r'^异步问题对话：([A-Za-z0-9_-]{20,100})\r?\n提问编号：([A-Za-z0-9_-]{1,160})$', re.MULTILINE)
OFFLINE = "Codex 未启动或当前无法连接。这条指令已作废，不会在恢复后自动执行。请恢复连接后重新发送。"
NEEDS_QUOTE = "这条消息没有引用目标对话，未执行。请引用选定对话的回执或任务提醒，再发送指令；也可先发送“对话”查看列表。"


class _UnavailableControlStore:
    """Fail-closed adapter used when the local schema cannot be opened."""
    def prune(self) -> None:
        return

    def __getattr__(self, _name: str) -> Any:
        def unavailable(*_args: Any, **_kwargs: Any) -> Any:
            raise OSError('control-state-unavailable')
        return unavailable


class ControlRouter:
    def __init__(self, store: ControlStore, catalog: Any, backend: Any,
                 queue_func: Callable[[str, str], tuple[bool | None, str]],
                 availability_check: Callable[[], bool] | None = None) -> None:
        self.store, self.catalog, self.backend = store, catalog, backend
        self.queue_func = queue_func
        self.availability_check = availability_check
        self._bridge_scopes: set[str] = set()
        self.state_unavailable = isinstance(store, _UnavailableControlStore)
        self._last_prune = time.monotonic()
        try:
            self.store.prune()
        except (OSError, sqlite3.Error, ValueError, TypeError):
            self.store = _UnavailableControlStore()
            self.state_unavailable = True

    @classmethod
    def runtime(cls, queue_func: Callable[[str, str], tuple[bool | None, str]]) -> ControlRouter:
        data = Path(os.environ.get("CC_DATA_DIR") or Path(os.environ.get("LOCALAPPDATA", "")) / "CodexCC")
        codex = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        from runtime_io import default_data_dir
        root = default_data_dir()
        def available() -> bool:
            from runtime_mode import runtime_mode
            from launcher import read_monitor_pid
            mode = runtime_mode(root)
            return mode == 'desktop' or mode == 'independent' and read_monitor_pid(root, require_ready=True) is not None
        catalog = LocalCatalog(codex)
        try:
            store: Any = ControlStore(data / "control-state.sqlite", legacy_routes=data / "qq-desktop-routes.json")
            check = available
        except (OSError, ValueError, sqlite3.Error, json.JSONDecodeError, TypeError):
            # Keep the ACP process alive and return a visible fail-closed reply;
            # never replace a corrupt state file or silently rebuild routes.
            store = _UnavailableControlStore()
            check = lambda: False
        return cls(store, catalog, NativeBackend(catalog=catalog), queue_func, availability_check=check)

    def handle(self, params: Any) -> str:
        if time.monotonic() - self._last_prune >= 3600:
            try:
                self.store.prune()
                self._last_prune = time.monotonic()
            except (OSError, sqlite3.Error, ValueError, TypeError):
                return '未执行指令：本机 control-state.sqlite 的过期记录清理失败；没有改写或重建数据库。请检查磁盘可用空间和助手日志后重试。'
        if self.state_unavailable:
            return '未执行任何操作：本机 control-state.sqlite 无法打开或版本不受支持；原数据库和迁移文件已保留，没有重建。请检查助手日志中的 control-state-unavailable / schema 错误。'
        if self.availability_check is not None:
            try:
                if not self.availability_check():
                    return 'QQ 助手未就绪或已退出，这条指令已作废，不会补执行。请在电脑开启应用后重新发送。'
            except (OSError, ValueError) as error:
                return f'未执行指令：读取 QQ 助手 READY/PID 状态失败（{type(error).__name__}）。本次事件已作废，不会补执行；请检查托盘助手后重新发送。'
        envelope = params.get("_meta") if isinstance(params, dict) else None
        meta = envelope.get("cc_connect") if isinstance(envelope, dict) else None
        expected = os.environ.get("CC_SESSION_KEY", "")
        if not isinstance(meta, dict) or meta.get("version") != 1 or meta.get("platform") != "qqbot" or meta.get("session_key") != expected or not expected:
            return "入站消息缺少可信的原始身份和时间，未执行。需要启用配套的 CC Connect 元信息转发。"
        if not isinstance(meta.get("text"), str) or not isinstance(meta.get("user_id"), str) or not meta["user_id"]:
            return "入站身份或正文不完整，未执行。"
        if meta.get("quoted_text") is not None and not isinstance(meta["quoted_text"], str):
            return "引用信息格式不完整，未执行。请重新引用目标消息。"
        try:
            meta['text'].encode('utf-8', errors='strict')
            (meta.get('quoted_text') or '').encode('utf-8', errors='strict')
        except UnicodeEncodeError:
            return '消息包含损坏字符，未执行。请重新发送原文。'
        if len(meta['text']) > 4000 or len(meta.get('quoted_text') or '') > 16000:
            return '正文或引用过长，未执行。正文最多 4,000 字，请重新选择简短卡片。'
        message_id = meta.get("message_id")
        if not isinstance(message_id, str) or not 1 <= len(message_id) <= 240:
            return "入站消息缺少原始编号，未执行。"
        scope = f"{os.environ.get('CC_PROJECT','default')}|{expected}|{meta['user_id']}"
        try:
            sent_at = float(meta["sent_at_ms"]) / 1000
            gateway_ready = float(meta["connection_ready_at_ms"]) / 1000
            if not math.isfinite(sent_at) or not math.isfinite(gateway_ready) or gateway_ready <= 0 or sent_at <= 0 or sent_at > time.time() + 2:
                raise ValueError("invalid-event-time")
        except (KeyError, TypeError, ValueError):
            return "未执行：CC Connect 元信息中的 sent_at_ms 或 connection_ready_at_ms 缺失/不是有效时间。该 QQ 事件已作废；请发送一条新消息。"
        # The gateway starts/recreates its ACP child only after receiving a
        # message. Python startup is therefore not an offline boundary: using
        # it would reject every first message. Use the actual QQ READY epoch;
        # Desktop identity/readiness and event receipts remain separate checks.
        if scope not in self._bridge_scopes:
            try:
                self.store.begin_bridge_session(scope, now=gateway_ready)
            except (OSError, sqlite3.Error) as error:
                return f'未执行：写入 QQ 网关 READY 边界失败（{type(error).__name__}）；没有清空或重建控制数据库。请检查本机磁盘和助手日志。'
            self._bridge_scopes.add(scope)
        try:
            duplicate = self.store.begin(scope, message_id, sent_at)
        except (OSError, sqlite3.Error) as error:
            return f'未执行：保存入站消息去重记录失败（{type(error).__name__}）；没有清空或重建控制数据库。请检查本机磁盘和助手日志。'
        if duplicate is not None:
            return duplicate
        outcome = "confirmed"
        probed = False
        dispatching = False
        try:
            identity, started_at = self.backend.probe()
            probed = True
            since = self.store.ready(identity, True, now=started_at, scope=scope)
            if sent_at < max(since, gateway_ready):
                outcome, reply = "rejected", "这条消息来自离线或重连前，已作废。恢复后请重新发送；旧对话卡片仍可引用。"
            else:
                meta = {**meta, '_desktop_identity': identity}
                dispatching = True
                reply, outcome = self._dispatch(scope, meta)
        except (OSError, TimeoutError) as error:
            self.store.offline(scope)
            outcome, reply = (('unknown', f'处理这条 QQ 指令时 Desktop IPC 超时/断开（{public_error_code(error)}）；原生请求可能已到达，助手不会重放该事件。请在目标对话核对后再发新的操作。')
                              if dispatching else ('rejected', f'未调用 Desktop 控制接口：连接探测失败（{public_error_code(error)}）。该指令已作废，不会在恢复后补执行；恢复 Codex 连接后重新发送。'))
        except Exception as error:
            # A dispatched mutation can have succeeded. Never transform an exception
            # into an instruction replay. Keep the exception type, not its body.
            if isinstance(error, DesktopControlError):
                # An unloaded conversation or an unsupported method is not a
                # global disconnect. Other owner windows remain usable.
                if not probed or str(error) == "connection-closed":
                    self.store.offline(scope)
                if 'contract' in str(error) or 'installation-mismatch' in str(error):
                    outcome, reply = 'rejected', '这项操作的原生接口格式已变化，未执行；其他兼容功能和通知继续可用。请更新 QQ 助手的接口适配；不需要固定 Codex 安装版本。'
                elif str(error).startswith('desktop-capability-source-'):
                    outcome, reply = 'rejected', '未执行：从当前 Desktop 进程的 resources/app.asar 中没有读到受支持的 IPC 方法版本表（desktop-capability-source-unavailable）。没有调用写入接口；请检查 Desktop 更新是否完整及助手适配。'
                elif str(error).startswith('native-app-tools-'):
                    code = str(error)
                    detail = {
                        'native-app-tools-endpoint-unavailable': '没有找到属于当前 Desktop 进程且能返回 tools/list 的本机管道',
                        'native-app-tools-read-unavailable': 'read_thread 没有返回成功结果',
                        'native-app-tools-desktop-identity-mismatch': '本机工具服务的进程身份与当前 Desktop 不一致',
                        'native-app-tools-invalid-catalog': 'tools/list 返回的工具目录格式无效',
                        'native-app-tools-ambiguous-catalog': 'tools/list 有重复或无效的工具名',
                        'native-app-tools-invalid-response': '工具 RPC 没有返回匹配请求 ID 的有效结果',
                        'native-app-tools-rpc-error': '工具 RPC 返回 error 而非结果',
                        'native-app-tools-invalid-content': '工具结果不是单条有效 JSON 对象',
                    }.get(code, '本机工具服务预检失败')
                    outcome, reply = 'rejected', f'未执行新操作：{detail}（{code}）。请运行助手 doctor 检查 Desktop/桥接连接；没有通过其他路径重发。'
                elif str(error).startswith('no-client-found') or str(error) in ('owner-mismatch', 'owner-changed-before-dispatch'):
                    outcome, reply = 'rejected', '无法连接该对话的当前窗口：聊天记录存在，但没有可响应的窗口所有者（未载入、切换窗口或正在重连）。请在电脑点开这个对话后重发；本条不会以后补执行。'
                elif str(error) == 'native-thread-target-unverified':
                    outcome, reply = '本机 Codex 无法核对引用中的对话。请发送“对话”选择本机目标。'
                elif str(error) == 'request-version-mismatch':
                    outcome, reply = 'rejected', '该操作的原生接口版本不匹配；不是聊天记录丢失，也不能靠换对话解决。未执行，请更新桥接适配。'
                elif str(error) in ('frame-too-large', 'frame-too-large-unrecoverable',
                                    'bounded-snapshot-unavailable', 'snapshot-incomplete'):
                    outcome, reply = ('rejected',
                                      'Desktop follower 完整状态帧超过 8 MiB，且没有返回可用的 read_thread 最近轮次摘要；'
                                      '本次指令未发送、未排队、未修改权限，也未调用压缩/分支/答复接口。检查目标对话是否仍由本机 Desktop 提供，再查助手日志中的读取错误码。')
                elif str(error).startswith('bounded-snapshot-'):
                    code = str(error).removeprefix('bounded-snapshot-')
                    messages = {
                        'read-failed': 'read_thread 没有返回成功结果',
                        'thread-identity-mismatch': 'read_thread 返回的 thread ID/host/kind 与引用目标不一致',
                        'turn-page-invalid': '最近轮次分页结构不符合接口声明',
                        'turn-status-unavailable': '最近轮次没有受支持的终态/运行态字段',
                        'thread-status-unavailable': 'Desktop 未返回 idle/active 状态或 activeFlags 非空',
                        'status-conflict': 'thread 状态与最近轮次状态互相矛盾',
                        'working-directory-unavailable': '原生摘要没有返回该对话的工作目录',
                    }
                    outcome, reply = ('rejected', f'未执行：Desktop 完整状态帧超过 8 MiB，且 read_thread 摘要{messages.get(code, "校验失败（" + code + ")")}；本次没有发送消息或修改设置。恢复后重新读取目标对话。')
                else:
                    code = str(error)
                    safe_code = code if re.fullmatch(r'[A-Za-z0-9._:-]{1,100}', code) else type(error).__name__
                    operation = self._operation_label(meta.get('text', ''))
                    if dispatching:
                        outcome, reply = ('unknown', f'处理“{operation}”时 Desktop/本机返回错误码 {safe_code}；原生请求可能已到达。'
                                          '本条事件不会重放。请检查目标对话实际状态，再决定是否发起新操作。')
                    else:
                        outcome, reply = ('rejected', f'未执行“{operation}”：Desktop 原生预检失败，错误码 {safe_code}。'
                                          '没有进入写操作；请按错误码修复连接/接口后重试。')
            else:
                operation = self._operation_label(meta.get('text', ''))
                if dispatching:
                    outcome, reply = ('unknown', f'处理“{operation}”时发生本机错误 {public_error_code(error)}；原生请求是否到达无法确认。'
                                      '本事件不会重放。写操作先检查目标对话的实际状态，再决定是否发起新操作。')
                else:
                    outcome, reply = ('rejected', f'“{operation}”未进入 Desktop 操作阶段；本机预检失败（{public_error_code(error)}）。'
                                      '没有发送或修改设置，请查看助手日志后重试。')
        try:
            self.store.finish(scope, message_id, outcome, reply)
        except (OSError, sqlite3.Error):
            return reply + '\n本地处理回执未能保存；原指令不会自动重发，请重新查询状态。'
        return reply

    def _card(self, scope: str, kind: str, data: Any, body: str, *, ttl: float | None = None) -> str:
        if kind == 'thread' and isinstance(data, dict) and isinstance(data.get('thread_id'), str):
            # Thread cards are durable navigation handles. The actual action
            # always probes the current Desktop generation before dispatch.
            data = {'thread_id': data['thread_id']}
        token = self.store.reference(scope, kind, data, ttl=ttl)
        footer = ""
        if kind == "thread":
            footer = f"\n\n对话编号：{data['thread_id']}"
        footer += f"\n引用标识：{token}"
        return body[:2000 - len(footer)] + footer

    @staticmethod
    def _operation_label(text: str) -> str:
        command = text.strip().split(maxsplit=1)[0] if isinstance(text, str) and text.strip() else '指令'
        return {'继续': '发送新一轮', '发送': '发送新一轮', '/send': '发送新一轮',
                '引导': '引导当前任务', '暂停': '暂停当前任务', '停止': '暂停当前任务',
                '待办': '查看或回答待办', '审批': '查看或回答待办', '问题': '查看异步问题',
                '权限': '读取或修改权限', '压缩上下文': '压缩上下文', '压缩状态': '查询压缩状态',
                '分支': '创建分支', '确认分支': '创建分支', '改名': '修改对话标题',
                '删除': '删除队列条目', '队列': '读取待发送队列', '设置': '读取对话设置',
                '模型': '读取或修改模型', '思考档位': '读取或修改思考档位'}.get(command, command[:24])

    def _backend_call(self, name: str, *args: Any, connection: str | None = None) -> Any:
        method = getattr(self.backend, name)
        parameters = {}
        try:
            parameters = inspect.signature(method).parameters
            supports_connection = ('connection' in parameters or 'expected_connection' in parameters
                                   or any(p.kind is inspect.Parameter.VAR_POSITIONAL
                                          for p in parameters.values()))
        except (TypeError, ValueError):
            supports_connection = True
        if connection is not None and supports_connection:
            if 'expected_connection' in parameters and 'connection' not in parameters:
                return method(*args, expected_connection=connection)
            return method(*args, connection)
        return method(*args)

    def _thread_card(self, scope: str, row: dict, status: str = '', connection: str | None = None) -> str:
        data = {"thread_id": row["id"]}
        if connection:
            data["connection"] = connection
        return self._card(scope, "thread", data,
                          f"💬 已选定 {self.catalog.label(row)}\n\n引用本条，说说接下来要做什么。\n这条回执以后也能用；每次操作都请引用目标。" +
                          (f"\n窗口状态：{status}" if status else ''))

    @staticmethod
    def _reference_thread_row(thread_id: str) -> dict[str, Any]:
        """Minimal display metadata for a durable reference absent from the catalog.

        A thread token is already scoped and was created by this router.  The
        catalog is a display/index view and may lag Desktop's native history;
        it must not replace the explicit thread identity with a guessed one.
        Native owner/open checks remain authoritative before any operation.
        """
        return {
            'id': thread_id,
            'name': '原对话',
            'project_unknown': True,
            'project_id': None,
            'project_name': None,
            'cwd': None,
            'model': None,
            'reasoning_effort': None,
            'approval_mode': None,
            'sandbox_policy': '{}',
            'source': 'reference',
            'agent_role': None,
        }

    def _ensure_thread_loaded(self, row: dict, connection: str) -> tuple[str, str]:
        """Ensure the exact referenced thread has a native owner.

        The selection command may show a selection card while it opens a
        thread. A quoted task already has its target, so callers must receive
        only a load status and must never be turned into a new selection
        interaction.
        """
        thread_id = row['id']
        try:
            self._backend_call('ensure_owner', thread_id, connection=connection)
            return '已连接。', 'confirmed'
        except (OSError, TimeoutError, DesktopControlError) as owner_error:
            owner_detail = f'{type(owner_error).__name__}/{str(owner_error)[:80]}'
        result = self.backend.open_thread(thread_id, connection, str(uuid.uuid4()))
        if result['state'] != 'confirmed':
            return str(result.get('reply') or f'未打开对话：当前窗口 owner 检查失败（{owner_detail}），Desktop navigate_to_codex_page 未确认。没有发送任务。'), result['state']
        deadline = time.monotonic() + 3.0
        while True:
            try:
                self._backend_call('ensure_owner', thread_id, connection=connection)
                return '已打开并连接。', 'confirmed'
            except (OSError, TimeoutError, DesktopControlError):
                if time.monotonic() >= deadline:
                    return (f'已调用 Desktop navigate_to_codex_page 打开 thread={thread_id}，但 3 秒内 owner 检查仍失败。'
                            '没有发送任务；可引用本条重新检查连接，不会自动再次打开或发送。', 'unknown')
                time.sleep(0.1)

    def _selected_thread_card(self, scope: str, row: dict, connection: str) -> tuple[str, str]:
        """Only an explicit selection opens an unloaded chat; lists stay read-only."""
        status, state = self._ensure_thread_loaded(row, connection)
        return self._thread_card(scope, row, status, connection), state

    def _thread_route_failure(self, scope: str, row: dict, detail: str,
                              connection: str) -> str:
        """Return a retryable failure receipt without pretending to select."""
        detail = detail.strip() or '原生对话无法载入，未发送。'
        return self._card(
            scope,
            'thread',
            {'thread_id': row['id'], 'connection': connection},
            f"{self.catalog.label(row)}\n\n{detail}\n\n未发送；引用本条可按同一对话重试，不会改用其他对话。",
        )

    def _list_card(self, scope: str, kind: str, rows: list[dict], title: str,
                   offset: int = 0, connection: str | None = None) -> str:
        lines, part = [title], []
        for row in rows:
            label = str(row["name"]).replace("\n", " ")[:80] if kind == "projects" else self.catalog.label(row) + " · " + row.get("status", "本次列表未读取到状态")
            line = f"{offset + len(part) + 1}. {label}"
            if sum(len(x) + 1 for x in lines) + len(line) > 1550:
                break
            lines.append(line)
            part.append(row)
        remaining = rows[len(part):]
        lines.extend(["", "引用本条回复序号选择。"])
        if remaining:
            lines.append("引用回复“下一页”继续查看。")
        data = {"entries": part, "remaining": remaining, "offset": offset, "title": title}
        if connection:
            data["connection"] = connection
        return self._card(scope, kind, data, "\n".join(lines), ttl=1800)

    def _resolve_quote(self, scope: str, quote: str, *, allow_private_legacy: bool = False) -> dict | None:
        tokens = REFERENCE.findall(quote)
        if len(tokens) == 1 and quote.rstrip().endswith("引用标识：" + tokens[0]):
            found = self.store.get_reference(scope, tokens[0])
            if found is None:
                raise ValueError("unknown-reference")
            return found
        if tokens:
            raise ValueError("ambiguous-reference")
        async_notices = list(ASYNC_NOTICE.finditer(quote.rstrip()))
        if async_notices:
            if len(async_notices) != 1 or async_notices[0].end() != len(quote.rstrip()):
                raise ValueError('ambiguous-async-notice')
            if not allow_private_legacy:
                raise ValueError('legacy-reference-without-scope')
            match = async_notices[0]
            return {'kind': 'async_notice', 'data': {'thread_id': match[1], 'message_id': match[2]}}
        # Legacy notifications have exactly one complete identity as their footer.
        matches = THREAD.findall(quote)
        if len(matches) == 1 and quote.rstrip().endswith(matches[0]):
            # A plain thread number carries no QQ user/group scope. Keeping
            # it for group traffic would let another authorized identity
            # quote an old reminder and mutate the original user's thread.
            # The only compatibility exception is a verified private session,
            # where the gateway session itself is exactly qqbot:<user_id>.
            # New reminders always include a scoped 引用标识 token.
            if allow_private_legacy:
                return {"kind": "thread", "data": {"thread_id": matches[0].split("：", 1)[1]}}
            raise ValueError("legacy-reference-without-scope")
        if quote:
            raise ValueError("missing-reference")
        return None

    def _canonicalize_reference(self, ref: dict | None) -> dict | None:
        """Repair only a locally proven split-rollout alias in old cards."""
        if not isinstance(ref, dict) or not isinstance(ref.get('data'), dict):
            return ref
        thread_id = ref['data'].get('thread_id')
        if not isinstance(thread_id, str) or not thread_id:
            return ref
        resolver = getattr(self.catalog, 'resolve_thread_id', None)
        if resolver is None:
            return ref
        try:
            canonical = resolver(thread_id)
        except (OSError, sqlite3.Error, ValueError, TypeError, json.JSONDecodeError):
            return ref
        if not isinstance(canonical, str) or not canonical or canonical == thread_id:
            return ref
        return {**ref, 'data': {**ref['data'], 'thread_id': canonical}}

    def _dispatch(self, scope: str, meta: dict) -> tuple[str, str]:
        text = meta["text"].strip()
        quote = meta.get("quoted_text") or ""
        # Help is navigation, not an answer to an operation card. Never feed it
        # into a pending question or a new-task wizard merely due to a quote.
        help_parts = text.split(maxsplit=1)
        if help_parts and help_parts[0].lower() in ('帮助', '/help', '/帮助'):
            return help_text(help_parts[1] if len(help_parts) > 1 else ''), 'confirmed'
        try:
            ref = self._resolve_quote(
                scope,
                quote,
                allow_private_legacy=(meta.get('session_key') == f"qqbot:{meta.get('user_id')}"),
            )
        except ValueError:
            return "引用信息不完整或已过期，请发送“对话”重新选择；不会猜测目标。", "rejected"
        ref = self._canonicalize_reference(ref)
        # A target is valid only for this incoming quotation. Never route an
        # unquoted command using a remembered selection from an earlier message.
        thread_id = ref["data"].get("thread_id") if ref and isinstance(ref["data"], dict) else None
        kind = ref["kind"] if ref else None
        if ref and kind == "setting_options":
            # Model/effort options are mutating cards. Unlike old thread
            # selection notices, they must always carry the current connection
            # generation; otherwise a pre-restart card could change the new
            # window's settings.
            if ref["data"].get("connection") != meta.get("_desktop_identity"):
                return "这张设置卡片来自旧连接，已过期。请重新查看目标对话；不会修改任何设置。", "rejected"
        elif ref and kind in {"thread", "project", "threads", "projects"}:
            # Legacy plain notifications never carried a connection token; keep
            # their read/selection compatibility. Every newly generated card
            # carries one and is rejected after a Desktop restart.
            if (ref["data"].get("connection") is not None
                    and ref["data"].get("connection") != meta.get("_desktop_identity")):
                return "这张卡片来自旧连接，已过期。请重新发送“对话”并选择目标；不会修改任何设置。", "rejected"
        from control_commands import ActionCommands
        from creation_commands import CreationCommands
        actions = ActionCommands(self, scope, meta.get('_desktop_identity', ''))
        creation = CreationCommands(self, scope, meta.get('_desktop_identity', ''))
        if ref:
            result = creation.quoted(ref, text)
            if result is not None:
                return result
            result = actions.quoted(ref, text)
            if result is not None:
                return result
        if kind in ("threads", "projects"):
            offset = ref["data"].get("offset", 0)
            if text == "下一页":
                remaining = ref["data"].get("remaining") or []
                if not remaining:
                    return "这份列表已经没有下一页。", "confirmed"
                return self._list_card(scope, kind, remaining, ref["data"]["title"],
                                       offset + len(ref["data"]["entries"]), meta['_desktop_identity']), "confirmed"
            if not text.isdigit():
                return "请引用这份列表回复序号。需要发送任务时，请引用选定对话的卡片。", "rejected"
            index = int(text) - 1 - offset
            entries = ref["data"]["entries"]
            if not 0 <= index < len(entries):
                return "序号不在这份列表里，请重新选择。", "rejected"
            row = entries[index]
            if kind == "projects":
                return self._card(scope, "project", {"project_id": row["id"], "connection": meta['_desktop_identity']},
                                  f"📁 已选定项目：{row['name']}\n\n引用本条发送“对话”或“搜索 关键词”查看项目对话。"), "confirmed"
            verified = self.catalog.thread(row["id"])
            if not verified:
                return "该对话已不在可控制列表，请重新选择。", "rejected"
            return self._selected_thread_card(scope, verified, meta['_desktop_identity'])
        if kind == "setting_options":
            data = ref["data"]
            if text == "下一页":
                if not data.get("remaining"):
                    return "这份选项已经没有下一页。", "confirmed"
                row = self.catalog.thread(thread_id) or self._reference_thread_row(thread_id)
                return self._setting_options_card(scope, row, data["field"], data["baseline"], data["remaining"], data["source"],
                                                  data.get("offset", 0) + len(data["options"]), meta['_desktop_identity']), "confirmed"
            if text == "取消":
                return "已取消，没有修改设置。", "confirmed"
            parts = text.split()
            options = ref["data"]["options"]
            index = int(parts[0]) - 1 - data.get("offset", 0) if parts and parts[0].isdigit() else -1
            if not 0 <= index < len(options) or len(parts) > 2:
                return "请引用这份选项回复序号；选模型可加档位，例如“2 high”。回复“取消”不修改。", "rejected"
            option = options[index]
            if ref["data"]["field"] == "model":
                changes = {"model": option["model"]}
                if len(parts) == 2:
                    changes["effort"] = parts[1]
            else:
                if len(parts) != 1:
                    return "选择思考档位只需回复序号。", "rejected"
                changes = {"effort": option["effort"]}
            return self._change_model_settings(scope, thread_id, changes, ref["data"]["baseline"], meta['_desktop_identity'])
        if kind not in (None, "thread", "project", "settings"):
            return f"这张{kind}卡不是可回复的确认/选择卡；本条没有执行操作。请引用对应功能消息重新打开有效卡片。", "rejected"
        command, _, arg = text.partition(" ")
        command, arg = command.lower(), arg.strip()
        if command in ("/forget", "/取消", "取消选择"):
            self.store.select(scope, None)
            return "已清除旧版选择记录。每次操作仍需引用目标对话；已有卡片继续有效。", "confirmed"
        if command in ("项目",):
            rows = self.catalog.projects()
            if not rows:
                return "没有可控制的本地项目。可发送“对话”查看无项目对话。", "confirmed"
            return self._list_card(scope, "projects", rows, "项目", connection=meta['_desktop_identity']), "confirmed"
        if command in ("对话", "搜索"):
            if command == "对话" and arg and (not arg.isdigit() or not 1 <= int(arg) <= 50):
                return "数量请选择 1～50，例如“对话 20”。", "rejected"
            if command == "搜索" and not arg:
                return "请提供标题关键词，例如“搜索 登录”。", "rejected"
            count = int(arg) if command == "对话" and arg else 10
            project_id = ref["data"]["project_id"] if kind == "project" else None
            rows = self.catalog.threads(count=count, search=arg if command == "搜索" else "", project_id=project_id)
            if not rows:
                return "本机对话目录中没有匹配项；没有选择或发送到其他对话。检查标题关键词或发送“对话”查看当前索引。", "confirmed"
            budget = time.monotonic() + 5.0
            for r in rows:
                r["status"] = self.backend.status(r["id"]) if time.monotonic() < budget else "本次列表查询达到 5 秒限时，未读取此项运行状态"
            return self._list_card(scope, "threads", rows, "搜索结果" if command == "搜索" else "最近对话",
                                   connection=meta['_desktop_identity']), "confirmed"
        if command in ("/use", "/选择"):
            row = self.catalog.thread(arg)
            if row is None:
                return "未找到可控制的本地对话。发送“对话”按标题选择即可。", "rejected"
            return self._selected_thread_card(scope, row, meta['_desktop_identity'])
        if command == "新建项目":
            return "当前 Desktop 的本机服务没有公布项目创建工具，暂不能从 QQ 登记新项目。已有项目可用于“新建对话”；不会调用隐藏方法或改写项目文件补齐。", "rejected"
        if command == "新建对话":
            if not thread_id or kind not in ('thread', 'settings'):
                return '请引用一个已有对话的回执发送“新建对话 [标题]”，再选择新项目和首条任务。已有对话只作原生调用来源，不会在里面执行新任务。', 'rejected'
            return creation.begin(thread_id, arg)
        if not thread_id:
            return NEEDS_QUOTE, "rejected"
        if command in ('删除', '压缩状态', '确认创建', '确认分支'):
            return '请引用对应的操作或确认卡片，不能用普通对话卡片代替；没有发送新任务。', 'rejected'
        row = self.catalog.thread(thread_id)
        if not row and kind == 'thread':
            # A long-lived thread card remains an exact route even when the
            # read-only catalog has not caught up or no longer lists the row.
            # Try the native load/owner path before allowing the operation;
            # failure is reported by the native boundary, never remapped to a
            # same-title conversation.
            row = self._reference_thread_row(thread_id)
            load_detail, load_state = self._ensure_thread_loaded(row, meta['_desktop_identity'])
            if load_state != 'confirmed':
                return self._thread_route_failure(scope, row, load_detail, meta['_desktop_identity']), load_state
        if not row:
            return "目标对话不存在或不属于可控制的本地对话，请重新选择。", "rejected"
        connection = meta['_desktop_identity']
        app_tools_only = getattr(self.backend, 'app_tools_connection', None) == connection
        if kind == "thread" and not text:
            if app_tools_only:
                return self._selected_thread_card(scope, row, connection)
            return "已识别引用的 Codex 对话。\n" + self._thread_card(scope, row, connection=meta['_desktop_identity']), "confirmed"
        extended = actions.command(thread_id, command, arg)
        if extended is not None:
            return extended
        if command in ("模型", "思考档位"):
            before = self._backend_call('read_settings', thread_id, connection=meta['_desktop_identity'])
            try:
                catalog = self.catalog.models()
            except (OSError, ValueError, KeyError, TypeError) as error:
                return f"未修改设置：读取本地模型/思考档位目录失败（{public_error_code(error)}），没有调用设置更新接口。请在 Desktop 刷新模型列表后重试。", "rejected"
            if arg:
                parts = arg.split()
                if command == "模型" and 1 <= len(parts) <= 2:
                    changes = {"model": parts[0], **({"effort": parts[1]} if len(parts) == 2 else {})}
                elif command == "思考档位" and len(parts) == 1:
                    changes = {"effort": parts[0]}
                else:
                    return "可用“模型 模型名 [档位]”或“思考档位 档位”；不加参数可查看选项。", "rejected"
                return self._change_model_settings(scope, thread_id, changes, before, meta['_desktop_identity'])
            field = "model" if command == "模型" else "effort"
            if field == "model":
                options = catalog["options"]
            else:
                current = next((o for o in catalog["options"] if o["model"] == before["model"]), None)
                if not current:
                    return "当前模型不在已确认的目录中，未提供猜测档位。请在电脑刷新列表。", "rejected"
                options = [{"effort": e} for e in current["efforts"]]
            return self._setting_options_card(scope, row, field, {k: before.get(k) for k in ("model", "effort")}, options,
                                              catalog["source"], connection=meta['_desktop_identity']), "confirmed"
        if command in ("设置", "/current", "/当前"):
            view = self._backend_call('read_settings', thread_id, connection=meta['_desktop_identity'])
            try:
                control = self._backend_call('control_state', thread_id, connection=meta['_desktop_identity'])
            except (OSError, TimeoutError, ValueError, DesktopControlError, AttributeError):
                control = {'snapshot_complete': False, 'permissions_known': False,
                           'permissions': view.get('permissions') or {},
                           'settings': view.get('settings') or {}}
            permission_settings = control.get('settings') or {}
            permissions = control.get('permissions') or {}
            effective = {**permissions, **{k: v for k, v in permission_settings.items()
                                           if k in ('sandboxPolicy', 'approvalPolicy', 'activePermissionProfile', 'approvalsReviewer')}}
            if 'sandboxPolicy' not in effective:
                permission_level = ('read_thread 摘要未提供 sandboxPolicy'
                                    if control.get('snapshot_complete') is False
                                    else 'Desktop 未返回 sandboxPolicy')
            else:
                sandbox = effective.get('sandboxPolicy')
                sandbox_type = sandbox.get('type') if isinstance(sandbox, dict) else None
                permission_level = {"dangerFullAccess": "完全访问", "danger-full-access": "完全访问", "disabled": "完全访问", "workspaceWrite": "工作区写入", "workspace-write": "工作区写入", "readOnly": "只读", "read-only": "只读"}.get(sandbox_type, f'未识别的 sandboxPolicy.type={sandbox_type!r}')
            if 'approvalPolicy' not in effective:
                approval = ('read_thread 摘要未提供 approvalPolicy'
                            if control.get('snapshot_complete') is False
                            else 'Desktop 未返回 approvalPolicy')
            else:
                approval = repr(effective['approvalPolicy'])
            effort = view.get("effort") or "Desktop 未返回 reasoningEffort"
            return self._card(scope, "thread", {"thread_id": thread_id, "connection": meta['_desktop_identity']},
                              f"{self.catalog.label(row)}\n模型：{view.get('model') or 'Desktop 未返回 model'}\n思考档位：{effort}\n权限：{permission_level}\n审批策略：{approval}\n运行状态：{self.backend.status(thread_id)}\n展示的是当前窗口实际返回的字段，缺失字段不会用配置默认值代替。QQ 回复沿用此对话的原生设置。"), "confirmed"
        if command in ("暂停", "停止", "/pause", "/暂停"):
            if arg:
                return "暂停指令不需要附加参数。发送普通文字可用“发送 正文”。", "rejected"
            result = self._backend_call('pause', thread_id, connection=meta['_desktop_identity'])
            reply = result.get('reply')
            if not isinstance(reply, str) or not reply:
                state = result.get('state', 'missing')
                if state == 'unknown':
                    reply = '已调用 Desktop 原生 interrupt-turn，但暂停适配没有返回说明和 interruptedTurnId；是否停止未确认。不会重试，请检查目标对话当前轮次。'
                elif state == 'rejected':
                    reply = 'Desktop 原生 interrupt-turn 在发送前被拒绝；这条暂停没有执行。请查看助手日志中的错误码。'
                else:
                    reply = f'暂停适配返回不支持的状态 {state!r}，没有可用的中断结果说明；请查看助手日志。'
                return reply, state if state in ('unknown', 'rejected') else 'unknown'
            return reply, result['state']
        payload = "继续" if text in ("继续", "/continue", "/继续") else arg if command in ("发送", "/send", "/发送") else text
        if not payload or len(payload) > 4000:
            return "消息不能为空，且最多允许 4,000 个字符。", "rejected"
        try:
            payload.encode("utf-8", errors="strict")
        except UnicodeEncodeError:
            return "消息包含损坏字符，未发送，请重新输入原文。", "rejected"
        if app_tools_only and row.get('source') != 'reference':
            load_detail, load_state = self._ensure_thread_loaded(row, connection)
            if load_state != 'confirmed':
                return self._thread_route_failure(scope, row, load_detail, connection), load_state
        result = self.backend.submit_message(thread_id, payload, connection,
                                             str(uuid.uuid4()), self.queue_func)
        if result['state'] != 'confirmed':
            return result['reply'], result['state']
        if result['mode'] == 'started':
            return self._card(scope, 'thread', {'thread_id': thread_id, 'connection': meta['_desktop_identity']},
                              f"💬 {self.catalog.label(row)}\n\n已进入对话，这条新消息没有排队。\n沿用本对话的模型、思考档位和权限，完成或出错后再提醒你。\n以前的排队消息仍保留。"), 'confirmed'
        if result['mode'] == 'queued':
            if result.get('native') and result.get('entry'):
                entry = result['entry']
                body = (f"{self.catalog.label(row)}\n\n"
                        "⏳ 已加入 Codex Desktop 的可见待发送列表，会在当前任务后按顺序处理。\n"
                        f"队列编号：{entry['id']}\n"
                        "引用本条回复“队列”可查看；回复“删除”移除它，“引导”先移除再把原文交给当前任务。\n"
                        "不会把消息放入看不见的后台队列，也不会自动改成引导。")
                return self._card(scope, 'queued', {'thread_id': thread_id, 'entry': entry,
                                                    'connection': meta['_desktop_identity']}, body, ttl=30 * 86400), 'confirmed'
            from submission_receipts import queue_ack, digest, status_text
            queue_id = queue_ack(result['detail'], thread_id)
            if queue_id:
                receipt = {'thread_id': thread_id, 'queue_id': queue_id,
                           'text_digest': digest(payload), 'client_id': None,
                           'connection': meta['_desktop_identity']}
                observed = self.backend.submission_status(receipt, self.catalog, meta['_desktop_identity'])
                receipt['client_id'] = observed.get('client_id')
                body = f"{self.catalog.label(row)}\n已提交给 Codex。\n队列编号：{queue_id}\n{status_text(observed)}"
                if app_tools_only:
                    body += '\n\n引用本条回复“状态”可查看本条。需要移除时，请在电脑的 Codex 待发送列表操作。'
                    return self._card(scope, 'submission', receipt, body, ttl=30 * 86400), 'confirmed'
                body += '\n\n引用本条回复“状态”查看这一条；回复“删除”仅移除仍在排队的本条消息。'
                body += '\n此发送回执不支持直接转引导；引用“对话”返回的回执发“队列”，可查看并操作仍可核实的原生队列项。'
                return self._card(scope, 'submission', receipt, body, ttl=30 * 86400), 'confirmed'
            return self._card(scope, 'thread', {'thread_id': thread_id, 'connection': meta['_desktop_identity']},
                              f"{self.catalog.label(row)}\nCodex 队列命令返回成功，但没有返回可匹配的队列编号；无法确认这条消息是否入队或开始执行。\n不会重发。请在目标对话检查可见待发送列表和最近消息；确认原消息不存在后再决定是否重发。"), "unknown"
        return (f'Desktop start-turn 已返回，但助手拿到未支持的发送结果 mode={result.get("mode")!r}。'
                '没有改走队列或引导；任务可能已开始，不要重发，请检查目标对话最新轮次。'), 'unknown'

    def _change_model_settings(self, scope: str, thread_id: str, changes: dict,
                               expected: dict, connection: str) -> tuple[str, str]:
        row = self.catalog.thread(thread_id) or self._reference_thread_row(thread_id)
        try:
            catalog = self.catalog.models()
        except (OSError, ValueError, KeyError, TypeError) as error:
            return f"未修改设置：读取本地可选模型/档位目录失败（{public_error_code(error)}）。没有调用设置更新接口；请在 Desktop 刷新模型列表后重试。", "rejected"
        model = changes.get("model", expected.get("model"))
        effort = changes.get("effort", expected.get("effort"))
        option = next((o for o in catalog["options"] if o["model"] == model), None)
        if not option or effort not in option["efforts"]:
            return "模型或档位不在当前目录的可选组合中，未修改；不会自动降档。请重新查看模型/档位选项。", "rejected"
        result = self._backend_call('update_model_settings', thread_id, changes, expected,
                                    connection=connection)
        value = result.get("settings")
        reply = self.catalog.label(row) + "\n" + result["reply"]
        if value:
            reply += f"\n模型：{value.get('model')}\n思考档位：{value.get('effort')}"
        return self._card(scope, "thread", {"thread_id": thread_id, "connection": connection}, reply), result["state"]

    def _setting_options_card(self, scope: str, row: dict, field: str, baseline: dict,
                              options: list[dict], source: str, offset: int = 0,
                              connection: str | None = None) -> str:
        title = "模型" if field == "model" else "思考档位"
        lines = [self.catalog.label(row), f"当前：{baseline['model']} / {baseline['effort']}", f"{title}选项（{source}）"]
        shown = []
        for option in options:
            label = (option["name"].replace("\n", " ")[:80] + " · " + ", ".join(option["efforts"])) if field == "model" else option["effort"]
            line = f"{offset + len(shown) + 1}. {label}"
            if sum(len(x) + 1 for x in lines) + len(line) > 1500:
                break
            lines.append(line)
            shown.append(option)
        if not shown:
            raise ValueError("model-option-too-large")
        remaining = options[len(shown):]
        lines.extend(["", "引用回复序号选择；选模型可附档位，例如“2 high”。", "只影响后续轮次，不自动降档；目录列出不保证服务当前可用。"])
        if remaining:
            lines.append("引用回复“下一页”查看更多。")
        data = {"thread_id": row["id"], "field": field, "options": shown,
                "remaining": remaining, "offset": offset, "source": source,
                "baseline": baseline, "connection": connection}
        return self._card(scope, "setting_options", data, "\n".join(lines), ttl=600)
