"""模拟终端和临时日志，验证刷新、事件、重定向与退出行为。"""

import importlib
import io
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from guardian_console import GuardianConsole, network_event
from guardian_log import DailyLog
from msi_udp import Usage


guard = importlib.import_module("ZJUWLAN-Secure")
WLAN = guard.WirelessInfo(guard.WifiState.CONNECTED, "已连接", "test", "00:11:22:33:44:55", "88%")
OK = guard.ProbeResult(True, "Huawei", 0.025)
GOOD = guard.NetworkCheck(
    WLAN, guard.Addresses("192.0.2.5"), {("国内", 4): OK, ("国外", 4): OK}, 0.235,
)
PARTIAL = GOOD._replace(probes={
    ("国内", 4): OK, ("国外", 4): guard.ProbeResult(False, "请求超时", 3.0),
})
DOMESTIC = GOOD._replace(probes={("国内", 4): OK})
SKIPPED = GOOD._replace(probes={})


class Terminal(io.StringIO):
    def isatty(self):
        return True


class GuardianConsoleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "logs"
        self.buffer = Terminal()
        self.console = GuardianConsole("test", "WLAN", 2, self.buffer, DailyLog(self.path))

    @patch("guardian_console.shutil.get_terminal_size", return_value=os.terminal_size((120, 30)))
    def test_fixed_header_keeps_only_25_while_log_keeps_all(self, size):
        with self.console as console:
            for n in range(27):
                console.update(GOOD, 0, Usage(None, n, 16384))
            self.assertEqual([r.usage.count for r in console.records], list(range(2, 27)))
            worker = threading.Thread(target=console.event, args=("[MSI] 后台消息",))
            worker.start()
            worker.join()
            self.assertEqual(len(console.records), 25)
            text = self.buffer.getvalue()
            self.assertNotIn("\n", text)
            self.assertEqual(text.count("\033[?1049h"), 1)
            self.assertEqual(text.count("\033[2J"), 1)
            last = text.split("\033[1;1H")[-1]
            self.assertIn("WiFi 守护", last)
            self.assertIn("最近 25 条", last)
            self.assertIn("后台消息", last)
            self.assertEqual(last.count("正常"), 26)  # 抬头和 25 行
            self.assertEqual(last.count("\033[48;2;"), 1)
            size.return_value = os.terminal_size((80, 20))
            console.event("窗口缩小")
            self.assertEqual(len(console.records), 25)
            self.assertEqual(self.buffer.getvalue().count("\033[2J"), 2)
        log = next(self.path.glob("*.log")).read_text(encoding="utf-8")
        self.assertNotIn("\033", log)
        self.assertEqual(log.count("MSI UDP"), 27)
        self.assertEqual(log.count("后台消息"), 1)
        self.assertIn("窗口缩小", log)

    def test_redirect_plain_text_and_events(self):
        buffer = io.StringIO()
        with GuardianConsole("test", "WLAN", 2, buffer) as console:
            console.update(PARTIAL, 0, None)
            console.update(PARTIAL, 0, None)
            console.update(GOOD, 0, None)
            console.event("邮件已发送\n下一行")
        text = buffer.getvalue()
        self.assertNotIn("\033", text)
        self.assertEqual(text.count("请求超时"), 1)
        self.assertIn("国外 IPv4 已恢复", text)
        self.assertIn("邮件已发送 下一行", text)
        self.assertEqual(network_event(GOOD, GOOD), "")

    def test_foreign_events_compare_actual_checks_across_skipped_rounds(self):
        buffer = io.StringIO()
        with GuardianConsole("test", "WLAN", 2, buffer) as console:
            for _ in range(2):
                console.update(PARTIAL, 0, None)
                for second in range(1, 60):
                    console.update(DOMESTIC if second % 10 == 0 else SKIPPED, 0, None)
                self.assertNotIn("已恢复", buffer.getvalue())
            console.update(GOOD, 0, None)
        text = buffer.getvalue()
        self.assertEqual(text.count("国内 25ms/- 国外 -/-"), 10)
        self.assertNotIn("未测", text)
        self.assertNotIn("已联网", text)
        self.assertEqual(text.count("国外 IPv4 请求超时"), 1)
        self.assertEqual(text.count("国外 IPv4 已恢复"), 1)

    def test_quiet_rounds_neither_write_rows_nor_trigger_events(self):
        failed = GOOD._replace(probes={("国内", 4): guard.ProbeResult(False, "请求超时", 3.0)})
        with GuardianConsole("test", "WLAN", 2, io.StringIO(), DailyLog(self.path)) as console:
            for result in (GOOD, SKIPPED, DOMESTIC, SKIPPED,
                           failed, SKIPPED, failed, SKIPPED, DOMESTIC):
                console.update(result, 0, None)
        log = next(self.path.glob("*.log")).read_text(encoding="utf-8")
        self.assertNotIn("未测", log)
        self.assertEqual(log.count("MSI UDP"), 5)
        self.assertEqual(log.count("已联网"), 1)
        self.assertEqual(log.count("国内 IPv4 请求超时"), 1)
        self.assertEqual(log.count("国内 IPv4 已恢复"), 1)

    def test_screen_only_redraws_on_new_records_and_events(self):
        with self.console as console, patch.object(console, "_draw") as draw:
            console.update(GOOD, 0, Usage(None, 1, 100))
            for n in range(9):
                quiet = SKIPPED._replace(wireless=WLAN._replace(signal=f"{80+n}%"))
                console.update(quiet, 0, None)
            self.assertEqual(draw.call_count, 1)
            self.assertEqual(len(console.records), 1)
            console.update(DOMESTIC, 0, None)
            self.assertEqual(draw.call_count, 2)
            console.event("即时事件")
            self.assertEqual(draw.call_count, 3)
            self.assertEqual(len(console.records), 2)

    def test_udp_alarm_and_wireless_changes_are_immediate(self):
        disconnected = SKIPPED._replace(wireless=WLAN._replace(state=guard.WifiState.DISCONNECTED))
        with self.console as console, patch.object(console, "_draw") as draw:
            console.update(GOOD, 0, Usage(None, 1, 100))
            console.update(SKIPPED, 0, Usage(None, 80, 100))
            console.update(SKIPPED, 0, None)
            console.update(SKIPPED, 0, Usage(None, 2, 100))
            console.update(disconnected, 1, None)
            console.update(SKIPPED, 0, None)
            self.assertEqual(draw.call_count, 5)
            self.assertEqual([r.usage.count if r.usage else None for r in console.records],
                             [1, 80, 2, None, None])

    def test_new_domestic_failure_and_foreign_recovery_are_both_reported(self):
        changed = GOOD._replace(probes={
            ("国内", 4): guard.ProbeResult(False, "连接失败", 0.1), ("国外", 4): OK,
        })
        event = network_event(changed, PARTIAL)
        self.assertIn("国内 IPv4 连接失败", event)
        self.assertIn("国外 IPv4 已恢复", event)

    def test_foreign_events_do_not_span_different_connections(self):
        for changed in (
            SKIPPED._replace(wireless=WLAN._replace(bssid="00:11:22:33:44:66")),
            SKIPPED._replace(addresses=guard.Addresses("192.0.2.6")),
            DOMESTIC._replace(addresses=guard.Addresses(), probes={}),
            DOMESTIC._replace(wireless=WLAN._replace(state=guard.WifiState.UNKNOWN), probes={}),
            SKIPPED._replace(wireless=WLAN._replace(state=guard.WifiState.DISCONNECTED)),
        ):
            buffer = io.StringIO()
            with self.subTest(changed=changed), GuardianConsole("test", "WLAN", 2, buffer) as console:
                for result in (PARTIAL, changed, DOMESTIC, GOOD):
                    console.update(result, 0, None)
                self.assertNotIn("已恢复", buffer.getvalue())

    def test_cleanup_on_interrupt_and_log_error_does_not_break_screen(self):
        with patch("guardian_log._open_log", side_effect=PermissionError("只读")):
            with self.assertRaises(KeyboardInterrupt), self.console as console:
                console.update(GOOD, 0, None)
                console.event("继续检测")
                raise KeyboardInterrupt()
        text = self.buffer.getvalue()
        self.assertIn("[日志] 只读", text)
        self.assertTrue(text.endswith("\033[?1049l\033[?25h"))
        self.console.event("退出后的事件")
        self.assertEqual(self.buffer.getvalue(), text)


if __name__ == "__main__":
    unittest.main()
