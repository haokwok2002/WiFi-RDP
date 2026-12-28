"""在临时目录验证直连流程，不访问邮箱、凭据管理器或远程主机。"""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

if __package__:
    from . import RDP
else:
    import RDP


class LocalSettingsTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "settings.local.json"
        self.example = Path(RDP.__file__).with_name("settings.example.json")

    def test_rejects_missing_blank_and_malformed_config(self):
        for path in (self.path, self.example):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "settings.local.json"):
                RDP.load_settings(path)
        self.path.write_text('{"PASSWORD": "test-only",}', encoding="utf-8")
        with self.assertRaises(ValueError) as error:
            RDP.load_settings(self.path)
        self.assertNotIn("test-only", str(error.exception))

    def test_local_settings_and_mail_login(self):
        config = json.loads(self.example.read_text(encoding="utf-8"))
        config.update(EMAIL_ACCOUNT="receiver@example.org", PASSWORD="test-code",
                      SENDER_EMAIL="sender@example.org", LOCAL_USERNAME="test-user",
                      LOCAL_PASSWORD="test-password", port="12345")
        self.path.write_text(json.dumps(config), encoding="utf-8-sig")
        settings = RDP.load_settings(self.path)
        self.assertEqual(settings["port"], 12345)
        with patch.object(RDP.poplib, "POP3_SSL") as pop3, patch.object(RDP, "print", create=True):
            pop3.return_value.list.return_value = (None, [])
            self.assertIsNone(RDP.get_latest_email_ip(settings))
        pop3.return_value.user.assert_called_once_with(config["EMAIL_ACCOUNT"])
        pop3.return_value.pass_.assert_called_once_with(config["PASSWORD"])

    def test_cmdkey_password_is_a_single_argument(self):
        with patch.object(RDP.subprocess, "run") as run, patch.object(RDP, "print", create=True):
            run.return_value.returncode = 0
            RDP.save_credentials("192.0.2.1", "test-user", "test & value")
        run.assert_called_once_with(["cmdkey", "/add:192.0.2.1", "/user:test-user", "/pass:test & value"])


class RdpLaunchTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name)
        self.default = home / "Documents" / "Default.rdp"
        self.default.parent.mkdir()
        self.mock(Path, "home", return_value=home)
        self.mail = self.mock(RDP, "get_latest_email_ip", return_value="192.0.2.1")
        self.save = self.mock(RDP, "save_credentials")
        self.launch = self.mock(RDP.subprocess, "Popen")
        self.settings = self.mock(RDP, "load_settings", return_value={
            "LOCAL_USERNAME": "test-user", "LOCAL_PASSWORD": "test-password", "port": 12345,
        })
        self.mock(RDP, "print", create=True)
        # 拦截旧流程的 open()，防止回归时覆盖脚本目录中的配置。
        self.file_open = self.mock(RDP, "open", create=True)

    def mock(self, obj, name, **kwargs):
        patcher = patch.object(obj, name, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def test_fullscreen_with_single_monitor_default(self):
        original = "use multimon:i:0\r\ndesktopwidth:i:3840\r\n"
        self.default.write_bytes((original + "redirectclipboard:i:0\r\n").encode("utf-16"))
        RDP.main()
        self.file_open.assert_not_called()
        self.save.assert_called_once_with("192.0.2.1", "test-user", "test-password")
        self.launch.assert_called_once_with(["mstsc", "/v:192.0.2.1:12345", "/multimon", "/f"])
        lines = self.default.read_text(encoding="utf-16").splitlines()
        self.assertCountEqual(lines, original.splitlines() + [
            "audiocapturemode:i:1", "redirectsmartcards:i:1", "redirectwebauthn:i:1",
            "redirectclipboard:i:1", "redirectprinters:i:1",
        ])

    def test_new_default_is_stable_across_launches(self):
        RDP.main()
        first = self.default.read_bytes()
        self.assertIn(b"audiocapturemode:i:1", first)
        RDP.main()
        self.assertEqual(self.default.read_bytes(), first)
        self.assertEqual(self.launch.call_count, 2)

    def test_missing_ip_stops_before_saving_or_launching(self):
        self.mail.return_value = None
        RDP.main()
        self.save.assert_not_called()
        self.launch.assert_not_called()
        self.assertFalse(self.default.exists())

    def test_missing_config_stops_before_mail(self):
        self.settings.side_effect = ValueError("missing")
        RDP.main()
        self.mail.assert_not_called()
        self.save.assert_not_called()
        self.launch.assert_not_called()

    def test_failed_save_stops_before_launch(self):
        self.save.side_effect = OSError("failed")
        RDP.main()
        self.launch.assert_not_called()

    def test_unwritable_settings_stop_launch(self):
        self.mock(RDP, "enable_default_rdp_resources", side_effect=PermissionError)
        RDP.main()
        self.launch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
