"""Per-message QQ scope, connection, cards and one-shot operations."""
from __future__ import annotations

import inspect
import sqlite3
from dataclasses import dataclass
from typing import Any, Callable

from control_result import CommandResult, confirmed, unknown
from control_store import ControlStore
from desktop_control import DesktopControlError, public_error_code
from submission_receipts import checked_status, status_text


def call_backend(backend: Any, name: str, *args: Any, connection: str | None = None) -> Any:
    """Adapt legacy method signatures before the only invocation, never by retrying."""
    method = getattr(backend, name)
    if connection is None:
        return method(*args)
    try:
        params = inspect.signature(method).parameters
    except (TypeError, ValueError):
        return method(*args, connection)
    for key in ('connection', 'expected_connection'):
        param = params.get(key)
        if param is None:
            continue
        if param.kind == inspect.Parameter.POSITIONAL_ONLY:
            return method(*args, connection)
        return method(*args, **{key: connection})
    if any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params.values()):
        return method(*args, connection)
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return method(*args, connection=connection)
    return method(*args)


def build_card(store: ControlStore, scope: str, kind: str, data: Any, body: str, *, ttl: float | None = None) -> str:
    if kind == 'thread' and isinstance(data, dict) and isinstance(data.get('thread_id'), str):
        # Thread cards are durable navigation handles. The actual action
        # always probes the current Desktop generation before dispatch.
        data = {'thread_id': data['thread_id']}
    token = store.reference(scope, kind, data, ttl=ttl)
    footer = ""
    if kind == "thread":
        footer = f"\n\n对话编号：{data['thread_id']}"
    footer += f"\n引用标识：{token}"
    return body[:2000 - len(footer)] + footer


def reference_thread_row(thread_id: str) -> dict[str, Any]:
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


@dataclass(frozen=True, slots=True)
class CommandContext:
    scope: str
    connection: str
    store: ControlStore
    catalog: Any
    backend: Any

    def call(self, name: str, *args: Any) -> Any:
        return call_backend(self.backend, name, *args, connection=self.connection)

    def card(self, kind: str, data: dict, body: str, *, ttl: float | None = None) -> str:
        return build_card(self.store, self.scope, kind, data, body, ttl=ttl)

    def thread_card(self, row: dict, status: str = '') -> str:
        return self.card('thread', {'thread_id': row['id']},
                         f"💬 已选定 {self.catalog.label(row)}\n\n引用本条，说说接下来要做什么。"
                         "\n这条回执以后也能用；每次操作都请引用目标。"
                         + (f"\n窗口状态：{status}" if status else ''))

    def submission_card(self, receipt: dict, *, label: str = '') -> CommandResult:
        """The original queue acknowledgment survives any failed status lookup."""
        try:
            observed = self.backend.submission_status(dict(receipt), self.catalog, self.connection)
            status = checked_status(receipt, observed)
            detail = status_text(status)
        except (DesktopControlError, OSError, sqlite3.Error, ValueError, TypeError, KeyError, AttributeError):
            status = {'status': 'unconfirmed', 'client_id': receipt.get('client_id')}
            detail = '读取队列或对话记录失败。请在电脑上核对。'
        updated = {**receipt, 'client_id': status['client_id']}
        lines = [label] if label else []
        if label:
            lines.append('已提交给 Codex。')
        lines.append(f"队列编号：{receipt['queue_id']}")
        if status['status'] == 'unconfirmed':
            lines.append('最新状态未确认，助手不会重发。')
        lines.extend([detail, '', '引用本条回复“状态”可继续核对。回复“对话”可取得普通对话回执。'])
        if status['status'] == 'queued':
            if getattr(self.backend, 'app_tools_connection', None) == self.connection:
                lines.append('需要移除时，请在电脑的 Codex 待发送列表操作。')
            else:
                lines.append('回复“删除”仅移除仍在排队的本条消息。此发送回执不支持直接转引导。')
        try:
            card = self.card('submission', updated, '\n'.join(lines), ttl=30 * 86400)
        except (OSError, sqlite3.Error):
            card = (f"已收到提交回执，队列编号：{receipt['queue_id']}\n{detail}\n"
                    "未能保存引用卡片。助手不会重发，请在电脑上核对。")
        return unknown(card) if status['status'] == 'unconfirmed' else confirmed(card)

    def previous(self, key: str) -> CommandResult | None:
        record = self.store.operation(self.scope, key)
        return CommandResult.from_record(record) if record is not None else None

    def once(self, key: str, action: Callable[[], dict]) -> CommandResult:
        """A new platform message may quote the same action, including after restart."""
        previous = self.store.claim_operation(self.scope, key)
        if previous is not None:
            return CommandResult.from_record(previous)
        try:
            record = action()
            result = CommandResult.from_record(record)
            if record.get('retryable') is True and result.state == 'rejected':
                self.store.release_operation(self.scope, key)
                return result
        except Exception as error:
            label = self.store.operation_label(key)
            result = unknown(f'{label}时本机发生 {public_error_code(error)}，原生请求是否已到达无法从回执判定。'
                             '不会自动重试。请先在目标对话核对实际状态，再决定是否发起新操作。')
        try:
            self.store.finish_operation(self.scope, key, result.state, result.reply)
        except (OSError, sqlite3.Error):
            # The original claim remains in place. Do not discard a known
            # native outcome because its local copy could not be updated.
            return CommandResult(state=result.state, reply=result.reply +
                                 '\n本机未能保存操作回执。助手不会重复执行，请先核对目标对话。')
        return result
