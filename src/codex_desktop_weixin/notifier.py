from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Protocol

from errors import redact_error_text
from delivery_worker import DeliveryWorker, Gateway, GatewayResult, is_local_api_delivery_error
from delivery_ledger import DeliveryLedger, MAX_LEDGER_ROWS
from delivery_schedule import PendingFile, PendingSchedule, ScanBudget, read_item, scan_pending, utc_time
from models import Notification, TurnState
from question_history import QuestionHistory, answer_masks, question_key, turn_key
from mobile_copy import notification_heading
from runtime_io import append_json_line, atomic_write_json


# A broken QQ/gateway connection must not turn the local disk into an
# unbounded retry queue. Dead-letter files remain available for inspection and
# preserve the delivery ledger's idempotency fact, but are never retried
# automatically.
MAX_PENDING_FILES = 1000
MAX_PENDING_BYTES = 64 * 1024 * 1024


@dataclass(frozen=True)
class DeliverySettings:
    mode: str = "shadow"
    executable: str = "cc-connect"
    project: str = ""
    session: str = ""
    data_dir: str = ""
    config_path: str = ""
    timeout_seconds: int = 15

    @classmethod
    def load(cls, path: Path) -> "DeliverySettings":
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return cls()
        except (json.JSONDecodeError, OSError, UnicodeDecodeError) as error:
            raise ValueError("Invalid notification settings") from error
        return cls.from_dict(value)

    @classmethod
    def from_dict(cls, value: dict) -> "DeliverySettings":
        if not isinstance(value, dict):
            raise ValueError("Invalid notification settings")
        mode_value = value.get("mode", "shadow")
        if not isinstance(mode_value, str) or not mode_value.strip():
            raise ValueError("Invalid notification settings mode")
        mode = mode_value.strip().lower()
        if mode not in ("shadow", "cc-connect"):
            raise ValueError("Invalid notification settings mode")
        timeout_value = value.get("timeout_seconds", 15)
        if isinstance(timeout_value, bool) or not isinstance(timeout_value, int):
            raise ValueError("Invalid notification settings timeout")
        timeout = min(60, max(3, timeout_value))
        string_fields = ('executable', 'project', 'session', 'data_dir', 'config_path')
        if any(field in value and not isinstance(value[field], str) for field in string_fields):
            raise ValueError("Invalid notification settings field")
        return cls(
            mode=mode,
            executable=str(value.get("executable") or "cc-connect"),
            project=str(value.get("project") or ""),
            session=str(value.get("session") or ""),
            data_dir=str(value.get("data_dir") or ""),
            config_path=str(value.get("config_path") or ""),
            timeout_seconds=timeout,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "executable": self.executable,
            "project": self.project,
            "session": self.session,
            "data_dir": self.data_dir,
            "config_path": self.config_path,
            "timeout_seconds": self.timeout_seconds,
        }


class MessageSender(Protocol):
    def send(self, message: str) -> tuple[bool | None, str]: ...


def _missing_receipt(detail: str) -> bool:
    # The gateway CLI uses "failed to connect" even for a lost HTTP response.
    # Only a dial failure proves the request never reached the local service.
    text = detail.lower()
    if 'qqbot: get token:' in text or 'qqbot: token refresh on 401:' in text:
        return False
    return (not text or any(token in text for token in (
        'failed to connect', 'read unix', 'write unix', 'connection reset',
        'qqbot: api request failed:', 'qqbot: api retry failed:',
        'broken pipe', 'timeout', 'timed out', 'deadline exceeded', 'eof',
    ))) and not is_local_api_delivery_error(text)


def recover_local_cc_connect(data_dir: Path) -> tuple[bool, str]:
    # Imported lazily because launcher also reads DeliverySettings from here.
    from launcher import recover_cc_connect_service

    result = recover_cc_connect_service(data_dir)
    return bool(result.get("recovered")), str(result.get("reason") or "unknown")


