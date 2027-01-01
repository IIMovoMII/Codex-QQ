from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from errors import redact_error_text
from project_catalog import ProjectIndex, project_label


@dataclass(frozen=True)
class ThreadMetadata:
    title: str = ""
    cwd: str = ""
    project_name: str = ""


class ThreadMetadataResolver:
    """Read display-only thread metadata without writing Codex databases."""

    def __init__(self, codex_home: Path) -> None:
        self.home = codex_home
        self.database_paths = [codex_home / "state_5.sqlite", codex_home / "sqlite" / "state_5.sqlite"]

    def resolve(self, session_id: str) -> ThreadMetadata:
        for path in self.database_paths:
            if not path.exists():
                continue
            try:
                connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.2)
                try:
                    connection.execute("BEGIN")
                    fields = {r[1] for r in connection.execute("PRAGMA table_info(threads)")}
                    if "id" not in fields:
                        continue
                    columns = ",".join(key if key in fields else "NULL" for key in
                                       ("name", "title", "first_user_message", "cwd", "project_id"))
                    row = connection.execute(f"SELECT {columns} FROM threads WHERE id=? LIMIT 1",
                                             (session_id,)).fetchone()
                    project = ""
                    if row:
                        try:
                            info = ProjectIndex(connection, self.home).details(session_id, row[4], row[3])
                            project = project_label(info)
                        except (OSError, sqlite3.Error, ValueError, TypeError):
                            # A stale project index must never suppress the notification.
                            pass
                finally:
                    connection.close()
            except (sqlite3.Error, OSError):
                continue
            if row:
                preferred = next((value for value in row[:3] if isinstance(value, str) and value.strip()), "")
                return ThreadMetadata(
                    title=redact_error_text(preferred.strip(), limit=48) if preferred else "",
                    cwd=str(row[3] or ""),
                    project_name=project,
                )
        return ThreadMetadata()
