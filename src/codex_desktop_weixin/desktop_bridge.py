"""Bounded JSON-lines bridge for the Tauri desktop host."""
from __future__ import annotations

import json
import os
import subprocess
import sqlite3
import sys
import time
import threading
from collections import OrderedDict
from contextlib import ExitStack, contextmanager, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

PACKAGE_DIR = Path(__file__).resolve().parent
if str(PACKAGE_DIR) not in sys.path:
    sys.path.insert(0, str(PACKAGE_DIR))

from installer import (hook_install_status, install_hooks,
                       managed_hooks_need_path_update, update_managed_hook_paths)
from launcher import (cc_connect_api_status, read_cc_connect_pid, read_monitor_pid,
                      request_stop)
from notifier import DeliverySettings
from resident_app import ResidentApplication, RUN_KEY, RUN_VALUE
from runtime_io import acquire_file_lock, atomic_write_json
from desktop_migration import (MigrationError, legacy_launcher_path,
                               migration_required, migrate_paths, recover_paths)
from ui_operations import OperationJournal, OperationConflict
from setup_service import SetupService
from desktop_status import codex_connection_status, qq_connection_status
from native_app_tools import NativeAppTools
from desktop_views import notifications, logs
from configuration_service import ConfigurationService, QQConfiguration, select_qq, selected
from config_transaction import digest
from desktop_startup import StartupService
from desktop_login import LoginEvidence
from desktop_update import UpdateReceipt
from desktop_preferences import PreferenceError, patch_preferences, read_preferences, saved_ui_patches

ALLOWED_URLS = ("https://q.qq.com/", "https://bot.q.qq.com/wiki/", "https://github.com/IIMovoMII/Codex-QQ/releases")
PROTOCOL_VERSION = 1
MAX_FRAME_BYTES = 1024 * 1024
SETUP_COMMANDS = frozenset({
    "get_setup_state", "prepare_files", "robot_ready", "begin_pairing", "edit_pairing",
    "pause_pairing", "cancel_pairing", "complete_binding", "advance_setup", "begin_rebind", "commit_config_change",
})
SUPPORTED_COMMANDS = SETUP_COMMANDS | frozenset({
    "get_snapshot", "check_connections", "start_runtime", "stop_runtime",
    "restart_runtime", "set_startup", "repair_startup", "patch_preferences",
    "install_hooks", "send_test_message", "record_user_confirmation", "recover_setup", "run_checks",
    "check_update", "download_update", "apply_update", "begin_update", "fail_update", "shutdown", "get_operation",
    "list_notifications", "list_logs",
    "export_diagnostics", "open_codex", "open_known_folder", "open_allowed_url", "host_ready",
    "get_update_guard", "get_update_storage", "clean_update_storage",
})

# Reads always reflect current state. Never accumulate old notification pages.
QUERIES = {
    "get_update_guard", "get_operation", "get_update_storage",
    "get_snapshot", "check_connections", "run_checks", "get_setup_state",
    "list_notifications", "list_logs",
}
SESSION_COMMANDS = QUERIES | {
    "shutdown", "host_ready",
    # Finishes the original install. A second reservation could itself be
    # interrupted or fail when the last slot was used by the install.
    "fail_update",
}
STARTUP_APPROVED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"


class BridgeError(Exception):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def validate_request(value: Any) -> tuple[str, str, dict[str, Any]]:
    if not isinstance(value, dict) or value.get("version") != PROTOCOL_VERSION:
        raise BridgeError("protocol_version_invalid")
    request_id = value.get("requestId")
    command = value.get("command")
    params = value.get("params", {})
    if not isinstance(request_id, str) or not 1 <= len(request_id) <= 128:
        raise BridgeError("request_id_invalid")
    if not isinstance(command, str) or command not in SUPPORTED_COMMANDS:
        raise BridgeError("command_not_allowed")
    if not isinstance(params, dict):
        raise BridgeError("params_invalid")
    return request_id, command, params


