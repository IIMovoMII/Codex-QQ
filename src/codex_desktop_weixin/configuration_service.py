"""Selected-project QQ configuration and explicit, isolated rebinding."""
from __future__ import annotations
import copy
import json
from pathlib import Path
import re
import tomllib
import uuid
from tempfile import TemporaryDirectory
from typing import NamedTuple
from config_transaction import ConfigTransaction, digest
from runtime_io import atomic_write_json
from setup_service import SetupService


OPTIONAL_DEFAULTS = {'sandbox': False, 'group_allow_from': ''}


class QQConfiguration(NamedTuple):
    settings: dict
    document: dict
    project_index: int
    platform_index: int
    options: dict
    settings_bytes: bytes
    config_path: Path
    config_bytes: bytes

    def recipient(self) -> str | None:
        app_id = self.options.get('app_id')
        sandbox = self.options.get('sandbox', False)
        owner = self.options.get('allow_from')
        project = self.settings.get('project')
        session = self.settings.get('session')
        if (self.settings.get('mode') != 'cc-connect' or not isinstance(project, str) or not project
                or not isinstance(app_id, str) or not app_id.strip()
                or not isinstance(sandbox, bool) or not isinstance(owner, str)
                or not owner.strip() or owner == '*' or session != 'qqbot:' + owner):
            return None
        return digest(json.dumps([project, app_id, sandbox, session], separators=(',', ':')).encode())


def selected(data: Path) -> QQConfiguration:
    raw = (data / 'settings.json').read_bytes()
    return select_qq(json.loads(raw.decode('utf-8-sig')), raw)


def select_qq(settings: dict, settings_bytes: bytes) -> QQConfiguration:
    config_path = Path(settings['config_path'])
    config_bytes = config_path.read_bytes()
    document = tomllib.loads(config_bytes.decode('utf-8-sig'))
    projects = document.get('projects', [])
    matches = [i for i, p in enumerate(projects) if isinstance(p, dict) and p.get('name') == settings['project']]
    if len(matches) != 1:
        raise ValueError('qq_project_ambiguous')
    project_index = matches[0]
    platforms = projects[project_index].get('platforms', [])
    matches = [i for i, p in enumerate(platforms) if isinstance(p, dict) and p.get('type') == 'qqbot']
    if len(matches) != 1:
        raise ValueError('qq_platform_ambiguous')
    platform_index = matches[0]
    options = platforms[platform_index]['options']
    if not isinstance(options, dict):
        raise ValueError('qq_options_missing')
    return QQConfiguration(settings, document, project_index, platform_index, options,
                           settings_bytes, config_path, config_bytes)


def render_platform(raw: bytes, document, pi, qi, updates):
    expected = copy.deepcopy(document)
    options = expected['projects'][pi]['platforms'][qi]['options']
    # Older generated files omit optional defaults. Preserve absent keys and
    # comments when a credential change leaves their effective value unchanged.
    updates = {k: v for k, v in updates.items() if options.get(k, OPTIONAL_DEFAULTS.get(k)) != v}
    if set(updates) - set(options) - set(OPTIONAL_DEFAULTS):
        raise ValueError('qq_options_missing')
    additions = set(updates) - set(options)
    if not updates:
        return raw
    options.update(updates)
    project, platform, table = -1, -1, ''
    found = set()
    result = []
    for line in raw.decode('utf-8-sig').splitlines(keepends=True):
        stripped = line.strip()
        if stripped == '[[projects]]':
            project += 1
            platform = -1
        elif stripped == '[[projects.platforms]]':
            platform += 1
        if stripped.startswith('['):
            table = stripped
        if (project, platform, table) == (pi, qi, '[projects.platforms.options]'):
            if table == stripped and additions:
                newline = '\r\n' if line.endswith('\r\n') else '\n'
                result.append(line if line.endswith('\n') else line + newline)
                for key in sorted(additions):
                    result.append(f'{key} = {json.dumps(updates[key])}{newline}')
                found.update(additions)
                continue
            match = re.match(r'^(\s*)([\w-]+)(\s*=).*?(\r?\n)?$', line)
            if match and match[2] in updates:
                key = match[2]
                if key in found:
                    raise ValueError('qq_options_ambiguous')
                found.add(key)
                value = json.dumps(updates[key], ensure_ascii=False)
                line = f'{match[1]}{key}{match[3]} {value}{match[4] or ""}'
        result.append(line)
    text = ''.join(result)
    if found != set(updates) or tomllib.loads(text) != expected:
        raise ValueError('qq_config_semantics_changed')
    return text.encode('utf-8')