class CCConnectSender:
    def __init__(self, settings: DeliverySettings) -> None:
        self.settings = settings

    def command(self) -> list[str]:
        executable = shutil.which(self.settings.executable) or self.settings.executable
        command = [executable, "send", "--stdin"]
        if self.settings.project:
            command.extend(["--project", self.settings.project])
        if self.settings.session:
            command.extend(["--session", self.settings.session])
        if self.settings.data_dir:
            command.extend(["--data-dir", self.settings.data_dir])
        return command

    def send(self, message: str) -> tuple[bool | None, str]:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            result = subprocess.run(
                self.command(),
                # `cc-connect send` 直接调用平台出站接口，不会经过
                # QQ→Desktop ACP 桥接器。这里必须原样发送，否则内部
                # 控制标记会被用户在 QQ 中看到。
                input=message,
                text=True,
                encoding="utf-8",
                errors="replace",
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=self.settings.timeout_seconds,
                creationflags=flags,
                check=False,
            )
        except FileNotFoundError:
            return False, "找不到 cc-connect 可执行文件。"
        except subprocess.TimeoutExpired:
            return None, "cc-connect 发送超时，请在 QQ 中核对。"
        except PermissionError as error:
            return False, redact_error_text(str(error), limit=300)
        except OSError:
            return None, "未收到网关回执，请在 QQ 中核对。"
        detail = (result.stderr or result.stdout or "").strip()
        if result.returncode and (result.returncode != 1 or _missing_receipt(detail)):
            return None, "网关未返回明确的发送结果。"
        return result.returncode == 0, redact_error_text(detail, limit=500)


class ShadowNotifier:
    """Records exactly what would have been sent, without an external call."""

    def __init__(self, log_path: Path) -> None:
        self.log_path = log_path

    def emit(self, notification: Notification) -> None:
        append_json_line(self.log_path, notification.to_dict())


def format_notification(notification: Notification, *, reference_token: str | None = None) -> str:
    lines = [notification_heading(notification.title, notification.state)]
    if notification.message.strip():
        lines.extend(["", notification.message.strip()])
    if notification.model:
        lines.extend(["", f"模型：{notification.model}"])
    if notification.state == TurnState.QUESTION_AVAILABLE:
        # Not a general thread card: answering this notice must never quietly
        # become a normal model task. User chose PC-only async answers.
        footer = ('\n\n引用本条发送“待办”可查看仍有效的提问；请在电脑回答，QQ 仅提醒。'
                  f'\n\n异步问题对话：{notification.session_id}\n提问编号：{notification.question_call_id}')
        if reference_token:
            footer += f'\n引用标识：{reference_token}'
        body = '\n'.join(lines)
        budget = max(0, 2000 - len(footer))
        return (body if len(body) <= budget else body[:max(0, budget - 1)] + '…') + footer
    # QQ 的“引用”事件会把被引用消息正文交给桥接器。保留完整线程编号，
    # 让用户引用任意一条提醒即可准确定位 Desktop 对话，而不是依赖“最近会话”。
    if notification.session_id.strip():
        lines.extend(["", f"对话编号：{notification.session_id.strip()}"])
    # Reserve the routing footer before trimming the body. A long reply must not
    # erase the thread identity that QQ quotation uses.
    route = f"\n\n对话编号：{notification.session_id.strip()}" if notification.session_id.strip() else ""
    if route:
        lines = lines[:-2]
    hint = '\n\n引用本条发送“待办”，查询仍有效的问题或审批；原生身份验证或不支持的请求须在电脑处理。' if notification.state in (TurnState.WAITING_INPUT, TurnState.WAITING_APPROVAL) else ''
    reference = f'\n引用标识：{reference_token}' if reference_token else ''
    footer = hint + route + reference
    body = "\n".join(lines)
    budget = max(0, 2000 - len(footer))
    if len(body) > budget:
        body = body[:max(0, budget - 1)] + "…"
    return body + footer


