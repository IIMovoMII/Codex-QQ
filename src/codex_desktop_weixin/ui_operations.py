"""Durable UI receipts. Request payloads (including secrets) are never stored."""
from __future__ import annotations
import hashlib
import json
import sqlite3
import time
from pathlib import Path
from contextlib import contextmanager
from collections.abc import Callable, Iterable


# The operation id must survive a restart. These actions cannot leave a
# partially switched installation, gateway or binding.
_NON_BLOCKING = {
    "patch_preferences", "begin_update", "open_codex", "open_known_folder",
    "open_allowed_url", "export_diagnostics",
}
_STATUS = "CASE WHEN json_valid(response) THEN json_extract(response,'$.status') END"
_ACTIVE = f"{_STATUS} IS NOT 'unknown'"


class OperationConflict(ValueError):
    pass


def _interrupted(operation: str) -> dict:
    return {"requestId": operation, "operationId": operation, "status": "unknown",
            "preview": False, "errorCode": "operation_interrupted_check_result"}


class OperationJournal:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=2)
        try:
            db.execute("CREATE TABLE IF NOT EXISTS operations (id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, "
                       "started REAL NOT NULL, response TEXT)")
            # Legacy writers still use INSERT INTO operations VALUES (?,?,?,?).
            # Keep expired/unknown history off the hot path without moving IDs.
            db.execute("CREATE TABLE IF NOT EXISTS setup_inflight (id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL)")
            db.execute("CREATE INDEX IF NOT EXISTS operations_pending ON operations(id) WHERE response IS NULL")
            db.execute(f"CREATE INDEX IF NOT EXISTS operations_active ON operations(started) WHERE {_ACTIVE}")
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def fingerprint(command: str, params: dict) -> str:
        return hashlib.sha256(json.dumps([command, params], sort_keys=True, ensure_ascii=False,
                                         separators=(",", ":")).encode()).hexdigest()

    def begin(self, operation: str, command: str, params: dict, *, setup=False) -> dict | None:
        fingerprint = self.fingerprint(command, params)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT fingerprint,response FROM operations WHERE id=?", (operation,)).fetchone()
            if row:
                if row[0] != fingerprint:
                    raise OperationConflict("operation_id_reused")
                return json.loads(row[1]) if row[1] else _interrupted(operation)
            cutoff = time.time() - 30 * 86400
            # Unknown replies are still returned on replay, but filling the
            # journal with them must not disable preferences or an update.
            db.execute(f"DELETE FROM operations WHERE {_ACTIVE} AND started<? AND {_STATUS}='confirmed'", (cutoff,))
            if db.execute(f"SELECT count(*) FROM operations WHERE {_ACTIVE}").fetchone()[0] >= 4096:
                raise OperationConflict("operation_journal_full")
            initial = json.dumps(_interrupted(operation)) if command in _NON_BLOCKING else None
            db.execute("INSERT INTO operations VALUES (?,?,?,?)",
                       (operation, fingerprint, time.time(), initial))
            if setup:
                db.execute("INSERT INTO setup_inflight VALUES (?,?)", (operation, fingerprint))
        return None

    def arm_update(self, operation: str, params: dict, publish: Callable[[], None], *, defer: bool = False) -> None:
        """Serialize staging, shutdown and recovery on the original reservation."""
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT 1 FROM operations WHERE id=? AND fingerprint=? AND response=? "
                "AND NOT EXISTS (SELECT 1 FROM operations WHERE response IS NULL)",
                (operation, self.fingerprint("begin_update", params), json.dumps(_interrupted(operation)))).fetchone()
            if row is None:
                raise OperationConflict("update_reservation_conflict")
            publish()
            if not defer:
                db.execute("UPDATE operations SET response=NULL WHERE id=?", (operation,))

    def recover_preflight(self, operation: str, params: dict, abandon: Callable[[], None]) -> bool:
        """Exclude shutdown authorization while reconciling a preparation."""
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT 1 FROM operations WHERE id=? AND fingerprint=? AND response=?",
                (operation, self.fingerprint("begin_update", params),
                 json.dumps(_interrupted(operation)))).fetchone()
            if row is None:
                return False
            abandon()
            return True

    def finish_update(self, operation: str, params: dict, response: dict, *,
                      current: Callable[[], bool], publish: Callable[[], None]) -> bool:
        """A result may close only its own armed intent, once.

        Commit the reply first. If the marker cannot be replaced, startup can
        repeat only that same publication, never the installation.
        """
        encoded = json.dumps(response, ensure_ascii=False, separators=(",", ":"))
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT response FROM operations WHERE id=? AND fingerprint=?",
                             (operation, self.fingerprint("begin_update", params))).fetchone()
            if not row or row[0] not in (None, encoded) or not current():
                return False
            if row[0] is None:
                db.execute("UPDATE operations SET response=? WHERE id=?", (encoded, operation))
                db.commit()
                db.execute("BEGIN IMMEDIATE")
                if not current():
                    return False
            publish()
            return True

    def finish(self, operation: str, response: dict):
        with self._connect() as db:
            db.execute("UPDATE operations SET response=? WHERE id=?",
                       (json.dumps(response, ensure_ascii=False, separators=(",", ":")), operation))
            db.execute("DELETE FROM setup_inflight WHERE id=?", (operation,))

    def get(self, operation: str) -> dict:
        with self._connect() as db:
            row = db.execute("SELECT response FROM operations WHERE id=?", (operation,)).fetchone()
        if row and row[0]:
            return json.loads(row[0])
        return {"operationId": operation, "status": "unknown", "preview": False,
                "errorCode": "operation_interrupted_check_result" if row else "operation_not_found"}

    def reconcile_startup(self, known: Iterable[tuple[str, dict]]) -> None:
        """Resolve tracked setup and proven legacy reservations after host recovery.

        Keep the legacy four-column table and the original request identifiers.
        Never infer an operation from its age or from the lack of an installer file.
        """
        if not self.path.is_file():
            return
        fingerprints = {self.fingerprint(command, params) for command, params in known}
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            # The host has already reconciled the live configuration and isolated drafts.
            # Preserve the unknown reply. Never replay a setup request or infer an old one's type.
            rows = db.execute("SELECT o.id, o.fingerprint, s.id FROM operations o "
                              "LEFT JOIN setup_inflight s ON o.id=s.id AND o.fingerprint=s.fingerprint "
                              "WHERE o.response IS NULL")
            matches = [(json.dumps(_interrupted(ident)), ident, fingerprint)
                       for ident, fingerprint, setup in rows if setup or fingerprint in fingerprints]
            db.execute("DELETE FROM setup_inflight")
            db.executemany("UPDATE operations SET response=? "
                           "WHERE id=? AND fingerprint=? AND response IS NULL", matches)

    def has_unresolved(self) -> bool:
        with self._connect() as db:
            return db.execute("SELECT 1 FROM operations WHERE response IS NULL LIMIT 1").fetchone() is not None