class ConfigurationService:
    def __init__(self, root: Path, data: Path, gateway: Path):
        self.root, self.data, self.gateway = root, data, gateway
        self.pointer = data / 'state/rebinding.json'
        self.draft = data / 'state/rebinding-draft.json'
        self.candidate = None
        self.transaction = ConfigTransaction(data)
        source = self.pointer if self.pointer.exists() else self.draft
        if source.exists():
            try:
                item = json.loads(source.read_text(encoding='utf8'))
                if isinstance(item, dict) and re.fullmatch('[0-9a-f]{12}', item.get('id', '')):
                    self.candidate = self._candidate(item['id'])
            except (OSError, TypeError, ValueError):
                pass  # Leave unrecognized files intact. The live profile still needs to start.

    @property
    def pending(self) -> bool:
        return self.candidate is not None or self.pointer.exists() or self.draft.exists()

    def _candidate(self, ident):
        return SetupService(self.root, self.data / 'rebinding' / ident, self.gateway,
                            cc_data=self.data.parent / ('QQPair-' + ident))

    def state(self):
        if not self.candidate:
            return {'phase': 'recover', 'step': 3, 'ready': False, 'rebind': True}
        state = self.candidate.state()
        if state['phase'] == 'new':
            state['step'] = 2
        elif state['phase'] == 'configured':
            # Only the original transaction can prove that publication finished.
            state = {'phase': 'recover', 'step': 3, 'ready': False}
        return {**state, 'rebind': True}

    def begin(self, params):
        current = selected(self.data)
        options = current.options
        ident = uuid.uuid4().hex[:12]
        credentials = {'appId': params.get('appId', options['app_id']),
                       'appSecret': params.get('appSecret', options['app_secret']),
                       'sandbox': params.get('sandbox', options.get('sandbox', False))}
        atomic_write_json(self.pointer, {'id': ident, 'configHash': digest(current.config_bytes),
                                         'settingsHash': digest(current.settings_bytes)})
        self.candidate = self._candidate(ident)
        self.candidate.begin(credentials)

    def _original(self):
        current = selected(self.data)
        item = json.loads(self.pointer.read_text())
        if (item['id'] != self.candidate.data.name or digest(current.config_bytes) != item['configHash']
                or ('settingsHash' in item and digest(current.settings_bytes) != item['settingsHash'])):
            raise ValueError('rebind_config_changed_preserved')
        return current

    def resume(self, params):
        if self.draft.exists():
            self.draft.rename(self.pointer)
        self._original()
        self.candidate.begin(params)

    @staticmethod
    def _binding_options(profile: QQConfiguration) -> dict:
        options = OPTIONAL_DEFAULTS | profile.options
        return {key: options[key] for key in ('app_id', 'app_secret', 'allow_from', *OPTIONAL_DEFAULTS)}

    def complete(self, params):
        original = self._original()
        self.candidate.complete(params)
        candidate = selected(self.candidate.data)
        self.commit_options(original, self._binding_options(candidate), session=candidate.settings['session'])
        self.cancel()

    def change_credentials(self, original, secret, sandbox):
        # A one-time validation must never turn into a resumable identity change.
        with TemporaryDirectory(dir=self.data.parent, prefix='QQVerify-') as tmp:
            probe = SetupService(self.root, Path(tmp), self.gateway, cc_data=Path(tmp) / 'qq')
            try:
                probe.begin({'appId': original.options['app_id'], 'appSecret': secret, 'sandbox': sandbox})
            finally:
                probe.close()
        self.commit_options(original, {'app_secret': secret, 'sandbox': sandbox})

    def commit_options(self, original: QQConfiguration, updates: dict, *, session=None):
        settings, doc, pi, qi, _, settings_before, path, before = original
        changes = [(path, before, render_platform(before, doc, pi, qi, updates))]
        if session is not None:
            settings = {**settings, 'session': session}
            changes.append((self.data / 'settings.json', settings_before,
                            (json.dumps(settings, ensure_ascii=False, indent=2) + '\n').encode()))
        self.transaction.commit(changes)

    def pause(self):
        self.close()
        if self.pointer.exists():
            self.pointer.rename(self.draft)

    def cancel(self):
        self.close()
        self.pointer.unlink(missing_ok=True)
        self.draft.unlink(missing_ok=True)
        self.candidate = None

    def close(self):
        if self.candidate:
            self.candidate.close()

    def reconcile(self):
        self.transaction.recover()
        if not self.candidate or not self.pointer.exists():
            return
        # A completed isolated profile alone cannot authorize a new binding.
        self.pause()
        try:
            if self.candidate.recover()['phase'] == 'configured':
                current, candidate = selected(self.data), selected(self.candidate.data)
                if (current.settings['session'] == candidate.settings['session']
                        and self._binding_options(current) == self._binding_options(candidate)):
                    self.cancel()
        except (OSError, ValueError, KeyError, TypeError):
            # The wizard can discard an unreadable draft without blocking the live service.
            return
