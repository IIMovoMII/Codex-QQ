"""Only superseded, verifiable installer files may be reclaimed."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src/codex_desktop_weixin'))
import package_install as pkg
from desktop_bridge import DesktopBridge


class StorageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.enterContext(patch.dict(os.environ, {'LOCALAPPDATA': str(self.root)}))
        self.enterContext(patch('package_install.registry_snapshot', return_value={}))
        self.enterContext(patch('package_install.registry_restore'))
        self.enterContext(patch('package_install.installer_identity', return_value=None))
        self.target = self.root / '安装'
        self.target.mkdir()
        (self.target / pkg.MAIN).write_bytes(b'exe')
        self.bootstrap = self.target / 'python'
        self.bootstrap.mkdir()
        (self.bootstrap / 'python.exe').write_bytes(b'test')
        key = 'backend/codex_desktop_weixin/package_install.py'
        (self.target / key).parent.mkdir(parents=True)
        (self.target / key).write_bytes(Path(pkg.__file__).read_bytes())
        self.files = {k: pkg.sha(self.target / k) for k in (key, 'python/python.exe')}
        self.manifest = self.target / 'build-manifest.json'
        self.manifest.write_text(json.dumps(dict(version='2.0.0', files=self.files)))
        self.tx = pkg.InstallTransaction(self.target)
        self.bridge = DesktopBridge(self.root / 'home', self.root / 'data', self.target / pkg.MAIN)
        self.bridge.packaged = True
        self.first = self.prepare('2.0.1')
        self.tx.commit()
        self.latest = self.prepare('2.0.2')

    def prepare(self, version):
        incoming = self.root / 'incoming.json'
        incoming.write_text(json.dumps(dict(version=version, files=self.files)))
        self.tx.prepare(incoming, self.bootstrap, 123, watch=False)
        self.manifest.write_bytes(incoming.read_bytes())
        return self.tx.read()[1]

    def test_initial_worker_is_retired_only_with_a_real_successor(self):
        fresh = self.root / 'first-install'
        tx = pkg.InstallTransaction(fresh)
        tx.prepare(self.manifest, self.bootstrap, 123, watch=False)
        first = tx.read()[1]
        import shutil
        shutil.copytree(self.target, fresh)
        tx.commit()
        self.assertEqual(tx.backup_usage()['retainedBytes'], 0)
        self.assertTrue(first.exists())
        tx.prepare(self.manifest, self.bootstrap, 123, watch=False)
        tx.commit()
        self.assertFalse(first.exists())
        self.assertGreater(tx.backup_usage()['retainedBytes'], 0)

    def test_cleanup_after_commit_only(self):
        self.assertFalse(self.tx.backup_usage(clean=True)['cleanedBytes'])
        self.assertTrue(self.first.is_dir())
        self.tx.commit()
        self.assertFalse(self.first.exists())
        self.assertGreater(self.tx.backup_usage()['retainedBytes'], 0)
        self.assertTrue((self.latest / 'files' / pkg.MAIN).is_file())

    def test_rollback_keeps_both(self):
        self.tx.rollback()
        self.assertFalse(self.tx.backup_usage(clean=True)['cleanedBytes'])
        self.assertTrue(self.first.exists() and self.latest.exists())

    def test_damaged_current_protects_previous(self):
        (self.latest / 'files' / pkg.MAIN).write_bytes(b'changed')
        self.tx.commit()
        self.assertTrue(self.first.exists())
        self.assertEqual(self.tx.backup_usage()['reclaimableBytes'], 0)

    def test_unknown_files_invalid_records_and_running_installers_survive(self):
        extra = self.first / 'worker' / 'personal.txt'
        extra.write_bytes(b'private')
        self.tx.commit()
        self.assertTrue(extra.exists())
        extra.unlink()
        record = self.first / 'record.json'
        saved = record.read_bytes()
        record.write_text('[]')
        self.assertEqual(self.tx.backup_usage(clean=True)['cleanedBytes'], 0)
        record.write_bytes(saved)
        with patch('package_install.installer_identity', return_value=(456, True)):
            self.assertEqual(self.tx.backup_usage(clean=True)['cleanedBytes'], 0)
        foreign = self.tx.base.parent / 'retained-manual'
        foreign.mkdir()
        def request(name, key):
            return self.bridge.handle(dict(version=1, requestId=key, command=name))['data']['storage']
        usage = request('get_update_storage', 'read')
        self.assertGreater(usage['reclaimableBytes'], 0)
        done = request('clean_update_storage', 'clean')
        self.assertEqual(usage['reclaimableBytes'], done['cleanedBytes'])
        self.assertEqual(request('clean_update_storage', 'clean'), done)
        self.assertTrue(foreign.exists() and self.latest.exists())
        self.assertFalse(self.first.exists())
        self.assertFalse(request('get_update_storage', 'read2')['reclaimableBytes'])

    def test_redirect_inside_worker_preserved(self):
        path = self.first / 'worker/python/python.exe'
        outside = self.root / 'outside'
        outside.write_bytes(path.read_bytes())
        path.unlink()
        if os.name == 'nt':
            import _winapi
            path.parent.rmdir()
            external = self.root / 'outside-dir'
            external.mkdir()
            (external / 'python.exe').write_bytes(outside.read_bytes())
            _winapi.CreateJunction(str(external), str(path.parent))
        else:
            path.symlink_to(outside)
        self.tx.commit()
        self.assertTrue(path.exists())
        self.assertTrue(outside.exists())

    def test_only_exact_installed_receipt_can_remove_temporary_installer(self):
        self.tx.commit()
        prefix = 'Codex QQ 助手-2.0.2'
        temp = self.root / (prefix + '-updater-abc789')
        temp.mkdir()
        package = temp / (prefix + '-installer.exe')
        package.write_bytes(b'package')
        receipt = self.bridge.update_receipt
        value = dict(operationId='test', targetVersion='2.0.2', status='pending',
                     preparedAt=1, sha256=pkg.sha(package))
        with patch('desktop_update.tempfile.gettempdir', return_value=str(self.root)):
            pkg.atomic(receipt.path, value)
            self.assertEqual(receipt.storage(clean=True)['cleanedBytes'], 0)
            pkg.atomic(receipt.path, {**value, 'status': 'installed', 'sha256': 'b'*64})
            self.assertEqual(receipt.storage(clean=True)['cleanedBytes'], 0)
            pkg.atomic(receipt.path, {**value, 'status': 'installed'})
            note = temp / 'other.txt'
            note.touch()
            self.assertFalse(receipt.storage(clean=True)['cleanedBytes'])
            note.unlink()
            self.assertEqual(receipt.storage()['temporaryBytes'], 7)
            self.assertEqual(receipt.storage(clean=True)['cleanedBytes'], 7)
            self.assertFalse(temp.exists())
