"""Validated desktop-only preferences, independent of runtime and QQ setup."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterator

from runtime_io import atomic_write_json


DEFAULT_PREFERENCES: dict[str, Any] = {
    "version": 1, "theme": "light", "transparency": True, "motion": True,
    "quality": "auto", "startupView": "overview", "checkUpdates": True,
    "automaticUpdates": False,
}
PREFERENCE_ENUMS = {
    "theme": {"light", "dark", "system"},
    "quality": {"auto", "fine", "light"},
    "startupView": {"overview", "tray"},
}
PREFERENCE_BOOLEANS = {"transparency", "motion", "checkUpdates", "automaticUpdates"}


class PreferenceError(ValueError):
    pass


def _valid(key: str, value: Any) -> bool:
    if key in PREFERENCE_BOOLEANS:
        return isinstance(value, bool)
    return isinstance(value, str) and value in PREFERENCE_ENUMS[key]


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except (ValueError, OSError, RecursionError) as error:
        raise PreferenceError("preferences_unreadable") from error
    if (not isinstance(data, dict) or type(data.get("version")) is not int
            or data["version"] != 1 or type(data.get("revision", 0)) is not int
            or data.get("revision", 0) < 0
            or any(not _valid(k, data[k]) for k in PREFERENCE_ENUMS.keys() | PREFERENCE_BOOLEANS if k in data)):
        raise PreferenceError("preferences_unreadable")
    return data


def _public(data: dict) -> dict:
    return {**{key: data.get(key, default) for key, default in DEFAULT_PREFERENCES.items()},
            "revision": data.get("revision", 0)}


def read_preferences(path: Path) -> dict:
    try:
        return _public(_read(path))
    except PreferenceError:
        # A malformed persisted flag must never enable automatic installation.
        return _public({})


def patch_preferences(path: Path, params: dict) -> dict:
    updates = {key: value for key, value in params.items() if key != "expectedRevision"}
    if not updates or set(updates) - (PREFERENCE_ENUMS.keys() | PREFERENCE_BOOLEANS):
        raise PreferenceError("preferences_patch_invalid")
    if not all(_valid(key, value) for key, value in updates.items()):
        raise PreferenceError("preferences_value_invalid")
    current = _read(path)
    revision = current.get("revision", 0)
    if "expectedRevision" in params:
        expected = params["expectedRevision"]
        if type(expected) is not int or expected != revision:
            raise PreferenceError("preferences_revision_conflict")
    updated = {**DEFAULT_PREFERENCES, **current, **updates, "version": 1, "revision": revision + 1}
    atomic_write_json(path, updated)
    return _public(updated)


def saved_ui_patches(path: Path) -> Iterator[dict]:
    """Only explicit, valid on-disk fields with the UI's last revision are evidence."""
    try:
        saved = _read(path)
    except PreferenceError:
        return
    revision = saved.get("revision", 0)
    if revision > 0:
        for key in DEFAULT_PREFERENCES:
            if key != "version" and key in saved:
                yield {key: saved[key], "expectedRevision": revision - 1}
