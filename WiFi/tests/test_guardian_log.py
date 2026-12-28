"""只在临时目录检查日志滚动、清理边界和异常恢复。"""

import stat
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import guardian_log as gl


NOW = datetime(2024, 3, 6, 23, 59, 59)


class DailyLogTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name) / "logs"
        self.today = self.directory / "wifi-2024-03-06.log"
        self.log = gl.DailyLog(self.directory)
        self.addCleanup(self.log.close)

    def test_lines_visible_immediately_and_appended_after_restart(self):
        self.assertIsNone(self.log.write(NOW, "已连接"))
        first = "2024-03-06 23:59:59 已连接\n"
        self.assertEqual(self.today.read_text(encoding="utf-8"), first)
        self.log.close()
        self.assertIsNone(self.log.write(NOW, "重启"))
        self.assertEqual(self.today.read_text(encoding="utf-8"), first + "2024-03-06 23:59:59 重启\n")

    def test_retention_on_start_and_midnight(self):
        self.directory.mkdir()
        kept = ["wifi-2024-02-30.log", "wifi-2024-12-30.log", "wifi-2024-2-01.log",
                "other-2024-01-01.log", "wifi-2024-01-01.log.bak", "wifi-2024-03-01.log"]
        for name in kept:
            (self.directory / name).touch()
        (self.directory / "wifi-2023-01-01.log").mkdir()
        expired = self.directory / "wifi-2024-02-28.log"
        boundary = self.directory / "wifi-2024-02-29.log"
        expired.touch()
        boundary.touch()
        self.assertIsNone(self.log.write(NOW, "昨天"))
        self.assertFalse(expired.exists())
        self.assertTrue(boundary.exists())
        self.assertIsNone(self.log.write(NOW + timedelta(seconds=1), "今天"))
        self.assertFalse(boundary.exists())
        self.assertTrue((self.directory / "wifi-2023-01-01.log").is_dir())
        self.assertTrue(all((self.directory / name).is_file() for name in kept))
        tomorrow = self.directory / "wifi-2024-03-07.log"
        self.assertEqual(tomorrow.read_text(encoding="utf-8"), "2024-03-07 00:00:00 今天\n")
        self.assertEqual(self.today.read_text(encoding="utf-8"), "2024-03-06 23:59:59 昨天\n")

    def test_skip_links_and_reparse_points(self):
        self.directory.mkdir()
        old = self.directory / "wifi-2023-01-01.log"
        old.touch()
        self.today.touch()
        lstat = Path.lstat
        linked = {
            self.directory: SimpleNamespace(st_mode=stat.S_IFDIR,
                                            st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT),
            self.today: SimpleNamespace(st_mode=stat.S_IFLNK),
            old: SimpleNamespace(st_mode=stat.S_IFREG, st_nlink=2),
        }

        def fake_lstat(path):
            return linked[path] if path in linked else lstat(path)

        with patch.object(Path, "lstat", fake_lstat):
            for path in (self.directory, self.today):
                with self.subTest(path=path):
                    log = gl.DailyLog(self.directory)
                    self.addCleanup(log.close)
                    self.assertTrue(log.write(NOW, "跳过"))
                    self.assertEqual(self.today.read_bytes(), b"")
                    del linked[path]
            self.assertIsNone(self.log.write(NOW, "正常"))
            self.assertTrue(old.exists())

    def test_write_failure_is_rate_limited_then_recovers(self):
        with patch.object(gl.time, "monotonic", side_effect=[0, 1, 30, 60]):
            with patch.object(gl, "_open_log", side_effect=OSError("只读")) as opener:
                self.assertIn("只读", self.log.write(NOW, "首次"))
                self.assertIsNone(self.log.write(NOW, "等待"))
                self.assertIsNone(self.log.write(NOW, "重试"))
                self.assertEqual(opener.call_count, 2)
            self.assertIsNone(self.log.write(NOW, "恢复"))
        self.assertIn("恢复", self.today.read_text(encoding="utf-8"))

    def test_prune_failure_does_not_stop_writes(self):
        self.directory.mkdir()
        expired = self.directory / "wifi-2024-01-01.log"
        expired.touch()
        with patch.object(gl.time, "monotonic", side_effect=[0, 1, 30]):
            with patch.object(Path, "unlink", side_effect=PermissionError("文件占用")):
                self.assertIn("文件占用", self.log.write(NOW, "一"))
                self.assertIsNone(self.log.write(NOW, "二"))
            self.assertIsNone(self.log.write(NOW, "三"))
        self.assertFalse(expired.exists())
        self.assertEqual(len(self.today.read_text(encoding="utf-8").splitlines()), 3)


if __name__ == "__main__":
    unittest.main()
