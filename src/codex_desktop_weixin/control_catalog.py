"""Bounded read-only catalog for the verified local state_5 schema."""

from __future__ import annotations

import json
import re
import sqlite3
import tomllib
from contextlib import closing, nullcontext
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from control_actions import normalize_saved_queue
from project_catalog import ProjectIndex, project_label


_ROLLOUT_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)
_MAX_ALIAS_SCAN_FILES = 5000
_MAX_SESSION_META_BYTES = 1024 * 1024


class LocalCatalog:
    def __init__(self, codex_root: Path) -> None:
        self.home = codex_root
        self.path = codex_root / "state_5.sqlite"
        if not self.path.exists() and (codex_root / "sqlite/state_5.sqlite").is_file():
            self.path = codex_root / "sqlite/state_5.sqlite"
        self.global_path = codex_root / ".codex-global-state.json"
        self.queue_path = codex_root / 'queue_1.sqlite'

    def _open(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.4)
        db.execute("PRAGMA query_only=ON")
        db.row_factory = sqlite3.Row
        return db

    def _query(self, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
        with closing(self._open()) as db:
            return [dict(row) for row in db.execute(sql, params)]

    def saved_queue(self, thread_id: str) -> list[dict]:
        """Verified local saved and server queue records; remote completeness is unknown."""
        return normalize_saved_queue(self.saved_queue_rows(thread_id))

    def saved_queue_rows(self, thread_id: str) -> list[dict]:
        """Read saved UI rows and the current CLI's server queue, without writing either.

        Server rows carry explicit identity metadata because a native removal
        returns a UI projection rather than the serialized database payload.
        Cross-host rows and duplicate IDs fail closed.
        """
        value = {}
        if self.global_path.exists():
            if not 0 < self.global_path.stat().st_size <= 8 * 1024 * 1024:
                raise ValueError('desktop-state-too-large')
            value = json.loads(self.global_path.read_text(encoding='utf-8'))
        if not isinstance(value, dict):
            raise ValueError('invalid-desktop-state')
        # Missing legacy map is normal on SQLite-only installations. Do not
        # silently treat two missing sources or an invalid map as empty.
        server = self.queue_path.exists()
        queues = value.get('queued-follow-ups', {} if server else None)
        if not isinstance(queues, dict):
            raise ValueError('local-queue-unavailable')
        rows = queues.get(thread_id, [])
        if not isinstance(rows, list) or len(rows) > 200:
            raise ValueError('unsupported-local-queue')
        for row in rows:
            if (not isinstance(row, dict) or not isinstance(row.get('submission') or {}, dict)
                    or '_server_queue' in row):
                raise ValueError('invalid-queue-submission')
        if server:
            from submission_receipts import read_server_queue
            rows = rows + read_server_queue(self.queue_path, thread_id)
        normalized = normalize_saved_queue(rows)
        if len(normalized) != len(rows):
            raise ValueError('cross-host-queue')
        return json.loads(json.dumps(rows, ensure_ascii=False))

    def projects(self, *, limit: int = 50) -> list[dict[str, Any]]:
        with closing(self._open()) if self.path.exists() else nullcontext() as db:
            index = ProjectIndex(db, self.home)
            return list(index.projects.values())[:min(max(limit, 0), 50)]

    def threads(self, *, count: int = 10, search: str = "", project_id: str | None = None) -> list[dict[str, Any]]:
        return self._threads(count=count, search=search, project_id=project_id)

    def thread(self, thread_id: str) -> dict[str, Any] | None:
        rows = self._threads(count=1, thread_id=thread_id)
        return rows[0] if rows else None

    def _threads(self, *, count: int, search: str = "", project_id: str | None = None,
                 thread_id: str | None = None) -> list[dict[str, Any]]:
        clauses = ["archived=0", "source IN ('vscode','app','desktop')", "agent_role IS NULL"]
        params: list[Any] = []
        if thread_id is not None:
            clauses.append("id=?")
            params.append(thread_id)
        if search:
            clauses.append("instr(lower(coalesce(nullif(name,''),title)),lower(?))>0")
            params.append(search)
        with closing(self._open()) as db:
            db.execute("BEGIN")
            index = ProjectIndex(db, self.home)
            fields = {r[1] for r in db.execute("PRAGMA table_info(threads)")}
            project = "project_id" if "project_id" in fields else "NULL"
            recency = "coalesce(recency_at_ms,updated_at_ms)" if "recency_at_ms" in fields else "updated_at_ms"
            if project_id is not None:
                # Apply the exact same lookup before LIMIT, including overrides
                # and ambiguous directories. Never build an unbounded IN list.
                db.create_function("effective_project", 3, index.resolve)
                clauses.append(f"effective_project(id, {project}, cwd)=?")
                params.append(index.backend_id(project_id))
            params.append(min(max(count, 1), 50))
            rows = db.execute(f"""SELECT id,coalesce(nullif(name,''),nullif(title,''),'未命名对话') AS name,
                {project} AS project_id,cwd,model,reasoning_effort,approval_mode,sandbox_policy,source,agent_role,updated_at_ms
                FROM threads WHERE """ + " AND ".join(clauses) +
                f" ORDER BY {recency} DESC, id LIMIT ?", params)
            return [{**row, **index.details(row["id"], row["project_id"], row["cwd"])} for row in rows]

    def resolve_thread_id(self, thread_id: str) -> str:
        """Resolve a legacy split-rollout suffix to its stable Desktop session.

        Older monitor versions took the final UUID from a filename such as
        ``...-<session>_<rollout>.jsonl`` and put that rollout suffix in QQ
        cards.  The suffix is not a Desktop thread ID.  Resolve it only when a
        local Desktop session file proves the exact relationship; never use a
        title, recency, or a guessed replacement conversation.
        """
        if not isinstance(thread_id, str) or not thread_id:
            return thread_id
        try:
            if self.thread(thread_id) is not None:
                return thread_id
        except (OSError, sqlite3.Error, ValueError, TypeError, json.JSONDecodeError):
            # A partially initialized/fixture catalog may not have the
            # read-only state schema yet.  That must not disable the separate
            # rollout-filename proof below; native routing remains fail-closed
            # if no exact alias can be established.
            pass
        sessions = self.home / "sessions"
        if not sessions.exists():
            return thread_id
        wanted = thread_id.casefold()
        candidates: set[str] = set()
        try:
            for index, path in enumerate(sessions.rglob("*.jsonl")):
                if index >= _MAX_ALIAS_SCAN_FILES:
                    break
                ids = _ROLLOUT_UUID.findall(path.name)
                if len(ids) < 2 or ids[-1].casefold() != wanted:
                    continue
                try:
                    with path.open("rb") as stream:
                        raw = stream.readline(_MAX_SESSION_META_BYTES + 1)
                    if len(raw) > _MAX_SESSION_META_BYTES or not raw.endswith(b"\n"):
                        continue
                    record = json.loads(raw.decode("utf-8"))
                    payload = record.get("payload") if isinstance(record, dict) else None
                    canonical = payload.get("id") if isinstance(payload, dict) else None
                    if (record.get("type") != "session_meta" or not isinstance(payload, dict)
                            or payload.get("source") != "vscode"
                            or not isinstance(canonical, str)
                            or canonical.casefold() != ids[0].casefold()):
                        continue
                    candidates.add(canonical)
                except (OSError, UnicodeDecodeError, json.JSONDecodeError, AttributeError):
                    continue
        except OSError:
            return thread_id
        return next(iter(candidates)) if len(candidates) == 1 else thread_id

    def models(self) -> dict[str, Any]:
        """Read the configured catalog, never substitute a hard-coded model list.

        This is discovery metadata, not an entitlement or inference guarantee.
        Cache-only installations must have a recent native cache.
        """
        config_path = self.home / "config.toml"
        config = tomllib.loads(config_path.read_text(encoding="utf-8"))
        configured = config.get("model_catalog_json")
        profile = config.get("profile")
        if profile:
            if not isinstance(profile, str) or Path(profile).name != profile or "/" in profile or "\\" in profile:
                raise ValueError("unsupported-model-profile")
            profile_path = self.home / (profile + ".config.toml")
            if not profile_path.exists():
                raise ValueError("model-profile-unavailable")
            extra = tomllib.loads(profile_path.read_text(encoding="utf-8"))
            configured = extra.get("model_catalog_json", configured)
        path = Path(configured) if isinstance(configured, str) and configured else self.home / "models_cache.json"
        if not path.is_absolute():
            raise ValueError("relative-model-catalog")
        if not 0 < path.stat().st_size <= 8 * 1024 * 1024:
            raise ValueError("model-catalog-too-large")
        value = json.loads(path.read_text(encoding="utf-8"))
        if not configured:
            stamp = datetime.fromisoformat(value["fetched_at"].replace("Z", "+00:00"))
            age = (datetime.now(timezone.utc) - stamp).total_seconds()
            if not 0 <= age <= 86400:
                raise ValueError("stale-model-catalog")
        raw = value.get("models")
        if not isinstance(raw, list) or not raw or len(raw) > 200:
            raise ValueError("unsupported-model-catalog")
        options = []
        for row in raw:
            if not isinstance(row, dict) or not isinstance(row.get("supported_reasoning_levels", []), list):
                raise ValueError("invalid-model-option")
            if row.get("visibility") == "hide":
                continue
            model = row.get("slug")
            efforts = [x.get("effort") for x in row.get("supported_reasoning_levels", []) if isinstance(x, dict)]
            if not isinstance(model, str) or not model or not efforts or not all(isinstance(x, str) and x for x in efforts):
                raise ValueError("invalid-model-option")
            options.append({"model": model, "name": str(row.get("display_name") or model), "efforts": efforts})
        if not options or len({x['model'] for x in options}) != len(options):
            raise ValueError("ambiguous-model-catalog")
        return {"source": "已配置的模型目录" if configured else "近期原生模型缓存", "options": options}

    @staticmethod
    def label(row: dict[str, Any]) -> str:
        project = project_label(row)
        title = str(row.get("name") or "未命名对话").replace("\n", " ")[:80]
        return f"［{project}］{title}"
