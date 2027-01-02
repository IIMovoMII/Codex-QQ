"""Durable installer intent; success requires the matching committed program."""
from __future__ import annotations
import json
import re
import time
import tempfile
from pathlib import Path

from package_install import InstallTransaction, regular, sha
from runtime_io import atomic_write_json


class UpdateReceipt:
    def __init__(self, data: Path, executable: Path, operations):
        self.path = data / 'state/desktop-update.json'
        self.root = executable.parent
        self.operations = operations
        self._staged: dict | None = None

    def pending(self) -> bool:
        try:
            return self.read()['status'] == 'pending'
        except FileNotFoundError:
            return False

    def validate(self, params: dict) -> None:
        if set(params) - {'version', 'sourceVersion', 'sha256', 'confirmOnShutdown'} or (
                'confirmOnShutdown' in params and params['confirmOnShutdown'] is not True):
            raise ValueError('update_parameters_invalid')
        version, source, digest = (params.get(k) for k in ('version', 'sourceVersion', 'sha256'))
        if any(not isinstance(v, str) or not re.fullmatch(r'\d+\.\d+\.\d+', v) for v in (version, source)):
            raise ValueError('update_version_invalid')
        if not isinstance(digest, str) or not re.fullmatch(r'[0-9a-f]{64}', digest):
            raise ValueError('update_digest_invalid')
        installed = json.loads((self.root / 'build-manifest.json').read_text(encoding='utf-8'))
        if installed.get('version') != source or tuple(map(int, version.split('.'))) <= tuple(map(int, source.split('.'))):
            raise ValueError('update_version_not_newer')
        if self.pending():
            raise ValueError('update_already_pending')

    def prepare(self, operation: str, params: dict) -> dict:
        # Revalidate the installed version under the lifetime lock after stop.
        self.validate(params)
        version = params['version']
        value = dict(operationId=operation, sourceVersion=params['sourceVersion'], targetVersion=version,
                     sha256=params['sha256'], status='pending', preparedAt=time.time(),
                     journalCommitRequired=True)
        # A legacy host does not identify the installation on shutdown. Its
        # intent must be protected as soon as the preparation is published.
        deferred = params.get('confirmOnShutdown') is True
        if deferred:
            value['confirmOnShutdown'] = True

        def publish():
            if self.pending():
                raise ValueError('update_already_pending')
            atomic_write_json(self.path, value)

        self.operations.arm_update(operation, params, publish, defer=deferred)
        if deferred:
            self._staged = value
        return {'update': {'status': 'prepared', 'version': version}}

    @staticmethod
    def _params(value: dict) -> dict:
        params = dict(version=value['targetVersion'], sourceVersion=value['sourceVersion'], sha256=value['sha256'])
        if value.get('confirmOnShutdown') is True:
            params['confirmOnShutdown'] = True
        return params

    def authorize(self, operation: str) -> None:
        value = self._staged
        if value is None or value['operationId'] != operation:
            raise ValueError('update_operation_mismatch')

        def verify():
            if self.read() != value:
                raise ValueError('update_receipt_changed')

        self.operations.arm_update(operation, self._params(value), verify)
        self._staged = None

    def read(self):
        if self.path.stat().st_size > 8192:
            raise ValueError('update_receipt_invalid')
        value = json.loads(self.path.read_text(encoding='utf-8'))
        if not isinstance(value, dict) or not isinstance(value.get('operationId'), str) or not 1 <= len(value['operationId']) <= 128:
            raise ValueError('update_receipt_invalid')
        return value

    def finish(self, value, status, error=None) -> bool:
        operation = value['operationId']
        response = dict(requestId=operation, operationId=operation, status='unknown' if error else 'confirmed', preview=False)
        if error:
            response['errorCode'] = error
        else:
            response['data'] = {'update': {'status': status, 'version': value['targetVersion']}}

        def publish():
            atomic_write_json(self.path, {**value, 'status': status, 'finishedAt': time.time()})

        return self.operations.finish_update(operation, self._params(value), response,
                                             current=lambda: self.read() == value, publish=publish)

    def fail(self, operation):
        value = self.read()
        if value['operationId'] != operation or value['status'] != 'pending':
            raise ValueError('update_operation_mismatch')
        if not self.finish(value, 'failed', 'update_install_not_confirmed'):
            raise ValueError('update_operation_mismatch')

    def storage(self, *, clean=False):
        tx = InstallTransaction(self.root)
        with tx.lock():
            result = tx.backup_usage(clean=clean)
            result['temporaryBytes'] = 0
            if not self.path.is_file() or not regular(self.path):
                return result
            value = self.read()
            version = value.get('targetVersion')
            if (value.get('status') != 'installed' or not isinstance(version, str)
                    or not re.fullmatch(r'\d+\.\d+\.\d+', version)):
                return result
            if not tx.marker.exists() or not regular(tx.marker):
                return result
            transaction, _ = tx.read()
            if (transaction['stage'] != 'committed' or transaction['incomingVersion'] != version
                    or transaction['preparedAt'] < value['preparedAt']):
                return result
            folder = Path(tempfile.gettempdir())
            if not regular(folder, directory=True):
                return result
            prefix = f'Codex QQ 助手-{version}'
            for directory in folder.glob(prefix + '-updater-*'):
                if not re.fullmatch(re.escape(prefix) + r'-updater-[A-Za-z0-9]{6}', directory.name):
                    continue
                package = directory / (prefix + '-installer.exe')
                try:
                    if (not regular(directory, directory=True) or list(directory.iterdir()) != [package]
                            or not regular(package) or package.stat().st_size > 200 * 1024 * 1024
                            or sha(package) != value['sha256']):
                        continue
                    size = package.stat().st_size
                    if clean:
                        package.unlink()
                        result['cleanedBytes'] += size
                        directory.rmdir()
                    else:
                        result['temporaryBytes'] += size
                        result['reclaimableBytes'] += size
                except OSError:
                    result['protected'] += 1
            return result

    def reconcile(self):
        if not self.path.exists():
            return
        value = self.read()
        if value['status'] != 'pending' or self._staged == value:
            return
        if value.get('journalCommitRequired') is True:
            # An interrupted reservation proves no authorization was issued:
            # a legacy host needs a committed preparation, a new one also
            # requires a committed, matching shutdown acknowledgement.
            params = self._params(value)

            def abandon():
                if self.read() == value:
                    atomic_write_json(self.path, {**value, 'status': 'interrupted', 'finishedAt': time.time()})

            if self.operations.recover_preflight(value['operationId'], params, abandon):
                return
        # A process can exit after recording the host's explicit abort but
        # before updating the marker. Recheck the entire operation in finish.
        if self.operations.get(value['operationId']).get('errorCode') == 'update_install_not_confirmed':
            self.finish(value, 'failed', 'update_install_not_confirmed')
            return
        manifest = json.loads((self.root / 'build-manifest.json').read_text(encoding='utf-8'))
        try:
            transaction, _ = InstallTransaction(self.root).read()
        except FileNotFoundError:
            return  # The installer may not have started; intent remains unknown.
        if transaction.get('preparedAt', 0) < value['preparedAt']:
            return
        if transaction.get('incomingVersion') != value['targetVersion']:
            return
        if manifest.get('version') == value['targetVersion'] and transaction['stage'] == 'committed':
            if not self.finish(value, 'installed'):
                return
            try:
                self.storage(clean=True)
            except (OSError, ValueError, TypeError, KeyError, RuntimeError):
                pass  # A locked installer can be reclaimed later from Settings.
        elif manifest.get('version') == value['sourceVersion'] and transaction['stage'] == 'rolled_back':
            self.finish(value, 'rolled_back', 'update_rolled_back')
