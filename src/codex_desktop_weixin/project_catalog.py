"""Read-only project lookup shared by QQ cards and Desktop notifications."""
from __future__ import annotations

import json
import ntpath
import sqlite3
from pathlib import Path, PureWindowsPath

from errors import redact_error_text


def project_label(row: dict) -> str:
    if row.get("project_name"):
        return redact_error_text(str(row["project_name"]), limit=40)
    return "项目待确认" if row.get("project_unknown") else "无项目"


def _directory(value: object) -> str:
    """Compare complete local paths without touching the filesystem or network."""
    if not isinstance(value, str) or not value or "\0" in value:
        return ""
    path = ntpath.normcase(value)
    if path.startswith("\\\\?\\unc\\"):
        path = "\\\\" + path[8:]
    elif path.startswith("\\\\?\\"):
        path = path[4:]
    if path.startswith("\\\\.\\") or not PureWindowsPath(path).is_absolute():
        return ""
    return ntpath.normpath(path).rstrip("\\")


class ProjectIndex:
    """Keys use backend IDs. Preserve Desktop IDs for existing QQ project cards."""

    def __init__(self, db: sqlite3.Connection | None, home: Path):
        path = home / ".codex-global-state.json"
        state = {}
        if path.exists():
            if not 0 < path.stat().st_size <= 8 * 1024 * 1024:
                raise ValueError("desktop-state-too-large")
            state = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(state, dict):
            raise ValueError("invalid-desktop-state")
        local = state.get("local-projects", {})
        self.assignments = state.get("thread-project-assignments", {})
        self.hosts = state.get("thread-project-membership-host-ids", {})
        mappings = state.get("app-server-project-id-by-legacy-project-id-by-host", {})
        excluded = state.get("projectless-thread-ids", [])
        if not isinstance(excluded, list) or not all(isinstance(x, dict) for x in
                                                    (local, self.assignments, self.hosts, mappings)):
            raise ValueError("invalid-project-state")
        self.projectless = set(excluded)
        self.aliases = mappings.get("local:" + str(home))
        if self.aliases is None:
            normalized = _directory(str(home))
            matches = [v for k, v in mappings.items() if k.startswith("local:") and normalized
                       and _directory(k[6:]) == normalized]
            self.aliases = matches[0] if len(matches) == 1 else {}
        if not isinstance(self.aliases, dict) or not all(isinstance(v, str) and v for v in self.aliases.values()):
            raise ValueError("invalid-project-mapping")
        self.projects: dict[str, dict] = {}
        self.roots: dict[str, str | None] = {}
        self.complete = True
        for item in local.values():
            if isinstance(item, dict):
                self._add(item.get("id"), item.get("name"), item.get("rootPaths") or [])
        # A nonempty legacy file may omit newly registered projects. Load all
        # roots before applying the display limit so shared paths stay ambiguous.
        if db is None:
            return
        tables = {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('projects','project_roots')")}
        if "projects" not in tables:
            return
        if "project_roots" in tables:
            rows = db.execute("""SELECT p.id,p.name,r.path FROM projects p
                LEFT JOIN project_roots r ON r.project_id=p.id
                ORDER BY p.position,p.updated_at_ms DESC,p.id,r.position LIMIT 4097""")
        else:
            rows = db.execute("SELECT id,name,NULL FROM projects LIMIT 4097")
        for i, (ident, name, root) in enumerate(rows):
            if i == 4096:
                self.complete = False
                self.roots.clear()  # Partial root data cannot establish uniqueness.
                break
            self._add(ident, name, [root])

    def backend_id(self, ident: str) -> str:
        return self.aliases.get(ident, ident)

    def _add(self, ident: str, name: str, roots: list) -> None:
        if not isinstance(ident, str) or not ident or not isinstance(name, str) or not name.strip():
            return
        key = self.backend_id(ident)
        project = self.projects.setdefault(key, {"id": ident, "backend_id": key, "name": name, "cwd": ""})
        if not isinstance(roots, list):
            return
        for root in roots:
            directory = _directory(root)
            if directory:
                if not project["cwd"]:
                    project["cwd"] = root
                if self.roots.setdefault(directory, key) != key:
                    self.roots[directory] = None

    def resolve(self, thread_id: str, project_id: str | None, cwd: str) -> str | None:
        if thread_id in self.projectless or self.hosts.get(thread_id, "local") != "local":
            return None
        if thread_id in self.assignments:
            assignment = self.assignments[thread_id]
            if not isinstance(assignment, dict) or assignment.get("projectKind") != "local":
                return None
            project_id = assignment.get("projectId")
            if not isinstance(project_id, str) or not project_id:
                return None
        if project_id:
            return self.backend_id(project_id)
        return self.roots.get(_directory(cwd))

    def details(self, thread_id: str, project_id: str | None, cwd: str) -> dict:
        key = self.resolve(thread_id, project_id, cwd)
        project = self.projects.get(key)
        if project:
            return {"project_id": project["id"], "project_backend_id": key, "project_name": project["name"],
                    "project_inferred": not project_id and thread_id not in self.assignments}
        unknown = thread_id not in self.projectless and (
            not self.complete or key is not None or thread_id in self.assignments or self.hosts.get(thread_id, "local") != "local"
            or _directory(cwd) in self.roots)
        return {"project_id": key, "project_name": None, "project_unknown": unknown}
