"""固定表头、滚动记录、窄屏和纯文本日志的离线测试。"""

from collections import deque
import re
from types import SimpleNamespace
import unicodedata
import unittest

from colorama import Fore, Style

import console_view as view
from connectivity import ProbeResult
from msi_udp import Usage
from wlan_addresses import Addresses


def record(second, marker="●"):
    result = SimpleNamespace(
        marker=marker, wireless=SimpleNamespace(signal="100%"),
        addresses=Addresses("192.0.2.35", "2001:db8::35"), elapsed=0.251,
        probes={("国内", 4): ProbeResult(True, "Huawei", 0.022),
                ("国内", 6): ProbeResult(True, "Huawei", 0.027),
                ("国外", 4): ProbeResult(True, "Google", 0.168),
                ("国外", 6): ProbeResult(True, "Google", 0.187)},
    )
    return view.Record(f"13:08:{second:02}", result, int(marker == "×"), Usage(None, 32, 16384))


def frame(rows, width=100, height=30, event="13:08:17 国外 IPv6 已恢复"):
    return view.render(rows, 8005, event, width, height, "ZJUWLAN-Secure", "WLAN", 2)


def plain(line):
    return re.sub(r"\x1b\[[0-9;]*m", "", line)


def fields(line):
    return plain(line).replace("|", " ").split()