class DesktopBridge:
    def __init__(self, codex_home: Path, data_dir: Path, startup_executable: Path,
                 *, app_factory: Callable[[Path, Path], ResidentApplication] = ResidentApplication,
                 now: Callable[[], float] = time.time, login_start: bool = False) -> None:
        self.codex_home = codex_home.expanduser().resolve()
        self.data_dir = data_dir.expanduser().resolve()
        self.startup_executable = startup_executable.resolve()
        self.app_factory = app_factory
        self.now = now
        self.app: ResidentApplication | None = None
        self._replies: OrderedDict[tuple[str, str], dict[str, Any]] = OrderedDict()
        self._notification_cache = {}
        self.operations = OperationJournal(self.data_dir / "state/ui-operations.sqlite3")
        self.preference_path = self.data_dir / "ui-preferences.json"
        self._app_tools = NativeAppTools(hint_path=self.data_dir / 'state/native-app-tools.json')
        self._codex_observed = float('-inf')
        self._codex_status = "unknown"
        self._auto_start = False
        self._resume_listener = False
        self._closed = False
        # A late update stop is the only asynchronous bridge transition.
        # Serialize its completion with host commands, including shutdown.
        self._commands = threading.RLock()
        self._pending_resume: threading.Thread | None = None
        self.packaged, self.gateway_path, self.python_path, self.backend_path = self._package_paths()
        self.setup = SetupService(self.backend_path.parent, self.data_dir, self.gateway_path)
        self.startup_service = StartupService(self.data_dir, self.startup_executable)
        self.login_evidence = LoginEvidence(self.data_dir, self.startup_executable)
        self.login_start = login_start
        self.update_receipt = UpdateReceipt(self.data_dir, self.startup_executable, self.operations)
        self.configuration = ConfigurationService(self.backend_path.parent, self.data_dir, self.gateway_path)

    def handle(self, request: Any) -> dict[str, Any]:
        with self._commands:
            return self._handle(request)

    def _handle(self, request: Any) -> dict[str, Any]:
        try:
            request_id, command, params = validate_request(request)
        except BridgeError as error:
            return {"status": "unknown", "preview": False, "errorCode": error.code}

        # A host handshake initializes this service, never a previous process.
        mutation = command not in SESSION_COMMANDS
        try:
            if mutation:
                cached = self.operations.begin(request_id, command, params, setup=command in SETUP_COMMANDS)
            elif command in QUERIES:
                cached = None
            else:
                cached = self._replies.get((command, request_id))
        except (OperationConflict, OSError, ValueError, sqlite3.Error) as error:
            return {"requestId": request_id, "operationId": request_id, "status": "unknown",
                    "preview": False, "errorCode": str(error) if isinstance(error, OperationConflict) else "operation_journal_unavailable"}
        if cached is not None:
            return cached

        response: dict[str, Any] = {
            "requestId": request_id,
            "operationId": request_id,
            "status": "confirmed",
            "preview": False,
        }
        try:
            data = self._dispatch(command, params, request_id)
            if data is not None:
                response["data"] = data
        except BridgeError as error:
            response.update(status="unknown", errorCode=error.code)
        except (OSError, ValueError, RuntimeError, TypeError, KeyError, sqlite3.Error):
            response.update(status="unknown", errorCode="operation_not_confirmed")

        # Keep the original reservation until a matching shutdown arms it.
        prepared = (command == 'begin_update' and response['status'] == 'confirmed'
                    and response.get('data', {}).get('update', {}).get('status') == 'prepared')
        if mutation and not prepared:
            try:
                self.operations.finish(request_id, response)
            except (OSError, ValueError, sqlite3.Error):
                response.update(status="unknown", errorCode="operation_receipt_not_saved")
        if not mutation and command not in QUERIES:
            self._replies[command, request_id] = response
            while len(self._replies) > 8:
                self._replies.popitem(last=False)
        return response

    def _dispatch(self, command: str, params: dict[str, Any], operation_id: str = '') -> dict[str, Any] | None:
        if command == 'begin_update':
            if not self.packaged:
                raise BridgeError('installed_application_required')
            return self._begin_update(operation_id, params)
        if command == 'fail_update':
            self.update_receipt.fail(params.get('operationId'))
            return {'update': {'status': 'failed'}}
        if command in ("get_update_storage", "clean_update_storage"):
            if not self.packaged:
                raise BridgeError("installed_application_required")
            return {"storage": self.update_receipt.storage(clean=command == "clean_update_storage")}
        if command == "get_update_guard":
            return {"guard": self._update_guard()}
        if command == "host_ready":
            return self._recover_host(params)
        if command == "get_operation":
            operation = params.get("operationId")
            if not isinstance(operation, str) or not 1 <= len(operation) <= 128:
                raise BridgeError("request_id_invalid")
            return {"operation": self.operations.get(operation)}
        if command in SETUP_COMMANDS:
            return self._setup_command(command, params)
        if command in ("get_snapshot", "check_connections"):
            return {"snapshot": self.snapshot(refresh_codex=command == "check_connections", auto_start=True),
                    "preferences": self.preferences()}
        if command == "list_notifications":
            return notifications(self.data_dir, offset=params.get("offset", 0),
                                 limit=params.get("limit", 200), cache=self._notification_cache,
                                 incremental=params.get("incremental") is True,
                                 days=params.get("days", 0), event=params.get("event", "all"),
                                 category=params.get("category", "all"))
        if command == "list_logs":
            return {"logs": logs(self.data_dir)}
        if command == "export_diagnostics":
            value = {"version": 1, "checks": self._checks()["checks"], "logs": logs(self.data_dir)}
            target = self.data_dir / "diagnostics" / ("diagnostics-" + datetime.now().strftime("%Y%m%d-%H%M%S") + ".json")
            atomic_write_json(target, value)
            return {"exportPath": str(target)}
        if command == "open_codex":
            from launcher import CODEX_APP_TARGET
            subprocess.Popen(["explorer.exe", CODEX_APP_TARGET], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), close_fds=True)
            return {"opened": True}
        if command == "open_known_folder":
            name = params.get("folder")
            path = Path(self._settings().data_dir) if name == "qq" else self._known_folders().get(name)
            if path is None or not path.is_absolute() or not path.is_dir():
                raise BridgeError("folder_unavailable")
            os.startfile(path)
            return {"opened": True}
        if command == "open_allowed_url":
            import webbrowser
            url = params.get("url")
            if url not in ALLOWED_URLS:
                raise BridgeError("url_not_allowed")
            webbrowser.open(url)
            return {"opened": True}
        if command in ("send_test_message", "record_user_confirmation"):
            return self._test_message(command, params)
        if command in ("start_runtime", "stop_runtime", "restart_runtime"):
            if self.configuration.candidate and self.configuration.candidate.child is not None:
                raise BridgeError("rebind_in_progress")
            if command != "start_runtime":
                self._stop_runtime()
            if command != "stop_runtime":
                self._start_runtime()
            return {"snapshot": self.snapshot()}
        if command in ("set_startup", "repair_startup"):
            enabled = True if command == "repair_startup" else params.get("enabled")
            if not isinstance(enabled, bool):
                raise BridgeError("startup_value_invalid")
            if enabled:
                self._ensure_startup(legacy_launcher_path(self.data_dir))
            else:
                self.startup_service.set(False)
            snapshot = self.snapshot()
            if (not snapshot["startupConfiguredVerified"] or snapshot["startup"] != enabled
                    or (enabled and not snapshot["startupEnabled"])):
                raise BridgeError("startup_readback_failed")
            return {"snapshot": snapshot}
        if command == "patch_preferences":
            try:
                return {"preferences": patch_preferences(self.preference_path, params)}
            except PreferenceError as error:
                raise BridgeError(str(error)) from error
        if command == "install_hooks":
            if not (self.codex_home / "config.toml").is_file():
                raise BridgeError("codex_config_missing")
            install_hooks(self.codex_home, self._cli_path(), data_dir=self.data_dir)
            return {"snapshot": self.snapshot()}
        if command == "recover_setup":
            if any((self.data_dir / name).exists() for name in ('setup-pending.json', 'setup-reset.json')):
                return {"setup": self.setup.recover(), "snapshot": self.snapshot()}
            return self._migrate_install()
        if command == "run_checks":
            return self._checks()
        if command == "shutdown":
            self.close()
            if self.app is not None:
                raise BridgeError("runtime_stop_not_confirmed")
            if "updateOperationId" in params:
                from update_guard import local_blocker
                operation = params["updateOperationId"]
                with self._runtime_slot() as released:
                    if not released or local_blocker(self.data_dir, self.operations):
                        raise BridgeError("update_shutdown_blocked")
                    self.update_receipt.authorize(operation)
                return {"stopped": True, "updateOperationId": operation}
            return {"stopped": True}
        raise BridgeError("capability_not_implemented")

    def _setup_state(self) -> dict:
        return self.configuration.state() if self.configuration.pending else self.setup.state()

    def _setup_command(self, command: str, params: dict) -> dict:
        if command == "get_setup_state":
            return {"setup": self._setup_state()}
        if command == "advance_setup":
            if self.configuration.pending:
                raise BridgeError("rebind_in_progress")
            if not read_monitor_pid(self.data_dir, require_ready=True):
                raise BridgeError("runtime_not_ready")
            if params.get("step") == 6:
                deadline = time.monotonic() + 25
                while qq_connection_status(self.data_dir) != "ready":
                    if time.monotonic() >= deadline:
                        raise BridgeError("formal_qq_connection_pending")
                    time.sleep(0.25)
            self.setup.advance(params.get("step"))
        elif command == "commit_config_change":
            self._change_credentials(params)
        else:
            try:
                self._pairing(command, params)
            except (ValueError, OSError, RuntimeError) as error:
                if str(error) == "rebind_config_changed_preserved":
                    raise BridgeError(str(error)) from None
                raise BridgeError("setup_step_failed_check_diagnostics") from None
        return {"setup": self._setup_state(), "snapshot": self.snapshot()}

    def _pause_listener(self) -> None:
        running = read_monitor_pid(self.data_dir, require_ready=True) is not None
        if self.app is not None or running:
            self._stop_runtime()
        elif not self._runtime_released():
            raise BridgeError("runtime_stop_not_confirmed")
        self._resume_listener |= running

    def _restore_listener(self) -> None:
        if self._resume_listener:
            self._resume_listener = False
            if self.configuration.transaction.marker.exists():
                raise BridgeError("configuration_recovery_required")
            try:
                self._start_runtime()
            except BridgeError as error:
                raise BridgeError("listener_restore_failed") from error

    def _pairing(self, command: str, params: dict) -> None:
        config = self.configuration
        if command == "begin_rebind":
            if config.pending:
                raise BridgeError("rebind_in_progress")
            self._pause_listener()
            try:
                config.begin(params)
            except Exception:
                config.cancel()
                self._restore_listener()
                raise BridgeError("binding_candidate_failed_original_preserved") from None
        elif command in ("pause_pairing", "cancel_pairing"):
            self.setup.close()
            if command == "pause_pairing":
                config.pause()
            else:
                config.cancel()
            self._restore_listener()
        elif config.pending and not config.candidate:
            raise BridgeError("rebind_in_progress")
        elif command == "edit_pairing":
            if config.candidate:
                try:
                    config.candidate.edit_credentials()
                finally:
                    config.pause()
                    self._restore_listener()
            else:
                self.setup.edit_credentials()
        elif config.candidate:
            if command not in ("begin_pairing", "complete_binding"):
                raise BridgeError("rebind_in_progress")
            self._pause_listener()
            try:
                if command == "begin_pairing":
                    config.resume(params)
                    return
                config.complete(params)
            except Exception:
                config.pause()
                self._restore_listener()
                raise
            self._restore_listener()
        elif command == "prepare_files":
            self.setup.prepare()
        elif command == "robot_ready":
            self.setup.robot_ready()
        elif command == "begin_pairing":
            self.setup.begin(params)
        elif command == "complete_binding":
            self.setup.complete(params)

    def _change_credentials(self, params: dict) -> None:
        if self.configuration.pending:
            raise BridgeError("rebind_in_progress")
        current = selected(self.data_dir)
        if params.get("appId") != current.options["app_id"]:
            raise BridgeError("different_robot_requires_explicit_rebinding")
        sandbox = params.get("sandbox")
        secret = params.get("appSecret") if params.get("replaceSecret") is True else current.options["app_secret"]
        if (not isinstance(sandbox, bool) or not isinstance(secret, str) or len(secret.strip()) < 8
                or "\n" in secret or "\r" in secret):
            raise BridgeError("configuration_value_invalid")
        self._pause_listener()
        try:
            self.configuration.change_credentials(current, secret, sandbox)
        except (OSError, ValueError, RuntimeError):
            raise BridgeError("configuration_validation_failed_original_preserved") from None
        finally:
            self._restore_listener()

    def _known_folders(self) -> dict[str, Path]:
        return {"app": self.data_dir, "install": self.startup_executable.parent,
                "logs": self.data_dir / "logs", "diagnostics": self.data_dir / "diagnostics"}

    def _legacy_ui_requests(self):
        # Match only requests that cannot leave a partially switched installation.
        for command in ("host_ready", "open_codex", "export_diagnostics"):
            yield command, {}
        for name in (*self._known_folders(), "qq"):
            yield "open_known_folder", {"folder": name}
        for url in ALLOWED_URLS:
            yield "open_allowed_url", {"url": url}
        for patch in saved_ui_patches(self.preference_path):
            yield "patch_preferences", patch

    def _recover_host(self, params: dict) -> dict:
        if self.packaged:
            self.update_receipt.reconcile()
        recover_paths(self.data_dir)
        self.configuration.reconcile()
        if any((self.data_dir / name).exists() for name in ('setup-pending.json', 'setup-reset.json')):
            self.setup.recover()
        self.login_evidence.observe_launch(self.login_start)
        startup = self._startup_status()
        if startup['verified'] and startup['systemEnabled']:
            self.login_evidence.baseline()
        # Close interrupted setup reservations only after successful recovery.
        if not params:
            self.operations.reconcile_startup(self._legacy_ui_requests())
        self._auto_start = True
        return {"ready": True}

    def _package_paths(self) -> tuple[bool, Path, Path, Path]:
        if self.package_dir.parent.name == "backend":
            resource_root = self.package_dir.parents[1]
            gateway = resource_root / "gateway.exe"
            python = resource_root / "python" / "python.exe"
            backend = resource_root / "backend"
            return gateway.is_file() and python.is_file(), gateway, python, backend
        project_root = self.package_dir.parents[1]
        gateway = project_root / "vendor/cc-connect/v1.5.0-desktop-control/bin/cc-connect-desktop-control.exe"
        return False, gateway, Path(sys.executable), project_root / "src"

    @property
    def package_dir(self) -> Path:
        return PACKAGE_DIR

    def _migration_is_required(self, current: QQConfiguration | None = None) -> bool:
        if not self.packaged:
            return False
        # Fresh profiles handle shared Codex hooks at the explicit hooks step.
        # Migration cannot run before this profile has an existing binding.
        if not (self.data_dir / 'settings.json').is_file():
            return (self.data_dir / 'state/install-takeover.json').exists()
        try:
            return ((self.data_dir / 'state/install-takeover.json').exists()
                    or migration_required(self.data_dir, self.gateway_path, self.python_path, self.backend_path,
                                          current=current)
                    or managed_hooks_need_path_update(self.codex_home, self._cli_path()))
        except (MigrationError, OSError, ValueError, TypeError, AttributeError):
            return True

    def _migrate_install(self) -> dict[str, Any]:
        if not self.packaged:
            raise BridgeError("migration_requires_installed_app")
        marker = self.data_dir / 'state/install-takeover.json'
        if marker.exists():
            pending = json.loads(marker.read_text(encoding='utf-8'))
            if pending.get('version') != 1:
                raise BridgeError('migration_marker_invalid')
            legacy_launcher = Path(pending['legacyLauncher']) if pending.get('legacyLauncher') else None
        else:
            legacy_launcher = legacy_launcher_path(self.data_dir)
            previous = self.startup_service.store.read()
            pending = {'version': 1, 'legacyLauncher': str(legacy_launcher) if legacy_launcher else '',
                       'startupExists': previous['run'] is not None}
            atomic_write_json(marker, pending)
        self._stop_runtime()
        try:
            result = migrate_paths(self.data_dir, self.gateway_path, self.python_path, self.backend_path)
            hooks = update_managed_hook_paths(self.codex_home, self._cli_path(), data_dir=self.data_dir)
            startup = (self.startup_service.set(True, legacy_launcher, enable_approval=False)
                       if pending['startupExists'] else {'changed': False})
        except (OSError, ValueError, TypeError, RuntimeError) as error:
            # A torn file pair is restored first; a failed takeover must not
            # leave an otherwise usable, previously running assistant stopped.
            recover_paths(self.data_dir)
            try:
                self._start_runtime()
            except BridgeError:
                pass
            raise BridgeError("migration_not_confirmed") from error
        self._start_runtime()
        marker.unlink()
        return {"migration": result, "hooks": hooks, "startup": startup, "snapshot": self.snapshot()}

    def _start_runtime(self) -> None:
        self._pending_resume = None
        if self.app is not None:
            if (not self.app.stopping and self.app.worker is not None
                    and self.app.worker.is_alive()):
                return
            self._stop_owned_runtime()
        if read_monitor_pid(self.data_dir, require_ready=True):
            return
        app = self.app_factory(self.codex_home, self.data_dir)
        try:
            started = app.start()
        except Exception as error:
            self.app = app
            self._stop_owned_runtime()
            raise BridgeError("runtime_start_failed") from error
        if not started:
            if read_monitor_pid(self.data_dir, require_ready=True):
                return
            raise BridgeError("runtime_instance_busy")
        self.app = app

    @contextmanager
    def _runtime_slot(self):
        # A PID can disappear before the gateway and lifetime lock are released.
        slot = acquire_file_lock(self.data_dir / 'state/app.lock')
        if slot is None:
            yield False
            return
        try:
            yield not (read_monitor_pid(self.data_dir) or read_cc_connect_pid(self.data_dir))
        finally:
            os.close(slot[0])

    def _runtime_released(self) -> bool:
        with self._runtime_slot() as released:
            return released

    def _update_guard(self) -> dict:
        from update_guard import can_update
        if self.packaged and self.update_receipt.pending():
            return {"allowed": False, "reason": "update_pending"}
        if self._pending_resume is not None or (self.app is not None and self.app.stopping):
            return {"allowed": False, "reason": "runtime_stopping"}
        if self.app is None and not self._runtime_released():
            return {"allowed": False, "reason": "runtime_busy"}
        return can_update(self.data_dir, self.codex_home, self.operations)

    def _resume_when_stopped(self, owner: ResidentApplication) -> None:
        """Only an update interrupted this listener. Never replay the install."""
        def resume() -> None:
            # Wait outside the command lock so stop, rebind or exit can cancel.
            owner.worker.join()
            with self._commands:
                if self._pending_resume is not threading.current_thread():
                    return
                self._pending_resume = None
                if self._closed or self.app is not owner:
                    return
                try:
                    self._stop_owned_runtime()
                    if self._runtime_released() and not (self.data_dir / 'stop.request').exists():
                        self._start_runtime()
                except (BridgeError, OSError, RuntimeError, ValueError) as error:
                    owner.log('update-resume-failed', error_type=type(error).__name__)

        pending = threading.Thread(target=resume, name='update-resume', daemon=True)
        pending.start()
        self._pending_resume = pending

    def _begin_update(self, operation: str, params: dict) -> dict:
        def wait(guard: dict) -> dict:
            return {"update": {"status": "waiting", "guard": guard}}

        if self.update_receipt.pending():
            return wait({"allowed": False, "reason": "update_pending"})
        self.update_receipt.validate(params)
        resume = False
        if self.app is not None:
            guard = self._update_guard()
            if guard["allowed"] is not True:
                return wait(guard)
            running = self.app.worker is not None and self.app.worker.is_alive()
            try:
                self._stop_owned_runtime()
            except BridgeError:
                if running and self.app is not None:
                    self._resume_when_stopped(self.app)
                reason = "runtime_stopping" if self.app is not None else "runtime_busy"
                return wait({"allowed": False, "reason": reason})
            resume = running

        # Only stop a listener owned by this bridge. A final event can commit
        # while stop() joins it, so check again with the instance slot held.
        try:
            with self._runtime_slot() as released:
                if not released:
                    resume = False  # Never displace another owner or gateway.
                    return wait({"allowed": False, "reason": "runtime_busy"})
                from update_guard import can_update
                guard = can_update(self.data_dir, self.codex_home, self.operations)
                if guard["allowed"] is not True:
                    return wait(guard)
                prepared = self.update_receipt.prepare(operation, params)
                resume = False
                return prepared
        finally:
            if resume and not (self.data_dir / 'stop.request').exists():
                self._start_runtime()

    def _stop_runtime(self) -> None:
        self._pending_resume = None
        if self.app is not None:
            self._stop_owned_runtime()
            # A dead worker may already have handed off to a different owner.
            if not self._runtime_released():
                raise BridgeError("runtime_stop_not_confirmed")
            return
        result = request_stop(self.data_dir, close_desktop=False)
        if isinstance(result, dict) and result.get('cc_connect_stopped') is False:
            raise BridgeError("runtime_stop_not_confirmed")
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if self._runtime_released():
                return
            time.sleep(0.1)
        raise BridgeError("runtime_stop_not_confirmed")

    def _stop_owned_runtime(self, *, closing: bool = False) -> None:
        if self.app is None:
            return
        if self.app.stop() is False:
            if closing:
                return  # The non-daemon stop thread owns final cleanup.
            raise BridgeError("runtime_stop_not_confirmed")
        gateway_stopped = self.app.gateway_stopped
        self.app = None
        if not gateway_stopped:
            raise BridgeError("runtime_stop_not_confirmed")

    def _startup_status(self) -> dict[str, bool]:
        return self.startup_service.status()

    def _ensure_startup(self, legacy_executable: Path | None) -> dict[str, Any]:
        try:
            result = self.startup_service.set(True, legacy_executable)
            self.login_evidence.baseline()
            return result
        except ValueError as error:
            raise BridgeError(str(error)) from None

    def _settings(self) -> DeliverySettings:
        return DeliverySettings.load(self.data_dir / "settings.json")

    def _cli_path(self) -> Path:
        return Path(__file__).resolve().with_name("cli.py")

    def _test_receipt(self, current: QQConfiguration, recipient: str) -> dict:
        try:
            value = json.loads((self.data_dir / "state/qq-test.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(value, dict) or value.get("accepted") is not True:
            return {}
        if value.get("scope") == recipient:
            return value
        # Receipts from the original single-project installer omitted the project.
        if current.settings["project"] == "codex-qq":
            old = [current.options["app_id"], current.options.get("sandbox"), current.settings["session"]]
            if value.get("scope") == digest(json.dumps(old).encode()):
                return value
        return {}

    def _test_message(self, command: str, params: dict) -> dict:
        from notifier import CCConnectSender

        current = selected(self.data_dir)
        recipient = current.recipient()
        if not recipient:
            raise BridgeError("test_destination_unavailable")
        path = self.data_dir / "state/qq-test.json"
        if command == "send_test_message":
            settings = DeliverySettings.from_dict(current.settings)
            ok, _ = CCConnectSender(settings).send("Codex-QQ 连接测试")
            result = {"accepted": ok is True, "confirmedByUser": False, "at": self.now(), "scope": recipient}
            atomic_write_json(path, result)
            if not ok:
                raise BridgeError("test_send_result_unconfirmed")
            return {"testMessage": result}
        if params.get("received") is not True:
            raise BridgeError("receipt_confirmation_required")
        receipt = self._test_receipt(current, recipient)
        if not receipt:
            raise BridgeError("test_send_result_unconfirmed")
        receipt.update(confirmedByUser=True, confirmedAt=self.now(), scope=recipient)
        atomic_write_json(path, receipt)
        return {"snapshot": self.snapshot()}

    def _qq_snapshot(self, current: QQConfiguration | None, delivery: DeliverySettings | None,
                     recipient: str | None) -> dict:
        if not recipient:
            issue = delivery is None or delivery.mode != "shadow"
            return {"configured": False, "configurationIssue": issue, "appId": "", "sandbox": False,
                    "identity": "", "groupsEnabled": None, "qq": "unknown",
                    "qqApi": "unknown" if issue else "not_used", "qqDataPath": "",
                    "testSubmitted": False, "receivedByUser": False}

        options = current.options
        groups = options.get("group_allow_from", "")
        receipt = self._test_receipt(current, recipient)
        return {
            "configured": True, "appId": options["app_id"], "sandbox": options.get("sandbox", False),
            "identity": "•••• " + options["allow_from"][-4:],
            "groupsEnabled": bool(groups.strip()) if isinstance(groups, str) else bool(groups),
            "qq": qq_connection_status(self.data_dir),
            "qqApi": cc_connect_api_status(self.data_dir, settings=delivery),
            "qqDataPath": delivery.data_dir,
            "testSubmitted": bool(receipt), "receivedByUser": receipt.get("confirmedByUser") is True,
        }

    def preferences(self) -> dict[str, Any]:
        return read_preferences(self.preference_path)

    def _checks(self) -> dict[str, Any]:
        snapshot = self.snapshot(refresh_codex=True)
        return {
            "snapshot": snapshot,
            "checks": {
                "codexHome": self.codex_home.is_dir(),
                "qqConfigured": snapshot["configured"],
                "hooksEnabled": bool(snapshot["hooksEnabled"]),
                "hooksInstalled": bool(snapshot["hooksInstalled"]),
                "runtimeReady": snapshot["runtime"] == "ready",
                "qqApiReady": snapshot["qqApi"] == "ready",
            },
        }

    def snapshot(self, *, refresh_codex: bool = False, auto_start: bool = False) -> dict[str, Any]:
        settings_path = self.data_dir / "settings.json"
        has_settings = settings_path.is_file()
        current = None
        delivery = DeliverySettings()
        if has_settings:
            try:
                raw = settings_path.read_bytes()
                settings = json.loads(raw.decode("utf-8-sig"))
                delivery = DeliverySettings.from_dict(settings)
                if settings["mode"] == "cc-connect":
                    current = select_qq(settings, raw)
                elif settings["mode"] != "shadow":
                    delivery = None
            except (OSError, ValueError, KeyError, TypeError):
                delivery = None
        recipient = current.recipient() if current else None
        valid = bool(recipient) or (delivery is not None and delivery.mode == "shadow")
        migration = valid and self._migration_is_required(current)
        if auto_start and self._auto_start:
            self._auto_start = False
            if has_settings and valid and not migration:
                try:
                    self._start_runtime()
                except BridgeError:
                    pass
        try:
            if refresh_codex or time.monotonic() - self._codex_observed > 10:
                self._codex_status = codex_connection_status(self._app_tools)
                self._codex_observed = time.monotonic()
            codex_state = self._codex_status
        except (OSError, RuntimeError):
            codex_state = "unknown"
        observed = datetime.fromtimestamp(self.now(), timezone.utc).astimezone().isoformat(timespec="seconds")

        monitor_pid = read_monitor_pid(self.data_dir, require_ready=True)
        app_state: dict[str, Any] = {}
        try:
            loaded = json.loads((self.data_dir / "state" / "app.json").read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                app_state = loaded
        except (OSError, ValueError):
            pass
        if monitor_pid:
            runtime_state = "ready"
        elif app_state and app_state.get("ready") is False:
            runtime_state = "stopped"
        else:
            runtime_state = "unknown"

        qq = self._qq_snapshot(current, delivery, recipient)
        try:
            hook_status = hook_install_status(self.codex_home)
            hooks = ("ready" if hook_status.get("features_hooks_enabled") and hook_status.get("managed_hooks_installed")
                     else "missing")
        except (OSError, ValueError, TypeError):
            hook_status = {}
            hooks = "unknown"
        startup = self._startup_status()
        return {
            **qq,
            "revision": time.time_ns(),
            "observedAt": observed,
            "runtime": runtime_state,
            "codex": codex_state,
            "hooks": hooks,
            "hooksInstalled": hook_status.get("managed_hooks_installed"),
            "hooksEnabled": hook_status.get("features_hooks_enabled"),
            # Installation is observable; Codex's trust decision has no supported
            # read API. Unknown must not be presented as an outstanding approval.
            "hooksTrust": "unknown",
            "startup": startup["enabled"],
            "startupEnabled": startup["systemEnabled"],
            "startupVerified": self.login_evidence.verified(startup=startup['verified'] and startup['systemEnabled'],
                                                          runtime_ready=runtime_state == 'ready', qq_ready=qq["qq"] == "ready"),
            "startupConfiguredVerified": startup["verified"],
            "appDataPath": str(self.data_dir),
            "installPath": str(self.startup_executable.parent),
            "migrationRequired": migration,
        }

    def close(self) -> None:
        with self._commands:
            if self._closed:
                return
            self._closed = True
            self._pending_resume = None
            with ExitStack() as cleanup:
                cleanup.callback(self._stop_owned_runtime, closing=True)
                cleanup.callback(self.setup.close)
                cleanup.callback(self.configuration.close)


def serve(bridge: DesktopBridge, *, stdin=None, stdout=None) -> int:
    try:
        return _serve_frames(bridge, stdin or sys.stdin.buffer, stdout or sys.stdout.buffer)
    finally:
        bridge.close()


def _serve_frames(bridge: DesktopBridge, source, sink) -> int:
    while True:
        frame = source.readline(MAX_FRAME_BYTES + 1)
        if not frame:
            return 0
        if len(frame) > MAX_FRAME_BYTES or not frame.endswith(b"\n"):
            return 2
        request = None
        try:
            request = json.loads(frame.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            response = {"status": "unknown", "preview": False, "errorCode": "request_json_invalid"}
        else:
            response = bridge.handle(request)
        encoded = (json.dumps(response, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        if len(encoded) > MAX_FRAME_BYTES:
            encoded = b'{"status":"unknown","preview":false,"errorCode":"response_too_large"}\n'
        sink.write(encoded)
        sink.flush()
        if isinstance(request, dict) and request.get("command") == "shutdown":
            return 0


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--codex-home", type=Path, default=Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex"))
    parser.add_argument("--data-dir", type=Path, default=Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local")) / "CodexDesktopWeixin")
    parser.add_argument("--startup-executable", type=Path, required=True)
    parser.add_argument("--host-handshake", action="store_true")
    parser.add_argument('--login-start', action='store_true')
    args = parser.parse_args(argv)
    # The resident monitor prints console event summaries from its worker.
    # stdout belongs exclusively to the host protocol, including between RPCs.
    # Preserve its binary sink before redirecting all incidental Python output.
    protocol_stdout = sys.stdout.buffer
    with redirect_stdout(sys.stderr):
        bridge = DesktopBridge(args.codex_home, args.data_dir, args.startup_executable, login_start=args.login_start)
        if not args.host_handshake and (bridge.data_dir / "settings.json").is_file() and not bridge._migration_is_required():
            try:
                bridge._start_runtime()
            except BridgeError:
                pass
        return serve(bridge, stdout=protocol_stdout)


if __name__ == "__main__":
    raise SystemExit(main())
