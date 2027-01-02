"""Bounded metadata projections. Never expose message bodies or raw gateway logs."""
from __future__ import annotations
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import itertools
import json
import os
import time
from datetime import datetime
from pathlib import Path


def _project_notice(path, folder, item_state):
    item = json.loads(path.read_text(encoding="utf-8"))
    delivery_state = item.get('delivery_state')
    if delivery_state in ('sent', 'unknown', 'failed', 'terminated'):
        item_state = delivery_state
    if folder == 'dead-letter' and delivery_state == 'sending':
        item_state = 'unknown'  # Interrupted before the annotation was written.
    note = item.get("notification", item)
    created = note.get("created_at")
    timestamp = datetime.fromisoformat(created.replace("Z", "+00:00")) if isinstance(created, str) else None
    if timestamp is None or timestamp.tzinfo is None:
        return None
    local = timestamp.astimezone()
    raw_state = str(note.get("state", ""))
    event = "error" if raw_state in ("failed", "error") else "complete" if raw_state in ("completed", "complete") else "attention"
    timeline = [{"time": local.strftime("%Y-%m-%d %H:%M:%S"), "label": "通知已生成", "icon": "file"}]
    sent = item.get("sent_at")
    if item_state == "sent" and isinstance(sent, str):
        timeline.append({"time": datetime.fromisoformat(sent.replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d %H:%M:%S"),
                         "label": "平台确认发送", "icon": "send"})
    target = "已配置通知会话"
    hold = {}
    if folder == 'dead-letter' and item_state == 'unknown':
        target = '发送结果待核对'
    elif folder == "held":
        target = "原绑定待核对" if item.get("recipient") else "缺少绑定信息"
        hold = {"holdReason": "original_binding" if item.get("recipient") else "missing_binding"}
    return timestamp.timestamp(), {
        **hold, "id": path.name, "time": local.strftime("%m-%d %H:%M"), "event": event,
        "title": {"complete": "任务完成", "error": "任务出错", "attention": "需要处理"}[event],
        "target": target, "state": item_state, "timeline": timeline,
    }


def _read_notice(entry):
    key, path, state = entry
    try:
        return key, _project_notice(Path(path), key[0], state)
    except (OSError, ValueError, TypeError, AttributeError, OverflowError):
        return key, None


def _read_index(data: Path, cache, incremental: bool):
    # Reuse only the public projection. A move is a change of delivery state.
    previous = cache or {}
    current = {}
    changed = []
    locations = (("pending", "pending"), ("held", "unknown"), ("failed", "failed"),
                 ("dead-letter", "terminated"), ("sent", "sent"))
    for folder, state in locations:
        try:
            files = os.scandir(data / "outbox" / folder)
        except FileNotFoundError:
            continue
        with files:
            for file in itertools.islice((f for f in files if f.name.lower().endswith('.json')), 5000):
                try:
                    stat = file.stat(follow_symlinks=False)
                    if stat.st_size > 256 * 1024 or file.is_symlink():
                        continue
                except OSError:
                    continue
                key = (folder, file.name, stat.st_mtime_ns, stat.st_size)
                if key in previous:
                    current[key] = previous[key]
                else:
                    changed.append((key, file.path, state))

    # Cold Windows reads can dominate startup. Keep pending work bounded.
    remaining = incremental and cache is not None and len(changed) > 32
    if remaining:
        # Yield the command pipe to listener controls between batches. File times
        # are a read priority only, the final order always uses event timestamps.
        changed.sort(key=lambda entry: entry[0][2], reverse=True)
        changed = changed[:32]
    if len(changed) < 4:
        current.update(map(_read_notice, changed))
    else:
        with ThreadPoolExecutor(max_workers=4) as pool:
            for start in range(0, len(changed), 64):
                current.update(pool.map(_read_notice, changed[start:start + 64]))
    first_batch = not previous
    if cache is not None:
        cache.clear()
        cache.update(current)
        if remaining and not first_batch:
            return None
        if not remaining:
            for key, row in current.items():
                if row is None:
                    del cache[key]  # Retry a transient failure on the next refresh.

    entries = {}
    for key, row in current.items():
        if row and (key[1] not in entries or key[0] == "sent"):
            entries[key[1]] = row
    return entries.values(), remaining


def notifications(data: Path, *, offset=0, limit=200, cache=None, incremental=False,
                  days=0, event='all', category='all'):
    if not isinstance(offset, int) or not isinstance(limit, int) or offset < 0 or not 1 <= limit <= 200:
        raise ValueError("notification_page_invalid")
    if days not in (0, 1, 7):
        raise ValueError("notification_range_invalid")

    batch = _read_index(data, cache, incremental)
    if batch is None:
        return {"loading": True}
    entries, remaining = batch
    if remaining and offset:
        return {"loading": True}
    now = time.time()
    scoped = [(stamp, row) for stamp, row in entries
              if (not days or stamp > now - days * 86400)
              and (event == 'all' or row['event'] == event)]
    # Tabs count the whole time/event scope, including matches beyond this page.
    counts = Counter(row['state'] for _, row in scoped)
    matches = [(stamp, row) for stamp, row in scoped
               if category == 'all' or row['state'] == category
               or (category == 'review' and row['state'] in ('unknown', 'failed'))]
    matches.sort(key=lambda item: (item[0], item[1]['id']), reverse=True)
    rows = [{**row, "ageDays": max(0, now - stamp) / 86400} for stamp, row in matches[offset:offset+limit]]
    if remaining:
        return {"loading": True, "deliveries": rows}
    return {"deliveries": rows, "total": len(matches), "hasMore": offset + limit < len(matches),
            "available": len(entries),
            "counts": {"all": len(scoped), "review": counts["unknown"] + counts["failed"],
                       "pending": counts["pending"], "sent": counts["sent"], "terminated": counts["terminated"]}}


def logs(data: Path):
    # Only allowlisted structured lifecycle fields; no arbitrary text redaction
    # heuristic is trusted with credentials, transcript or personal paths.
    rows = []
    for filename, component in (("app.jsonl", "assistant"), ("desktop-events.jsonl", "assistant")):
        path = data / "logs" / filename
        try:
            with path.open("rb") as stream:
                stream.seek(max(0, path.stat().st_size - 64*1024))
                lines = stream.read(64*1024).decode("utf-8", errors="replace").splitlines()[-100:]
            for line in lines:
                try:
                    value = json.loads(line)
                    event = value.get("event", "")
                    if event not in {"ready", "stopped", "monitor-error", "runtime_start_failed", "service_error"}:
                        continue
                    at = value.get("at")
                    if not isinstance(at, (int, float)): continue
                    rows.append({"time": datetime.fromtimestamp(at).astimezone().strftime("%m-%d %H:%M:%S"),
                                 "component": component, "level": "ERROR" if "error" in event or "failed" in event else "INFO",
                                 "text": {"ready": "正式助手启动就绪", "stopped": "助手已停止",
                                          "monitor-error": "监听器异常，请运行诊断", "runtime_start_failed": "助手启动失败",
                                          "service_error": "本机服务异常"}[event]})
                except (ValueError, TypeError, AttributeError):
                    continue
        except OSError: pass
    return rows[-100:]
