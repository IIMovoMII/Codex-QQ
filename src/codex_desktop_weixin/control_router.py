"""Deterministic QQ commands, stable references and bounded native dispatch."""

from __future__ import annotations

import json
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
from control_commands import ActionCommands
from control_context import CommandContext, reference_thread_row
from control_result import CommandResult, confirmed, failure_result, rejected, unknown
from control_store import ControlStore
from creation_commands import CreationCommands
from desktop_control import DesktopControlError, public_error_code
from mobile_copy import help_text


REFERENCE = re.compile(r"^引用标识：([A-Za-z0-9_-]{12})$", re.MULTILINE)
THREAD = re.compile(r"^对话编号：[A-Za-z0-9_-]{20,100}$", re.MULTILINE)
ASYNC_NOTICE = re.compile(r'^异步问题对话：([A-Za-z0-9_-]{20,100})\r?\n提问编号：([A-Za-z0-9_-]{1,160})$', re.MULTILINE)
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
        self._disconnects: dict[str, float] = {}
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
            store: Any = ControlStore(data / "control-state.sqlite")
            check = available
        except (OSError, ValueError, sqlite3.Error, TypeError):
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
            return '未执行任何操作：本机 control-state.sqlite 无法打开或版本不受支持；已保留原数据库，没有重建。请检查助手日志中的 control-state-unavailable / schema 错误。'
        return self._handle_inbound(params)

    def _handle_inbound(self, params: Any) -> str:
        envelope = params.get("_meta") if isinstance(params, dict) else None
        meta = envelope.get("cc_connect") if isinstance(envelope, dict) else None
        expected = os.environ.get("CC_SESSION_KEY", "")
        if not isinstance(meta, dict) or type(meta.get("version")) is not int or meta["version"] != 1 or meta.get("platform") != "qqbot" or meta.get("session_key") != expected or not expected:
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
        try:
            message_id.encode('utf-8')
            meta['user_id'].encode('utf-8')
        except UnicodeEncodeError:
            return '入站消息编号或身份包含损坏字符，未执行。'
        scope = f"{os.environ.get('CC_PROJECT','default')}|{expected}|{meta['user_id']}"
        try:
            if any(isinstance(meta[key], bool) for key in ("sent_at_ms", "connection_ready_at_ms")):
                raise ValueError("invalid-event-time")
            sent_at = float(meta["sent_at_ms"]) / 1000
            gateway_ready = float(meta["connection_ready_at_ms"]) / 1000
            if not math.isfinite(sent_at) or not math.isfinite(gateway_ready) or gateway_ready <= 0 or sent_at <= 0 or sent_at > time.time() + 2:
                raise ValueError("invalid-event-time")
        except (KeyError, TypeError, ValueError, OverflowError):
            return "未执行：CC Connect 元信息中的 sent_at_ms 或 connection_ready_at_ms 缺失/不是有效时间。该 QQ 事件已作废；请发送一条新消息。"
        return self._receive(scope, message_id, sent_at, gateway_ready, meta)

    def _receive(self, scope: str, message_id: str, sent_at: float, gateway_ready: float, meta: dict) -> str:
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
        result = self._process(scope, sent_at, gateway_ready, meta)
        try:
            self.store.finish(scope, message_id, result.state, result.reply)
        except (OSError, sqlite3.Error):
            return result.reply + '\n本地处理回执未能保存。原指令不会自动重发，请重新查询状态。'
        return result.reply

    def _process(self, scope: str, sent_at: float, gateway_ready: float, meta: dict) -> CommandResult:
        # Record trusted message IDs even when the resident is unavailable.
        # A redelivery after restart must see the rejection before any probe.
        if self.availability_check is not None:
            try:
                if not self.availability_check():
                    return rejected('QQ 助手未就绪或已退出，这条指令已作废，不会补执行。请在电脑开启应用后重新发送。')
            except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
                return rejected(f'未执行指令：读取 QQ 助手 READY/PID 状态失败（{type(error).__name__}）。本次事件已作废，不会补执行；请检查托盘助手后重新发送。')
        probed = dispatching = False
        try:
            identity, started_at = self.backend.probe()
            probed = True
            since = self.store.ready(identity, True, now=started_at, scope=scope)
            if sent_at < max(since, gateway_ready, self._disconnects.get(scope, 0)):
                return rejected('这条消息来自离线或重连前，已作废。恢复后请重新发送，旧对话卡片仍可引用。')
            dispatching = True
            ctx = CommandContext(scope, identity, self.store, self.catalog, self.backend)
            result = self._dispatch(ctx, meta)
            if not isinstance(result, CommandResult):
                raise ValueError('invalid-dispatch-result')
            return result
        except Exception as error:
            result = failure_result(error, meta['text'], dispatching=dispatching)
            disconnected = (isinstance(error, OSError) or
                            isinstance(error, DesktopControlError) and (not probed or str(error) == 'connection-closed'))
            if disconnected:
                try:
                    self.store.offline(scope)
                    self._disconnects.pop(scope, None)
                except (OSError, sqlite3.Error):
                    self._disconnects[scope] = time.time()
                    return CommandResult(state=result.state, reply=result.reply + '\n本地连接状态未能保存，请先核对连接。')
            return result

    def _ensure_thread_loaded(self, ctx: CommandContext, row: dict) -> CommandResult:
        """Ensure the exact referenced thread has a native owner.

        The selection command may show a selection card while it opens a
        thread. A quoted task already has its target, so callers must receive
        only a load status and must never be turned into a new selection
        interaction.
        """
        thread_id = row['id']
        try:
            ctx.call('ensure_owner', thread_id)
            return confirmed('已连接。')
        except (OSError, TimeoutError, DesktopControlError) as owner_error:
            owner_detail = public_error_code(owner_error)
        result = ctx.backend.open_thread(thread_id, ctx.connection, str(uuid.uuid4()))
        if result['state'] != 'confirmed':
            return CommandResult(state=result['state'], reply=str(result.get('reply') or f'未打开对话：当前窗口 owner 检查失败（{owner_detail}），Desktop navigate_to_codex_page 未确认。没有发送任务。'))
        deadline = time.monotonic() + 3.0
        while True:
            try:
                ctx.call('ensure_owner', thread_id)
                return confirmed('已打开并连接。')
            except (OSError, TimeoutError, DesktopControlError):
                if time.monotonic() >= deadline:
                    return unknown(f'已调用 Desktop navigate_to_codex_page 打开 thread={thread_id}，但 3 秒内 owner 检查仍失败。'
                            '没有发送任务；可引用本条重新检查连接，不会自动再次打开或发送。')
                time.sleep(0.1)

    def _selected_thread_card(self, ctx: CommandContext, row: dict) -> CommandResult:
        status = self._ensure_thread_loaded(ctx, row)
        return CommandResult(state=status.state, reply=ctx.thread_card(row, status.reply))

    def _thread_route_failure(self, ctx: CommandContext, row: dict, detail: str) -> str:
        """Return a retryable failure receipt without pretending to select."""
        detail = detail.strip() or '原生对话无法载入，未发送。'
        return ctx.card(
            'thread', {'thread_id': row['id']},
            f"{self.catalog.label(row)}\n\n{detail}\n\n未发送；引用本条可按同一对话重试，不会改用其他对话。",
        )

    def _list_card(self, ctx: CommandContext, kind: str, rows: list[dict], title: str,
                   offset: int = 0) -> str:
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
        data["connection"] = ctx.connection
        return ctx.card(kind, data, "\n".join(lines), ttl=1800)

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

    def _dispatch(self, ctx: CommandContext, meta: dict) -> CommandResult:
        scope = ctx.scope
        text = meta["text"].strip()
        quote = meta.get("quoted_text") or ""
        # Help is navigation, not an answer to an operation card. Never feed it
        # into a pending question or a new-task wizard merely due to a quote.
        help_parts = text.split(maxsplit=1)
        if help_parts and help_parts[0].lower() in ('帮助', '/help', '/帮助'):
            return confirmed(help_text(help_parts[1] if len(help_parts) > 1 else ''))
        try:
            ref = self._resolve_quote(
                scope,
                quote,
                allow_private_legacy=(meta.get('session_key') == f"qqbot:{meta.get('user_id')}"),
            )
        except ValueError:
            return rejected("引用信息不完整或已过期，请发送“对话”重新选择；不会猜测目标。")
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
            if ref["data"].get("connection") != ctx.connection:
                return rejected("这张设置卡片来自旧连接，已过期。请重新查看目标对话；不会修改任何设置。")
        elif ref and kind in {"thread", "project", "threads", "projects"}:
            # Durable thread references are scoped to the QQ recipient. Lists and
            # legacy cards carrying a connection must still match this generation.
            if (ref["data"].get("connection") is not None
                    and ref["data"].get("connection") != ctx.connection):
                return rejected("这张卡片来自旧连接，已过期。请重新发送“对话”并选择目标；不会修改任何设置。")
        actions = ActionCommands(ctx)
        creation = CreationCommands(ctx)
        if ref:
            result = creation.quoted(ref, text)
            if result is not None:
                return result
            result = actions.quoted(ref, text)
            if result is not None:
                return result
        if kind in ("threads", "projects"):
            return self._choose_from_list(ctx, kind, ref["data"], text)
        if kind == "setting_options":
            return self._choose_setting(ctx, thread_id, ref["data"], text)
        if kind not in (None, "thread", "project", "settings"):
            return rejected(f"这张{kind}卡不是可回复的确认/选择卡；本条没有执行操作。请引用对应功能消息重新打开有效卡片。")
        command, _, arg = text.partition(" ")
        command, arg = command.lower(), arg.strip()
        navigation = self._navigate(ctx, command, arg, ref)
        if navigation is not None:
            return navigation
        if command == "新建项目":
            return rejected("当前 Desktop 的本机服务没有公布项目创建工具，暂不能从 QQ 登记新项目。已有项目可用于“新建对话”；不会调用隐藏方法或改写项目文件补齐。")
        if command == "新建对话":
            if not thread_id or kind not in ('thread', 'settings'):
                return rejected('请引用一个已有对话的回执发送“新建对话 [标题]”，再选择新项目和首条任务。已有对话只作原生调用来源，不会在里面执行新任务。')
            return creation.begin(thread_id, arg)
        if not thread_id:
            return rejected(NEEDS_QUOTE)
        if command in ('删除', '压缩状态', '确认创建', '确认分支'):
            return rejected('请引用对应的操作或确认卡片，不能用普通对话卡片代替；没有发送新任务。')
        row = self.catalog.thread(thread_id)
        if not row and kind == 'thread':
            # A long-lived thread card remains an exact route even when the
            # read-only catalog has not caught up or no longer lists the row.
            # Try the native load/owner path before allowing the operation;
            # failure is reported by the native boundary, never remapped to a
            # same-title conversation.
            row = reference_thread_row(thread_id)
            loaded = self._ensure_thread_loaded(ctx, row)
            if loaded.state != 'confirmed':
                return CommandResult(state=loaded.state, reply=self._thread_route_failure(ctx, row, loaded.reply))
        if not row:
            return rejected("目标对话不存在或不属于可控制的本地对话，请重新选择。")
        if kind == "thread" and not text:
            if getattr(ctx.backend, 'app_tools_connection', None) == ctx.connection:
                return self._selected_thread_card(ctx, row)
            return confirmed("已识别引用的 Codex 对话。\n" + ctx.thread_card(row))
        extended = actions.command(thread_id, command, arg)
        if extended is not None:
            return extended
        if command in ("模型", "思考档位"):
            return self._model_command(ctx, row, command, arg)
        if command in ("设置", "/current", "/当前"):
            return self._settings(ctx, row)
        if command in ("暂停", "停止", "/pause", "/暂停"):
            return self._pause(ctx, thread_id, arg)
        return self._submit(ctx, row, text, command, arg)

    def _choose_from_list(self, ctx: CommandContext, kind: str, data: dict, text: str) -> CommandResult:
        offset = data.get("offset", 0)
        if text == "下一页":
            remaining = data.get("remaining") or []
            if not remaining:
                return confirmed("这份列表已经没有下一页。")
            return confirmed(self._list_card(ctx, kind, remaining, data["title"],
                                   offset + len(data["entries"])))
        if not text.isdecimal():
            return rejected("请引用这份列表回复序号。需要发送任务时，请引用选定对话的卡片。")
        index = int(text) - 1 - offset
        entries = data["entries"]
        if not 0 <= index < len(entries):
            return rejected("序号不在这份列表里，请重新选择。")
        row = entries[index]
        if kind == "projects":
            return confirmed(ctx.card("project", {"project_id": row["id"], "connection": ctx.connection},
                              f"📁 已选定项目：{row['name']}\n\n引用本条发送“对话”或“搜索 关键词”查看项目对话。"))
        verified = self.catalog.thread(row["id"])
        if not verified:
            return rejected("该对话已不在可控制列表，请重新选择。")
        return self._selected_thread_card(ctx, verified)

    def _choose_setting(self, ctx: CommandContext, thread_id: str, data: dict, text: str) -> CommandResult:
        if text == "下一页":
            if not data.get("remaining"):
                return confirmed("这份选项已经没有下一页。")
            row = self.catalog.thread(thread_id) or reference_thread_row(thread_id)
            return confirmed(self._setting_options_card(ctx, row, data["field"], data["baseline"], data["remaining"], data["source"],
                                              data.get("offset", 0) + len(data["options"])))
        if text == "取消":
            return confirmed("已取消，没有修改设置。")
        parts = text.split()
        options = data["options"]
        index = int(parts[0]) - 1 - data.get("offset", 0) if parts and parts[0].isdecimal() else -1
        if not 0 <= index < len(options) or len(parts) > 2:
            return rejected("请引用这份选项回复序号；选模型可加档位，例如“2 high”。回复“取消”不修改。")
        option = options[index]
        if data["field"] == "model":
            changes = {"model": option["model"]}
            if len(parts) == 2:
                changes["effort"] = parts[1]
        else:
            if len(parts) != 1:
                return rejected("选择思考档位只需回复序号。")
            changes = {"effort": option["effort"]}
        return self._change_model_settings(ctx, thread_id, changes, data["baseline"])

    def _navigate(self, ctx: CommandContext, command: str, arg: str, ref: dict | None) -> CommandResult | None:
        kind = ref["kind"] if ref else None
        if command in ("/forget", "/取消", "取消选择"):
            self.store.clear_legacy_selection(ctx.scope)
            return confirmed("已清除旧版选择记录。每次操作仍需引用目标对话；已有卡片继续有效。")
        if command in ("项目",):
            rows = self.catalog.projects()
            if not rows:
                return confirmed("没有可控制的本地项目。可发送“对话”查看无项目对话。")
            return confirmed(self._list_card(ctx, "projects", rows, "项目"))
        if command in ("对话", "搜索"):
            if command == "对话" and arg and (not arg.isdecimal() or not 1 <= int(arg) <= 50):
                return rejected("数量请选择 1～50，例如“对话 20”。")
            if command == "搜索" and not arg:
                return rejected("请提供标题关键词，例如“搜索 登录”。")
            count = int(arg) if command == "对话" and arg else 10
            project_id = ref["data"]["project_id"] if kind == "project" else None
            rows = self.catalog.threads(count=count, search=arg if command == "搜索" else "", project_id=project_id)
            if not rows:
                return confirmed("本机对话目录中没有匹配项；没有选择或发送到其他对话。检查标题关键词或发送“对话”查看当前索引。")
            budget = time.monotonic() + 5.0
            for r in rows:
                r["status"] = self.backend.status(r["id"]) if time.monotonic() < budget else "本次列表查询达到 5 秒限时，未读取此项运行状态"
            return confirmed(self._list_card(ctx, "threads", rows, "搜索结果" if command == "搜索" else "最近对话"))
        if command in ("/use", "/选择"):
            row = self.catalog.thread(arg)
            if row is None:
                return rejected("未找到可控制的本地对话。发送“对话”按标题选择即可。")
            return self._selected_thread_card(ctx, row)
        return None

    def _model_command(self, ctx: CommandContext, row: dict, command: str, arg: str) -> CommandResult:
        thread_id = row["id"]
        before = ctx.call('read_settings', thread_id)
        try:
            catalog = self.catalog.models()
        except (OSError, ValueError, KeyError, TypeError) as error:
            return rejected(f"未修改设置：读取本地模型/思考档位目录失败（{public_error_code(error)}），没有调用设置更新接口。请在 Desktop 刷新模型列表后重试。")
        if arg:
            parts = arg.split()
            if command == "模型" and 1 <= len(parts) <= 2:
                changes = {"model": parts[0], **({"effort": parts[1]} if len(parts) == 2 else {})}
            elif command == "思考档位" and len(parts) == 1:
                changes = {"effort": parts[0]}
            else:
                return rejected("可用“模型 模型名 [档位]”或“思考档位 档位”；不加参数可查看选项。")
            return self._change_model_settings(ctx, thread_id, changes, before)
        field = "model" if command == "模型" else "effort"
        if field == "model":
            options = catalog["options"]
        else:
            current = next((o for o in catalog["options"] if o["model"] == before["model"]), None)
            if not current:
                return rejected("当前模型不在已确认的目录中，未提供猜测档位。请在电脑刷新列表。")
            options = [{"effort": e} for e in current["efforts"]]
        return confirmed(self._setting_options_card(ctx, row, field, {k: before.get(k) for k in ("model", "effort")}, options,
                                          catalog["source"]))

    def _settings(self, ctx: CommandContext, row: dict) -> CommandResult:
        thread_id = row["id"]
        view = ctx.call('read_settings', thread_id)
        try:
            control = ctx.call('control_state', thread_id)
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
        return confirmed(ctx.card("thread", {"thread_id": thread_id},
                          f"{self.catalog.label(row)}\n模型：{view.get('model') or 'Desktop 未返回 model'}\n思考档位：{effort}\n权限：{permission_level}\n审批策略：{approval}\n运行状态：{self.backend.status(thread_id)}\n展示的是当前窗口实际返回的字段，缺失字段不会用配置默认值代替。QQ 回复沿用此对话的原生设置。"))

    def _pause(self, ctx: CommandContext, thread_id: str, arg: str) -> CommandResult:
        if arg:
            return rejected("暂停指令不需要附加参数。发送普通文字可用“发送 正文”。")
        result = ctx.call('pause', thread_id)
        reply = result.get('reply')
        if not isinstance(reply, str) or not reply:
            state = result.get('state', 'missing')
            if state == 'unknown':
                reply = '已调用 Desktop 原生 interrupt-turn，但暂停适配没有返回说明和 interruptedTurnId；是否停止未确认。不会重试，请检查目标对话当前轮次。'
            elif state == 'rejected':
                reply = 'Desktop 原生 interrupt-turn 在发送前被拒绝；这条暂停没有执行。请查看助手日志中的错误码。'
            else:
                reply = f'暂停适配返回不支持的状态 {state!r}，没有可用的中断结果说明；请查看助手日志。'
            return CommandResult(state=state if state in ('unknown', 'rejected') else 'unknown', reply=reply)
        return CommandResult(state=result['state'], reply=reply)

    def _submit(self, ctx: CommandContext, row: dict, text: str, command: str, arg: str) -> CommandResult:
        connection, thread_id = ctx.connection, row["id"]
        app_tools_only = getattr(self.backend, 'app_tools_connection', None) == connection
        payload = "继续" if text in ("继续", "/continue", "/继续") else arg if command in ("发送", "/send", "/发送") else text
        if not payload or len(payload) > 4000:
            return rejected("消息不能为空，且最多允许 4,000 个字符。")
        try:
            payload.encode("utf-8", errors="strict")
        except UnicodeEncodeError:
            return rejected("消息包含损坏字符，未发送，请重新输入原文。")
        if app_tools_only and row.get('source') != 'reference':
            loaded = self._ensure_thread_loaded(ctx, row)
            if loaded.state != 'confirmed':
                return CommandResult(state=loaded.state, reply=self._thread_route_failure(ctx, row, loaded.reply))
        result = self.backend.submit_message(thread_id, payload, connection,
                                             str(uuid.uuid4()), self.queue_func)
        if result['state'] != 'confirmed':
            return CommandResult(state=result['state'], reply=result['reply'])
        if result['mode'] == 'started':
            return confirmed(ctx.card('thread', {'thread_id': thread_id},
                              f"💬 {self.catalog.label(row)}\n\n已进入对话，这条新消息没有排队。\n沿用本对话的模型、思考档位和权限，完成或出错后再提醒你。\n以前的排队消息仍保留。"))
        if result['mode'] == 'queued':
            return self._queue_receipt(ctx, row, payload, result)
        return unknown(f'Desktop start-turn 已返回，但助手拿到未支持的发送结果 mode={result.get("mode")!r}。'
                '没有改走队列或引导；任务可能已开始，不要重发，请检查目标对话最新轮次。')

    def _queue_receipt(self, ctx: CommandContext, row: dict, payload: str, result: dict) -> CommandResult:
        from submission_receipts import digest, queue_ack
        thread_id = row['id']
        if result.get('native') and result.get('entry'):
            entry = result['entry']
            body = (f"{self.catalog.label(row)}\n\n"
                    "⏳ 已加入 Codex Desktop 的可见待发送列表，会在当前任务后按顺序处理。\n"
                    f"队列编号：{entry['id']}\n"
                    "引用本条回复“队列”可查看；回复“删除”移除它，“引导”先移除再把原文交给当前任务。\n"
                    "不会把消息放入看不见的后台队列，也不会自动改成引导。")
            return confirmed(ctx.card('queued', {'thread_id': thread_id, 'entry': entry,
                                                'connection': ctx.connection}, body, ttl=30 * 86400))
        queue_id = queue_ack(result['detail'], thread_id)
        if queue_id:
            receipt = {'thread_id': thread_id, 'queue_id': queue_id,
                       'text_digest': digest(payload), 'client_id': None,
                       'connection': ctx.connection}

            return ctx.submission_card(receipt, label=self.catalog.label(row))
        return unknown(ctx.card('thread', {'thread_id': thread_id},
                          f"{self.catalog.label(row)}\nCodex 队列命令返回成功，但没有返回可匹配的队列编号；无法确认这条消息是否入队或开始执行。\n不会重发。请在目标对话检查可见待发送列表和最近消息；确认原消息不存在后再决定是否重发。"))

    def _change_model_settings(self, ctx: CommandContext, thread_id: str, changes: dict,
                               expected: dict) -> CommandResult:
        row = self.catalog.thread(thread_id) or reference_thread_row(thread_id)
        try:
            catalog = self.catalog.models()
        except (OSError, ValueError, KeyError, TypeError) as error:
            return rejected(f"未修改设置：读取本地可选模型/档位目录失败（{public_error_code(error)}）。没有调用设置更新接口；请在 Desktop 刷新模型列表后重试。")
        model = changes.get("model", expected.get("model"))
        effort = changes.get("effort", expected.get("effort"))
        option = next((o for o in catalog["options"] if o["model"] == model), None)
        if not option or effort not in option["efforts"]:
            return rejected("模型或档位不在当前目录的可选组合中，未修改；不会自动降档。请重新查看模型/档位选项。")
        result = ctx.call('update_model_settings', thread_id, changes, expected)
        value = result.get("settings")
        reply = self.catalog.label(row) + "\n" + result["reply"]
        if value:
            reply += f"\n模型：{value.get('model')}\n思考档位：{value.get('effort')}"
        return CommandResult(state=result["state"], reply=ctx.card("thread", {"thread_id": thread_id}, reply))

    def _setting_options_card(self, ctx: CommandContext, row: dict, field: str, baseline: dict,
                              options: list[dict], source: str, offset: int = 0) -> str:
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
                "baseline": baseline, "connection": ctx.connection}
        return ctx.card("setting_options", data, "\n".join(lines), ttl=600)