class NotificationDispatcher:
    """Always logs locally; optionally drains a durable CC Connect outbox."""

    def __init__(self, data_dir: Path, *, sender: MessageSender | None = None) -> None:
        self.data_dir = data_dir
        self.logs = data_dir / "logs"
        self.pending = data_dir / "outbox" / "pending"
        self.sent = data_dir / "outbox" / "sent"
        self.sent_state = data_dir / "outbox" / "sent-state"
        self.failed = data_dir / "outbox" / "failed"
        self.dead_letter = data_dir / "outbox" / "dead-letter"
        self.held = data_dir / "outbox" / "held"
        for path in (self.logs, self.pending, self.sent, self.sent_state, self.failed, self.dead_letter, self.held):
            path.mkdir(parents=True, exist_ok=True)
        self.settings_path = data_dir / "settings.json"
        self.settings = DeliverySettings.load(self.settings_path)
        self.shadow = ShadowNotifier(self.logs / "shadow-notifications.jsonl")
        self.delivery_log = self.logs / "delivery.jsonl"
        self.sender = sender or CCConnectSender(self.settings)
        self._gateway = Gateway()
        self._worker: DeliveryWorker | None = None
        self._notification_scope = self._derive_notification_scope()
        self._control_store = self._open_control_store()
        self.ledger = DeliveryLedger(data_dir / 'state' / 'delivery.sqlite', pending=self.pending,
                                     retained=(self.dead_letter, self.held))
        self._binding = self._read_binding() if self.settings.mode == 'cc-connect' else None
        self._schedule = PendingSchedule()
        self._questions = QuestionHistory(self.ledger, self.held, MAX_PENDING_FILES)
        self._held_files = None
        self._restoring = bool(self._binding)
        self._restore_when_empty = False
        # If every durable success write fails, stop further sends until this
        # one fact is saved. Memory remains bounded even during disk failure.
        self._unrecorded_success: tuple[Path, dict] | None = None
        shadowed: set[str] = set()
        delivered: set[str] = set()
        # Migrate bounded legacy journals, including rotated success evidence.
        for path in sorted(self.logs.glob("shadow-notifications*.jsonl"),
                           key=lambda p: p.stat().st_mtime, reverse=True)[:5]:
            try:
                with path.open('rb') as stream:
                    for line in stream:
                        try:
                            row = json.loads(line)
                            key = row.get("dedupe_key") if isinstance(row, dict) else None
                            if isinstance(key, str) and key:
                                shadowed.add(hashlib.sha256(key.encode('utf-8')).hexdigest()[:32] + '.json')
                                if len(shadowed) >= MAX_LEDGER_ROWS:
                                    break
                        except (json.JSONDecodeError, UnicodeError):
                            continue
            except OSError:
                continue
            if len(shadowed) >= MAX_LEDGER_ROWS:
                break
        for path in sorted(self.logs.glob('delivery*.jsonl'),
                           key=lambda p: p.stat().st_mtime, reverse=True)[:5]:
            try:
                stream = path.open('rb')
            except OSError:
                continue
            with stream:
                for line in stream:
                    try:
                        row = json.loads(line)
                        if (isinstance(row, dict) and row.get('success') is True
                                and not row.get('recovery')
                                and row.get('event', 'delivery') == 'delivery'
                                and isinstance(row.get('item'), str)):
                            name = row['item']
                            if (self.pending / name).exists():
                                delivered.add(name)
                    except (json.JSONDecodeError, UnicodeError):
                        continue
        self.ledger.import_facts(shadowed, delivered)
        self.ledger.prune(self.pending, self.dead_letter)

    def _read_binding(self) -> str | None:
        """Match the same project and QQ platform used by configuration commits."""
        from configuration_service import selected

        try:
            current = selected(self.data_dir)
            settings = current.settings
            if (settings.get('project') != self.settings.project
                    or settings.get('config_path') != self.settings.config_path
                    or settings.get('data_dir', '') != self.settings.data_dir
                    or settings.get('session') != self.settings.session):
                return None
            return current.recipient()
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            return None

    def _restore_matching(self, budget: ScanBudget) -> None:
        """Resume the held scan without evicting any active notices."""
        if self._held_files is None:
            self._held_files = self.held.glob('*.json')
            self._restore_when_empty = False
        usage = None
        while budget.take():
            path = next(self._held_files, None)
            if path is None:
                break
            try:
                size = path.stat().st_size
                if not 0 < size <= MAX_PENDING_BYTES:
                    continue
                item = read_item(path)
                if item.get('delivery_state') in (None, 'pending'):
                    reason, _ = self._questions.status(path.name, item)
                    if reason:
                        self._retire_async_notice(path, item['notification'], reason)
                        continue
                if item.get('recipient') != self._binding:
                    continue
                if usage is None:
                    entries, total = self._pending_entries()
                    usage = len(entries)
                if usage >= MAX_PENDING_FILES or total + size > MAX_PENDING_BYTES:
                    self._restore_when_empty = True
                    break
                target = self.pending / path.name
                if not target.exists():
                    os.replace(path, target)
                    self._schedule.wake()
                    total += size
                    usage += 1
            except (OSError, ValueError, TypeError, RecursionError):
                continue
        else:
            return
        self._held_files = None
        self._restoring = False

    def _hold(self, path: Path) -> None:
        # A failed move leaves the original in pending, still ineligible for sending.
        try:
            target = self.held / path.name
            if not target.exists():
                os.replace(path, target)
        except OSError:
            pass

    def _derive_notification_scope(self) -> str | None:
        """Return the configured QQ recipient's exact router scope."""
        session = self.settings.session.strip()
        if not session.startswith('qqbot:'):
            return None
        user_id = session.rsplit(':', 1)[-1]
        if not user_id or user_id == session:
            return None
        project = self.settings.project.strip() or 'default'
        return f'{project}|{session}|{user_id}'

    def _open_control_store(self):
        if not self._notification_scope:
            return None
        try:
            from control_store import ControlStore
            control_root = Path(self.settings.data_dir) if self.settings.data_dir else self.data_dir
            return ControlStore(control_root / 'control-state.sqlite')
        except (OSError, ValueError, sqlite3.Error, json.JSONDecodeError, TypeError):
            # A notification must still be durable when the optional routing
            # index is unavailable. It simply carries no actionable token and
            # the router will fail closed for legacy/plain references.
            return None

    def _reference_token(self, notification: Notification) -> str | None:
        if self._control_store is None or not self._notification_scope or not notification.session_id:
            return None
        kind = 'async_notice' if notification.state == TurnState.QUESTION_AVAILABLE else 'thread'
        data = {'thread_id': notification.session_id}
        if kind == 'async_notice' and notification.question_call_id:
            data['message_id'] = notification.question_call_id
        try:
            return self._control_store.reference(self._notification_scope, kind, data)
        except (OSError, ValueError, sqlite3.Error, TypeError):
            return None

    def _pending_entries(self) -> tuple[list[PendingFile], int]:
        return scan_pending(self.pending)

    def _dead_letter(self, path: Path, reason: str) -> None:
        """Move an unsent notice to a bounded, auditable terminal state."""
        destination = self.dead_letter / path.name
        if destination.exists():
            path.unlink(missing_ok=True)
            return
        try:
            os.replace(path, destination)
        except FileNotFoundError:
            return
        # The move is the safety boundary. Annotation is best-effort so a
        # locked/invalid JSON file can still leave pending without being lost.
        try:
            value = json.loads(destination.read_text(encoding='utf-8'))
            if isinstance(value, dict):
                if value.get('delivery_state') == 'sending':
                    value['delivery_state'] = 'terminated' if reason == 'question-expired' else 'unknown'
                    value.pop('next_attempt_at', None)
                value['dead_letter_reason'] = reason
                value['dead_lettered_at'] = datetime.now(timezone.utc).isoformat()
                atomic_write_json(destination, value)
        except (OSError, ValueError, TypeError, RecursionError):
            pass
        self._log_delivery(item=path.name, event='dead_letter', reason=reason)

    def _enforce_pending_limits(self, *, incoming_bytes: int = 0) -> list[PendingFile]:
        if incoming_bytes > MAX_PENDING_BYTES:
            raise OSError('notification-outbox-item-too-large')
        entries, total = self._pending_entries()
        capacity = MAX_PENDING_FILES - int(incoming_bytes > 0)
        if len(entries) <= capacity and total + incoming_bytes <= MAX_PENDING_BYTES:
            return entries
        # A live intent is the update barrier and must survive capacity pressure.
        active = self._active_path()
        entries.sort(key=lambda entry: (entry.path == active, entry.modified_ns, entry.path.name))
        for index, entry in enumerate(entries):
            if len(entries) - index <= capacity and total + incoming_bytes <= MAX_PENDING_BYTES:
                return entries[index:]
            if entry.path == active:
                raise OSError('notification-outbox-capacity')
            self._dead_letter(entry.path, 'pending-capacity')
            total -= entry.size
        return []

    @property
    def log_path(self) -> Path:
        return self.shadow.log_path

    def _item_name(self, notification: Notification) -> str:
        # A dedupe key identifies the event, not one rendering of its message.
        # Titles can be resolved late and error wording can improve after a
        # restart; including either would turn one incident into several sends.
        material = notification.dedupe_key or (
            f"{notification.session_id}:{notification.turn_id}:{notification.state.value}"
        )
        digest = hashlib.sha256(material.encode("utf-8")).hexdigest()
        return digest[:32] + ".json"

    def emit(self, notification: Notification) -> None:
        if notification.state == TurnState.CRASHED:
            return  # Obsolete process-exit inference is never sent or requeued.
        name = self._item_name(notification)
        if self.settings.mode == "cc-connect":
            if ((self.sent / name).exists() or (self.pending / name).exists()
                    or (self.held / name).exists()
                    or (self.dead_letter / name).exists()
                    or (self.sent_state / name).exists()
                    or self.ledger.contains(name, delivered=True)
                    or notification.state == TurnState.QUESTION_AVAILABLE and (self.data_dir / 'outbox' / 'obsolete' / name).exists()):
                return
            # The outbox is authoritative. If this atomic write fails, the
            # monitor can roll back its reducer and replay the source record.
            reference_token = self._reference_token(notification)
            item = {
                "notification": notification.to_dict(),
                "recipient": self._binding,
                "message": format_notification(notification, reference_token=reference_token),
                "attempts": 0,
                "next_attempt_at": notification.created_at.isoformat(),
            }
            if notification.state == TurnState.QUESTION_AVAILABLE:
                reason, indices = self._questions.status(name, item)
                if reason:
                    self._retire_async_notice(self.pending / name, item['notification'], reason)
                    return
                if indices:
                    item['answered_question_indices'] = indices
            encoded_size = len(json.dumps(item, ensure_ascii=False, indent=2, sort_keys=True).encode('utf-8'))
            self._enforce_pending_limits(incoming_bytes=encoded_size)
            atomic_write_json(self.pending / name, item)
            self._schedule.wake()
        if not self.ledger.contains(name):
            self.shadow.emit(notification)
            self.ledger.record(name)

    def prune(self) -> None:
        self._enforce_pending_limits()
        self.ledger.prune(self.pending, self.dead_letter)

    def _persist_success(self, path: Path, item: dict) -> bool:
        durable = False
        try:
            self.ledger.record(path.name, delivered=True)
            durable = True
        except (OSError, sqlite3.Error):
            pass
        # Independent writes: failure of the pending update must not prevent
        # the separate success marker from being attempted.
        for target, value in ((path, item), (self.sent_state / path.name,
                              {'item': path.name, 'sent_at': item['sent_at']})):
            try:
                atomic_write_json(target, value)
                durable = True
            except OSError:
                pass
        return self._archive_sent(path) or durable

    def _expired(self, path: Path, item: dict) -> bool:
        return self._questions.status(path.name, item)[0] is not None

    def resolve_async_answers(self, session_id: str, answers: list[dict]) -> int:
        """Retain only answer indices. A temporarily locked file can be reconciled later."""
        masks = answer_masks(session_id, answers)
        active = self._worker.active if self._worker else None
        if active and active.path.name in masks:
            reason, indices = self._questions.answered(active.path.name, active.original, masks[active.path.name])
            if reason:
                active.expired.set()
            elif indices:
                active.original['answered_question_indices'] = indices
        self._questions.observe(masks)
        return self._refresh_questions(set(masks))

    def close_async_turn(self, session_id: str, turn_id: str) -> int:
        """Commit the turn end before the monitor advances its transcript cursor."""
        key = turn_key(session_id, turn_id)
        names = self._questions.matching(key)
        active = self._worker.active if self._worker else None
        if active and question_key(active.original.get('notification')) == key:
            active.expired.set()
            names.add(active.path.name)
        self._questions.observe({key: 0})
        return self._refresh_questions(names)

    def _refresh_questions(self, names: set[str]) -> int:
        # These names are hints. Unindexed records are checked by the scheduler
        # and again at delivery, including after a restart or a binding change.
        if not names:
            return 0
        self._schedule.wake(names)
        retired = 0
        active = self._worker.active if self._worker else None
        budget = ScanBudget(0.04)
        for name in sorted(names, key=lambda name: not active or name != active.path.name):
            if not budget.take():
                break
            live = active if active and name == active.path.name else None
            path = self.pending / name
            try:
                if not live and not path.exists():
                    path = self.held / name
                if live:
                    item = live.original
                else:
                    if not 0 < path.stat().st_size <= 128 * 1024:
                        continue
                    item = read_item(path)
                    if item.get('delivery_state') not in (None, 'pending'):
                        continue
                reason, indices = self._questions.status(name, item)
                if reason:
                    self._retire_async_notice(path, item['notification'], reason)
                    retired += 1
                elif indices and indices != item.get('answered_question_indices'):
                    item['answered_question_indices'] = indices
                    if not live:
                        atomic_write_json(path, item)
            except (OSError, ValueError, TypeError, RecursionError):
                continue  # Durable evidence remains even if cleanup must wait.
        return retired

    def _retire_async_notice(self, path: Path, note: dict, reason: str) -> None:
        destination = self.data_dir / 'outbox' / 'obsolete' / path.name
        active = self._worker.active if self._worker else None
        if active and active.path == path:
            active.expired.set()
        destination.parent.mkdir(parents=True, exist_ok=True)
        # A small tombstone is durable BEFORE pending deletion. A crash cannot
        # cause this expired question to be sent on the next flush.
        atomic_write_json(destination, {k: note.get(k) for k in
                          ('session_id', 'turn_id', 'question_call_id', 'dedupe_key')} | {'reason': reason})
        # A live call may still succeed or return an ambiguous result.
        if not active or active.path != path:
            path.unlink(missing_ok=True)
        self._log_delivery(item=path.name, status='obsolete', reason=reason)

    def _candidate(self, path: Path, now: datetime) -> dict | None:
        """Resolve terminal evidence first, then re-read the current record."""
        if (self.ledger.contains(path.name, delivered=True) or (self.sent / path.name).exists()
                or (self.sent_state / path.name).exists()):
            self._archive_sent(path)
            return None
        if (self.dead_letter / path.name).exists():
            path.unlink(missing_ok=True)
            return None
        item = read_item(path)
        state = item.get('delivery_state')
        if state == 'sent':
            self._archive_sent(path)
            return None
        if state in ('sending', 'unknown'):
            self._dead_letter(path, 'delivery-unconfirmed')
            return None
        # An expiry proves the question was answered, never that an in-flight
        # gateway call was rejected. Resolve ambiguous attempts above first.
        if (self.data_dir / 'outbox' / 'obsolete' / path.name).exists():
            path.unlink(missing_ok=True)
            return None
        if state in ('failed', 'terminated'):
            self._dead_letter(path, 'delivery-terminated')
            return None
        note = item.get('notification')
        if isinstance(note, dict) and note.get('state') == TurnState.CRASHED.value:
            self._retire_async_notice(path, note, 'process-exit-notifications-disabled')
            return None
        reason, indices = self._questions.status(path.name, item)
        if reason:
            self._retire_async_notice(path, note, reason)
            return None
        if indices:
            item['answered_question_indices'] = indices
        if not self._binding or item.get('recipient') != self._binding:
            self._hold(path)
            return None
        attempts = item.get('attempts', 0)
        if (state not in (None, 'pending') or not isinstance(note, dict)
                or type(attempts) is not int or attempts < 0
                or not isinstance(item.get('message'), str) or not item['message'].strip()):
            raise ValueError('invalid-notification-record')
        utc_time(note.get('created_at'))
        if utc_time(item.get('next_attempt_at')) > now:
            return None
        return item

    def _log_delivery(self, **fields) -> None:
        try:
            append_json_line(self.delivery_log, {'at': datetime.now(timezone.utc).isoformat(), **fields})
        except OSError:
            pass  # The outbox transition must not depend on this diagnostic journal.

    def start_delivery(self, *, stopping: Callable[[], bool], wake: Callable[[], None]) -> None:
        if self._worker is not None:
            raise RuntimeError('delivery-already-started')
        if self.settings.mode == 'cc-connect':
            self._worker = DeliveryWorker(stopping, wake)

    def stop_delivery(self) -> None:
        self._questions.close()
        self._held_files = None
        if self._worker is not None:
            self._worker.close()
            try:
                self._collect()
            finally:
                self._worker = None

    def _active_path(self) -> Path | None:
        active = self._worker.active if self._worker else None
        return active.path if active else None

    def _collect(self) -> None:
        finished = self._worker.take() if self._worker else None
        if finished:
            self._finish(finished.path, finished.original, finished.future.result(),
                         expired=finished.expired.is_set())

    def _deliver(self, path: Path, item: dict) -> bool:
        # Persist BEFORE crossing the process boundary. Older readers only
        # understand next_attempt_at, so they must see this attempt as deferred.
        intent = dict(item, delivery_state='sending', attempts=item.get('attempts', 0) + 1,
                      next_attempt_at=datetime.max.replace(tzinfo=timezone.utc).isoformat())
        atomic_write_json(path, intent)
        message, binding = item['message'], item['recipient']

        def deliver(cancelled):
            def allowed():
                return not cancelled() and self._read_binding() == binding and not cancelled()
            return self._gateway.deliver(message, self.sender.send,
                                         lambda: recover_local_cc_connect(self.data_dir), allowed)

        if self._worker is None:
            return self._finish(path, item, deliver(lambda: False))
        self._worker.submit(path, item, deliver)
        return False

    def _finish(self, path: Path, original: dict, result: GatewayResult | None,
                *, expired: bool = False) -> bool:
        if result is None or result.success is False:
            if (self.data_dir / 'outbox' / 'obsolete' / path.name).exists():
                path.unlink(missing_ok=True)
                return False
            if expired:
                # Expiry was observed but its durable marker could not be saved.
                # Never retry this question after an explicit rejection.
                self._dead_letter(path, 'question-expired')
                return False
            if result is None:
                atomic_write_json(path, original)
                return False
        attempts = original.get('attempts', 0) + 1
        item = dict(original, attempts=attempts)
        success, detail = result.success, result.detail
        now = datetime.now(timezone.utc)
        if result.recovery:
            recovered, reason = result.recovery
            self._log_delivery(item=path.name, event='recovery', recovery_success=recovered,
                               attempt=attempts, recovery='cc_connect_local_api', detail=reason)
        self._log_delivery(item=path.name, event='delivery', success=success, attempt=attempts, detail=detail)
        if success is None:
            self._dead_letter(path, 'delivery-unconfirmed')
            return False
        if success:
            item.update(delivery_state='sent', sent_at=now.isoformat())
            item.pop('next_attempt_at', None)
            if not self._persist_success(path, item):
                self._unrecorded_success = (path, item)
            return True
        delay = min(300, 5 * (2 ** min(attempts - 1, 6)))
        item.pop('delivery_state', None)
        item.update(next_attempt_at=(now + timedelta(seconds=delay)).isoformat(), last_error=detail)
        atomic_write_json(path, item)
        return False

    @property
    def scanning(self) -> bool:
        return (self._active_path() is None and
                (self._schedule.scanning or self._restoring or self._questions.cleaning))

    def flush(self, *, max_items: int = 1, scan_seconds: float | None = None) -> int:
        if max_items <= 0:
            return 0
        self._collect()
        self._questions.retry()
        if self._questions.cleaning:
            try:
                self._questions.clean_one()
            except sqlite3.Error as error:
                self._log_delivery(event='question_cleanup', detail=type(error).__name__)
        if self.settings.mode != 'cc-connect':
            return 0
        if self._active_path() is not None:
            return 0
        if self._unrecorded_success is not None:
            path, item = self._unrecorded_success
            if not self._persist_success(path, item):
                return 0
            self._unrecorded_success = None
        budget = ScanBudget(scan_seconds)
        if self._binding is None:
            self._binding = self._read_binding()
            self._restoring = bool(self._binding)
        elif self._restore_when_empty and not next(self.pending.glob('*.json'), None):
            self._restoring = True
        if self._restoring:
            self._restore_matching(budget)
            if self._restoring:
                return 0
        now = datetime.now(timezone.utc)
        stamp = self.pending.stat().st_mtime_ns
        if self._schedule.sleeping(stamp, now, self._binding):
            return 0
        entries = self._enforce_pending_limits()
        delivered = 0
        attempted = 0
        candidates = self._schedule.candidates(entries, now, stamp, self._binding, budget, self._expired)
        for path in candidates:
            if not budget.take():
                self._schedule.scanning = True
                break
            try:
                item = self._candidate(path, now)
            except OSError:
                self._schedule.postpone(path, now)
                continue  # A locked file is neither a rejection nor a corrupt payload.
            except (ValueError, TypeError, OverflowError, RecursionError):
                self._log_delivery(item=path.name, event='invalid_record', detail='通知记录无法读取。')
                os.replace(path, self.failed / path.name)
                continue
            if item is None:
                if path.exists():
                    self._schedule.postpone(path, now)
                continue
            if self._read_binding() != self._binding:
                break
            attempted += 1
            delivered += int(self._deliver(path, item))
            if self._worker is not None or attempted >= max_items or self._unrecorded_success is not None:
                break
        return delivered

    def _archive_sent(self, path: Path) -> bool:
        try:
            os.replace(path, self.sent / path.name)
            return True
        except FileNotFoundError:
            return not path.exists()
        except OSError:
            return False


def save_delivery_settings(path: Path, settings: DeliverySettings) -> None:
    atomic_write_json(path, settings.to_dict())
