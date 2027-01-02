from __future__ import annotations

import sys
import unittest
from pathlib import Path


PACKAGE_DIR = Path(__file__).resolve().parents[1] / "src" / "codex_desktop_weixin"
sys.path.insert(0, str(PACKAGE_DIR))

from process_watch import _is_codex_desktop_image


class ProcessRecognitionTests(unittest.TestCase):
    def test_updates_require_proof_of_desktop_absence(self):
        import tempfile
        from unittest.mock import Mock, patch
        from update_guard import can_update
        from desktop_status import codex_connection_status
        import process_watch

        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            journal = Mock()
            journal.has_unresolved.return_value = False

            def check():
                return can_update(data, data, journal)

            blocked = {'allowed': False, 'reason': 'task_state_unknown'}
            with patch('process_watch.ctypes.WinDLL', create=True) as dll:
                api = dll.return_value
                api.CreateToolhelp32Snapshot.return_value = process_watch.INVALID_HANDLE_VALUE
                self.assertEqual(check(), blocked)
                api.CreateToolhelp32Snapshot.return_value = 87
                api.Process32FirstW.return_value = False
                self.assertEqual(check(), blocked)
                api.Process32FirstW.return_value = True
                api.Process32NextW.return_value = False
                with patch('process_watch.ctypes.get_last_error', return_value=5, create=True):
                    self.assertEqual(check(), blocked)
            with patch('process_watch._snapshot', side_effect=OSError):
                self.assertEqual(check(), blocked)
            with (patch('process_watch._snapshot', return_value={3: (0, 'chatgpt.exe')}),
                  patch('process_watch._process_image_path', return_value='') as image):
                self.assertEqual(check(), blocked)
                self.assertEqual(codex_connection_status(Mock()), 'unknown')
                image.return_value = r'C:\other\app\chatgpt.exe'
                self.assertEqual(check(), {'allowed': True, 'reason': 'desktop_closed'})

    def test_disappearing_candidate_requires_a_complete_second_sample(self):
        from unittest.mock import patch
        from process_watch import get_codex_desktop_process_status
        for second, expected in (({7: (0, 'other.exe')}, False), ({}, None)):
            with (self.subTest(second=second),
                  patch('process_watch._snapshot', side_effect=[{2: (0, 'chatgpt.exe')}, second]),
                  patch('process_watch._process_image_path', return_value='')):
                self.assertIs(get_codex_desktop_process_status().desktop_alive, expected)

    def test_accepts_versioned_store_install_path(self) -> None:
        self.assertTrue(
            _is_codex_desktop_image(
                r"c:\program files\windowsapps\openai.codex_26.928.3736.0_x64__2p2nqsd0c76g0\app\chatgpt.exe"
            )
        )

    def test_accepts_unversioned_or_dash_package_path(self) -> None:
        self.assertTrue(_is_codex_desktop_image(r"c:\apps\openai.codex\app\chatgpt.exe"))
        self.assertTrue(_is_codex_desktop_image(r"c:\apps\openai.codex-preview\app\chatgpt.exe"))

    def test_rejects_unrelated_chatgpt_path(self) -> None:
        self.assertFalse(_is_codex_desktop_image(r"c:\apps\openai.chatgpt\app\chatgpt.exe"))
        self.assertFalse(_is_codex_desktop_image(r"c:\apps\openai.codex_1\chatgpt.exe"))


if __name__ == "__main__":
    unittest.main()