class ConsoleViewTests(unittest.TestCase):
    def test_25_real_rows_with_newest_at_bottom(self):
        rows = deque(record(n) for n in range(29))
        lines = list(map(plain, frame(rows)))
        self.assertEqual(len(lines), 30)
        self.assertEqual(len(rows), 29)
        self.assertIn("ZJUWLAN-Secure · WiFi 守护", lines[0])
        self.assertIn("运行 02:13:25", lines[0])
        self.assertEqual(fields(lines[1]), "网卡 WLAN IPv4 192.0.2.35 IPv6 2001:db8::35 UDP 容量 16384".split())
        self.assertEqual(fields(lines[2]), "时间 状态 信号 地址族 国内v4 国内v6 国外v4 国外v6 总耗时 未连 MSI UDP 占比".split())
        self.assertEqual(set(lines[3]), {"+", "-", " "})
        self.assertTrue(lines[4].startswith("|  13:08:04"))
        self.assertEqual(fields(lines[-2]), ">13:08:28 正常 100% 双栈 22 27 168 187 251 0/2 32 0.20%".split())
        self.assertIn("最近 25 条", lines[-1])
        self.assertTrue(lines[-1].endswith("13:08:17 国外 IPv6 已恢复 --+"))

    def test_dashes_and_columns_align_across_empty_and_highlighted_rows(self):
        for width in (100, 120, 160):
            for height in (30, 31, 32):
                with self.subTest(width=width, height=height):
                    rows = list(map(plain, frame([record(1), record(2)], width, height)))
                    self.assertEqual(len(rows), height)
                    self.assertTrue(all(view._width(line) == width - 1 for line in rows))
                    for line in (rows[0], rows[-1]):
                        self.assertTrue(line.startswith("+-- ") and line.endswith(" --+"))
                    grid = rows[2:-1]
                    positions = [[view._width(line[:i]) for i, c in enumerate(line) if c in "|+"]
                                 for line in grid]
                    self.assertEqual(len(positions[0]), 6)
                    self.assertTrue(all(p == positions[0] for p in positions))
                    self.assertTrue(any("-- --" in line for line in grid))

    def test_long_event_uses_legend_space_and_narrow_window_keeps_all_data(self):
        notice = "17:32:13  已联网  国内 IPv4 Huawei | 国内 IPv6 Huawei | 国外 IPv4 YouTube | 国外 IPv6 YouTube"
        rows = [record(i) for i in range(25)]
        footer = plain(frame(rows, width=120, event=notice)[-1])
        self.assertIn(notice, footer)
        self.assertIn("最近 25 条", footer)
        for width in range(79, 97):
            with self.subTest(width=width):
                lines = list(map(plain, frame(rows, width=width)))
                self.assertEqual(len(fields(lines[-2])), 12)
                self.assertEqual(lines[0].startswith("+--"), width >= 83)

    def test_not_yet_full_and_unknown_usage(self):
        lines = frame([])
        self.assertFalse(any(fields(line) for line in lines[4:-1]))
        self.assertIn("等待检测", lines[0])
        lines = frame([record(1)._replace(usage=None)])
        self.assertFalse(any(fields(line) for line in lines[4:-2]))
        self.assertIn("最近 1 条", lines[-1])
        self.assertIn("UDP 容量 -", lines[1])
        self.assertEqual(fields(lines[-2])[-2:], ["-", "-"])

    def test_between_udp_samples_only_the_capacity_is_retained(self):
        lines = frame([record(1), record(11)._replace(usage=None)])
        self.assertIn("UDP 容量 16384", lines[1])
        self.assertEqual(fields(lines[-3])[-2:], ["32", "0.20%"])
        self.assertEqual(fields(lines[-2])[-2:], ["-", "-"])

    def test_only_address_values_are_green_in_full_and_compact_headers(self):
        item = record(1)
        v4 = Fore.LIGHTGREEN_EX + "192.0.2.35" + Style.RESET_ALL
        v6 = Fore.LIGHTGREEN_EX + "2001:db8::35" + Style.RESET_ALL
        self.assertIn(f"网卡 WLAN IPv4 {v4} IPv6 {v6} UDP 容量 16384", " ".join(frame([item])[1].split()))
        self.assertEqual(frame([item], width=48)[1], f"WLAN  {v4}  {v6}  UDP 16384")
        self.assertNotIn("\x1b", frame([item], width=30)[1])
        item.result.addresses = Addresses(ipv4="192.0.2.35")
        self.assertIn(f"IPv4 {v4} IPv6 - UDP", " ".join(frame([item])[1].split()))
        self.assertNotIn("\x1b", view.format_record(item, 2))

    def test_three_status_words_colors_and_unmeasured_probes(self):
        for mark, state, color in [
            ("●", "正常", Fore.LIGHTGREEN_EX), ("×", "断开", Fore.LIGHTRED_EX),
            ("?", "异常", Fore.LIGHTYELLOW_EX), ("!", "异常", Fore.LIGHTYELLOW_EX),
            ("◐", "异常", Fore.LIGHTYELLOW_EX),
        ]:
            item = record(10, mark)
            item.result.probes = {}
            lines = frame([item])
            for line in (lines[0], lines[-2]):
                self.assertIn(color + state, line)
                self.assertNotIn(mark, line)
            self.assertEqual(fields(lines[-2])[4:8], ["-"] * 4)

    def test_untested_round_is_neutral_and_preserves_other_measurements(self):
        item = record(3, "-")
        item.result.probes = {}
        lines = frame([item, item])
        for line in (lines[0], lines[-3]):
            self.assertIn(Fore.LIGHTBLACK_EX + "未测", line)
        self.assertIn(Fore.WHITE + "未测", lines[-2])
        self.assertEqual(fields(lines[-2]),
                         ">13:08:03 未测 100% 双栈 - - - - 251 0/2 32 0.20%".split())
        text = view.format_record(item, 2)
        self.assertIn("未测  信号 100%", text)
        self.assertIn("国内 -/- 国外 -/-", text)

    def test_latency_colors_follow_displayed_milliseconds_in_all_four_columns(self):
        green, cyan = Fore.LIGHTGREEN_EX, Fore.LIGHTCYAN_EX
        yellow, red = Fore.LIGHTYELLOW_EX, Fore.LIGHTRED_EX
        for width, v in ((80, ""), (100, "v")):
            header = frame([], width)[2]
            for region in ("国内", "国外"):
                for version in ("4", "6"):
                    self.assertIn(Fore.LIGHTBLACK_EX + region + v + version, header)
            for ms, colors in [((100.4, 100.6, 250.4, 250.6), (green, cyan, cyan, yellow)),
                               ((500.6, 500.4, 101, 50), (red, yellow, cyan, green))]:
                item = record(2)
                for key, value in zip(item.result.probes, ms):
                    item.result.probes[key] = ProbeResult(True, "", value / 1000)
                for line in frame([item, item], width)[-3:-1]:
                    self.assertIn(green + "正常", line)
                    for value, color in zip(ms, colors):
                        self.assertRegex(line, re.escape(color) + rf" *{value:.0f}\x1b")
                self.assertNotIn("\x1b", view.format_record(item, 2))

    def test_failed_and_skipped_probes_keep_distinct_colors(self):
        item = record(1, "◐")
        item.result.probes = {("国内", 4): ProbeResult(False, "", 0.01)}
        for line in frame([item, item])[-3:-1]:
            self.assertRegex(line, re.escape(Fore.LIGHTRED_EX) + r" *×")
            self.assertEqual(len(re.findall(r"\x1b\[(?:90|97)m *-", line)), 3)

    def test_windows_of_different_sizes_do_not_wrap(self):
        item = record(26)._replace(usage=Usage(None, 65535, 65535))
        item.result.addresses = Addresses("192.168.101.234", "2001:0db8:" + ":".join(["ffff"] * 6))
        rows = [record(n) for n in range(26)] + [item]
        for width in (2, 9, 20, 41, 60, 80, 82, 83, 100, 120, 160):
            for height in (1, 3, 4, 5, 20, 29, 30, 31, 32, 35):
                with self.subTest(width=width, height=height):
                    lines = list(map(plain, frame(rows, width, height, "长事件" * 100)))
                    self.assertLessEqual(len(lines), height)
                    for line in lines:
                        cells = sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in line)
                        self.assertLess(cells, width)
                    if width >= 20:
                        self.assertTrue(any(l.lstrip("| ").startswith(">13:08:26") for l in lines))
                    if width >= 80 and height >= 30:
                        self.assertEqual(sum("13:08:" in l for l in lines), 25)
                        self.assertTrue(any("65535" in l and "100.00%" in l for l in lines))

    def test_plain_logs_and_no_control_injection(self):
        item = record(1, "◐")
        item.result.probes = {("国内", 6): ProbeResult(True, "", 0.020),
                              ("国外", 6): ProbeResult(False, "", 3)}
        item.result.addresses = Addresses(ipv6="2001:db8::35")
        attack = "\r\n\x1b[2J\x1b]0;title\x07\u2028\u202e"
        item.result.wireless.signal = attack + "80%"
        text = view.format_record(item, 2)
        self.assertEqual(text, "13:08:01 " + view.format_record(item, 2, include_time=False))
        self.assertIn("IPv4 -  IPv6 2001:db8::35", text)
        self.assertIn("国内 -/20ms 国外 -/×", text)
        self.assertNotIn("\x1b", text)
        for line in [text, *frame([item], event=attack)]:
            self.assertNotRegex(plain(line), r"[\x00-\x1f\u2028\u202e]")


if __name__ == "__main__":
    unittest.main()
