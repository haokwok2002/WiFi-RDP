"""模拟无线状态和外网探测，测试过程中不操作真实网络或发送邮件。"""

from importlib import import_module
from io import StringIO
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import ANY, DEFAULT, Mock, call, patch

from msi_udp import Usage


guard = import_module("ZJUWLAN-Secure")
WifiState = guard.WifiState


class MailSettingsTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(guard.load_mail_settings.cache_clear)
        self.path = Path(temp.name) / "settings.local.json"
        self.example = guard.SCRIPT_DIR / "settings.example.json"

    def test_missing_or_blank_settings_do_not_send_mail(self):
        for path in (self.path, self.example):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "settings.local.json"):
                guard.load_mail_settings(path)

    def test_disabled_notifications_skip_settings(self):
        with patch.object(guard, "MONITOR_IPV4", False), \
                patch.object(guard, "load_mail_settings") as load, \
                patch.object(guard.shutil, "which", return_value=None), \
                self.assertRaisesRegex(RuntimeError, "curl.exe"):
            guard.main()
        load.assert_not_called()

    def test_notify_uses_only_local_settings(self):
        config = json.loads(self.example.read_text(encoding="utf-8"))
        config.update(SENDER_EMAIL="sender@example.org", SENDER_AUTH_CODE="test-code",
                      RECEIVER_EMAIL="receiver@example.org")
        self.path.write_text(json.dumps(config), encoding="utf-8-sig")
        settings = guard.load_mail_settings(self.path)
        with patch.object(guard, "load_mail_settings", return_value=settings), \
                patch.object(guard.smtplib, "SMTP_SSL") as smtp:
            self.assertTrue(guard.send_ip_update_email("192.0.2.1", report=Mock()))
        session = smtp.return_value.__enter__.return_value
        session.login.assert_called_once_with(config["SENDER_EMAIL"], config["SENDER_AUTH_CODE"])
        message = session.send_message.call_args.args[0]
        self.assertEqual(message["To"], config["RECEIVER_EMAIL"])
        self.assertEqual(message["Subject"], config["EMAIL_SUBJECT"])
        self.assertNotIn(config["SENDER_AUTH_CODE"], message.as_string())


class WifiStateTests(unittest.TestCase):
    def test_interface_states(self):
        cases = [
            ("Name : WLAN\nState : connected\nSSID : ZJUWLAN-Secure", WifiState.CONNECTED),
            ("名称 : WLAN\n状态 : 已连接\nSSID : ZJUWLAN-Secure", WifiState.CONNECTED),
            ("名称：WLAN\n状态：已断开连接", WifiState.DISCONNECTED),
            ("Name : WLAN\nState : disconnected", WifiState.DISCONNECTED),
            ("Name : WLAN\nState : connected\nSSID : Guest", WifiState.DISCONNECTED),
            ("Name : WLAN\nState : associating", WifiState.UNKNOWN),
            ("Name : WLAN\nState : connected\nAP BSSID : 00:11:22:33:44:55", WifiState.UNKNOWN),
            ("Access denied", WifiState.UNKNOWN),
        ]
        for output, expected in cases:
            with self.subTest(output=output):
                self.assertEqual(guard.parse_wifi_state(output)[0], expected)

    def test_only_uses_configured_interface(self):
        other = "Name : WLAN 2\nState : connected\nSSID : ZJUWLAN-Secure"
        wlan = "Name : WLAN\nState : disconnected"
        for output in (other + "\n\n" + wlan, wlan + "\n\n" + other):
            self.assertEqual(guard.parse_wifi_state(output)[0], WifiState.DISCONNECTED)
        self.assertEqual(guard.parse_wifi_state(other)[0], WifiState.UNKNOWN)

    def test_query_timeout_does_not_mean_disconnected(self):
        with patch.object(guard.subprocess, "run", side_effect=subprocess.TimeoutExpired("netsh", 1)):
            state, reason = guard.get_wifi_state()
        self.assertEqual(state, WifiState.UNKNOWN)
        self.assertTrue(reason)

    def test_netsh_failure_ignores_partial_output(self):
        cmd = Mock(returncode=1, stdout=b"Name : WLAN\nState : disconnected")
        with patch.object(guard.subprocess, "run", return_value=cmd):
            self.assertEqual(guard.get_wifi_state()[0], WifiState.UNKNOWN)

    def test_wireless_details_share_one_query(self):
        output = ("名称: WLAN\n状态: 已连接\nSSID: ZJUWLAN-Secure\n"
                  "AP BSSID: 00:11:22:33:44:55\n信号: 83%")
        with patch.object(guard, "read_wifi_interfaces", return_value=(output, "")) as read:
            info = guard.read_wireless()
        self.assertEqual(info, guard.WirelessInfo(
            WifiState.CONNECTED, "已连接", guard.WIFI_NAME, "00:11:22:33:44:55", "83%"
        ))
        read.assert_called_once()


OK = guard.ProbeResult(True, "Huawei", 0.02)
FAIL = guard.ProbeResult(False, "请求超时", 3.0)
ONLINE = {("国内", 4): OK, ("国外", 4): OK}
OFFLINE = {("国内", 4): FAIL, ("国外", 4): FAIL}
DUAL = guard.Addresses("192.0.2.10", "2001:db8::1")
DOMESTIC_DOWN = {("国内", 4): FAIL, ("国内", 6): FAIL, ("国外", 4): FAIL, ("国外", 6): OK}


class ReconnectTests(unittest.TestCase):
    def setUp(self):
        radio = guard.WirelessInfo(WifiState.CONNECTED, "已连接", guard.WIFI_NAME, "00:11:22:33:44:55")
        self.expected = guard.NetworkCheck(radio, DUAL, DOMESTIC_DOWN, 3.0)
        self.report = Mock()
        commands = patch.object(guard.subprocess, "run", return_value=Mock(returncode=0))
        self.run_netsh = commands.start()
        self.addCleanup(commands.stop)
        reads = patch.multiple(guard, read_wireless=DEFAULT, read_addresses=DEFAULT)
        self.reads = reads.start()
        self.addCleanup(reads.stop)
        self.reads["read_wireless"].return_value = radio
        self.reads["read_addresses"].return_value = DUAL

    def commands(self):
        commands = [entry.args[0] for entry in self.run_netsh.call_args_list]
        for command in commands:
            self.assertEqual(command[:2], ["netsh", "wlan"])
            self.assertIn("interface=WLAN", command)
        return [command[2] for command in commands]

    def test_disconnected_link_connects_without_issuing_disconnect(self):
        self.assertTrue(guard.reconnect_wifi(self.report))
        self.assertEqual(self.commands(), ["add", "connect"])
        self.assertIn("name=ZJUWLAN-Secure", self.run_netsh.call_args.args[0])

    def test_confirmed_domestic_outage_rebuilds_link(self):
        self.assertTrue(guard.reconnect_wifi(self.report, restart_link=True, expected=self.expected))
        self.assertEqual(self.commands(), ["add", "disconnect", "connect"])
        self.assertIn("name=ZJUWLAN-Secure", self.run_netsh.call_args.args[0])
        self.assertIn("10 秒", self.report.call_args.args[0])

    def test_import_failure_keeps_existing_link(self):
        self.run_netsh.return_value.returncode = 1
        self.assertFalse(guard.reconnect_wifi(self.report, restart_link=True, expected=self.expected))
        self.assertEqual(self.commands(), ["add"])

    def test_change_during_domestic_recheck_cancels_disconnect(self):
        radio = self.expected.wireless
        for current, addresses in (
            (radio._replace(state=WifiState.UNKNOWN), DUAL),
            (radio._replace(bssid="00:11:22:33:44:66"), DUAL),
            (radio, DUAL._replace(ipv6="2001:db8::2")),
        ):
            with self.subTest(current=current, addresses=addresses):
                self.run_netsh.reset_mock()
                self.reads["read_wireless"].return_value = current
                self.reads["read_addresses"].return_value = addresses
                self.assertFalse(guard.reconnect_wifi(self.report, restart_link=True, expected=self.expected))
                self.assertEqual(self.commands(), ["add"])

    def test_disconnect_timeout_still_attempts_connect_and_waits_even_on_error(self):
        self.run_netsh.side_effect = [
            Mock(returncode=0), subprocess.TimeoutExpired("netsh", 5), Mock(returncode=1),
        ]
        self.assertTrue(guard.reconnect_wifi(self.report, restart_link=True, expected=self.expected))
        self.assertEqual(self.commands(), ["add", "disconnect", "connect"])
        self.assertIn("10 秒", self.report.call_args.args[0])


class GuardianLoopFixture(unittest.TestCase):
    def setUp(self):
        patches = patch.multiple(
            guard, read_wireless=DEFAULT, probe_internet=DEFAULT,
            read_addresses=DEFAULT, send_ip_update_email=DEFAULT,
            reconnect_wifi=DEFAULT, MsiUdpMonitor=DEFAULT,
        )
        self.mocks = patches.start()
        self.addCleanup(patches.stop)
        self.udp = self.mocks["MsiUdpMonitor"].return_value
        self.udp.sample.return_value = None
        self.mocks["read_addresses"].return_value = guard.Addresses(ipv4="192.0.2.10")
        self.mocks["send_ip_update_email"].return_value = True
        self.mocks["probe_internet"].return_value = OFFLINE
        self.mocks["reconnect_wifi"].return_value = True
        self.now = 0.0

    def advance(self, seconds):
        self.now += seconds

    def run_rounds(self, states):
        radio = self.mocks["read_wireless"]
        radio.side_effect = [guard.WirelessInfo(s, s.name) for s in states]
        with patch.object(guard.time, "monotonic", side_effect=lambda: self.now), \
                patch.object(guard.time, "sleep", side_effect=self.advance) as sleep, \
                patch("sys.stdout", new_callable=StringIO) as output:
            with self.assertRaises(StopIteration):
                guard.main_loop()
        self.assertEqual(radio.call_count, len(states) + 1)
        return sleep, output.getvalue()


class ProbeScheduleTests(GuardianLoopFixture):
    def test_wifi_address_and_domestic_checks_share_the_ten_second_round(self):
        address_times = []
        rounds = []
        udp_times = []

        def addresses(interface):
            address_times.append(self.now)
            return DUAL

        def sample():
            udp_times.append(self.now)
            return Usage(None, 12, 100)

        def probe(versions, regions=guard.REGIONS):
            rounds.append((self.now, regions))
            return {(region, v): OK for region in regions for v in versions}

        self.mocks["read_addresses"].side_effect = addresses
        self.udp.sample.side_effect = sample
        self.mocks["probe_internet"].side_effect = probe
        _, output = self.run_rounds([WifiState.CONNECTED] * 13)
        self.assertEqual(address_times, list(range(0, 121, 10)))
        self.assertEqual([t for t, regions in rounds if "国内" in regions], address_times)
        self.assertEqual([t for t, regions in rounds if "国外" in regions], [0, 60, 120])
        self.assertEqual(output.count("国内 20ms/20ms 国外 -/-"), 10)
        self.assertEqual(output.count("国内 20ms/20ms 国外 20ms/20ms"), 3)
        self.assertNotIn("国内 -/- 国外 -/-", output)
        self.assertEqual(output.count("MSI UDP"), 13)
        self.assertNotIn("异常", output)
        self.assertEqual(udp_times, [0, 60, 120])
        self.assertEqual(self.udp.handle_usage.call_args_list, [call(Usage(None, 12, 100))] * 3)
        self.assertEqual(output.count("MSI UDP 12/100"), 3)
        self.assertEqual(output.count("MSI UDP -/-"), 10)
        self.mocks["reconnect_wifi"].assert_not_called()

    def test_disconnected_wifi_waits_ten_seconds_then_rechecks_immediately(self):
        times = []
        self.mocks["read_addresses"].side_effect = lambda _: times.append(self.now) or guard.Addresses()
        self.mocks["reconnect_wifi"].side_effect = lambda **kwargs: times.append(self.now) or True
        self.run_rounds([WifiState.DISCONNECTED] * 3 + [WifiState.UNKNOWN])
        self.assertEqual(times, [0, 10, 10, 20])
        self.mocks["probe_internet"].assert_not_called()
        self.mocks["reconnect_wifi"].assert_called_once()

    def test_udp_keeps_its_own_schedule_without_wifi_or_probes(self):
        times = []

        def sample():
            times.append(self.now)
            return Usage(None, 80, 100)

        self.udp.sample.side_effect = sample
        self.run_rounds([WifiState.UNKNOWN] * 13)
        self.assertEqual(times, [0, 60, 120])
        self.assertEqual(self.udp.handle_usage.call_args_list, [call(Usage(None, 80, 100))] * 3)
        self.mocks["probe_internet"].assert_not_called()

    def test_udp_does_not_recheck_high_sample_between_readings(self):
        self.udp.sample.side_effect = [Usage(None, 88, 100), None, Usage(None, 0, 100)]
        self.mocks["probe_internet"].return_value = ONLINE
        _, output = self.run_rounds([WifiState.CONNECTED] * 13)
        self.assertEqual(self.udp.handle_usage.call_args_list, [
            call(Usage(None, 88, 100)), call(None), call(Usage(None, 0, 100)),
        ])
        self.assertEqual(output.count("MSI UDP 88/100"), 1)
        self.assertEqual(output.count("MSI UDP 0/100"), 1)
        self.assertEqual(output.count("MSI UDP"), 13)

    def test_domestic_recheck_follows_two_actual_failures_ten_seconds_apart(self):
        attempts = []

        def fail(versions, regions):
            attempts.append((self.now, regions))
            return {(region, 4): FAIL for region in regions}

        self.mocks["probe_internet"].side_effect = fail
        _, output = self.run_rounds([WifiState.CONNECTED] * 3)
        self.assertEqual(attempts, [(0, guard.REGIONS), (10, ("国内",)), (10, ("国内",))])
        self.assertEqual(output.count("[国内探测]"), 2)
        self.udp.sample.assert_called_once()
        self.mocks["reconnect_wifi"].assert_called_once()
        self.assertTrue(self.mocks["reconnect_wifi"].call_args.kwargs["restart_link"])

    def test_unavailable_address_breaks_the_domestic_failure_streak(self):
        address = guard.Addresses(ipv4="192.0.2.10")
        self.mocks["read_addresses"].side_effect = [address, guard.Addresses(), address]
        self.mocks["probe_internet"].side_effect = [OFFLINE, {("国内", 4): FAIL}]
        _, output = self.run_rounds([WifiState.CONNECTED] * 3)
        self.assertEqual(output.count("所有可测协议均失败 1/2"), 2)
        self.mocks["reconnect_wifi"].assert_not_called()

    def test_foreign_check_always_runs_with_domestic_after_a_missed_round(self):
        def probe(versions, regions):
            return {(region, 4): OK for region in regions}

        self.mocks["probe_internet"].side_effect = probe
        self.run_rounds([WifiState.CONNECTED] * 6 + [WifiState.UNKNOWN] + [WifiState.CONNECTED] * 2)
        self.assertEqual(self.mocks["probe_internet"].call_args_list[-2:], [
            call([4], regions=guard.REGIONS), call([4], regions=("国内",)),
        ])

    def test_handoff_notifies_new_ip_on_next_domestic_check(self):
        self.mocks["read_addresses"].side_effect = [
            guard.Addresses(ipv4="192.0.2.10"), guard.Addresses(ipv4="192.0.2.11"),
        ]
        self.mocks["probe_internet"].side_effect = [ONLINE, {("国内", 4): OK}]
        sent = []
        self.mocks["send_ip_update_email"].side_effect = lambda ip, report: sent.append((self.now, ip))
        with patch.dict(guard.os.environ, WIFI_GUARDIAN_NOTIFIED_IPV4="192.0.2.10"):
            self.run_rounds([WifiState.CONNECTED] * 2)
            self.assertNotIn("WIFI_GUARDIAN_NOTIFIED_IPV4", guard.os.environ)
        self.assertEqual(sent, [(10, "192.0.2.11")])

    def test_foreign_deadline_waits_for_address_and_skips_missed_intervals(self):
        address = guard.Addresses(ipv4="192.0.2.10")
        self.mocks["read_addresses"].side_effect = [
            guard.Addresses(), address, address, guard.Addresses(), address, address, address,
        ]
        foreign_times = []

        def probe(versions, regions=guard.REGIONS):
            if "国外" in regions:
                foreign_times.append(self.now)
                if len(foreign_times) == 1:
                    self.advance(59)
                return {("国内", 4): OK, ("国外", 4): FAIL}
            return {("国内", 4): OK}

        self.mocks["probe_internet"].side_effect = probe
        # 国外检测在第 70 秒到期。第 79 秒无地址，第 89 秒无线未知并暂停 125 秒。
        def simulate_pause(*args):
            if self.now == 89:
                self.advance(125)

        with patch.object(guard.GuardianConsole, "update", side_effect=simulate_pause):
            self.run_rounds([WifiState.CONNECTED] * 4 + [WifiState.UNKNOWN] + [WifiState.CONNECTED] * 2)
        self.assertEqual(foreign_times, [10, 214])
        self.assertEqual(self.udp.sample.call_count, 3)  # 0、69、214 秒，不补发。

    def test_skipped_foreign_probes_do_not_count_as_failures(self):
        radio = guard.WirelessInfo(WifiState.CONNECTED, "已连接")
        result = guard.NetworkCheck(radio, DUAL, {("国内", 4): OK, ("国内", 6): OK}, 0.1)
        self.assertEqual(result.label, "网络正常")
        partial = result._replace(probes={("国内", 4): OK, ("国内", 6): FAIL})
        self.assertEqual(partial.label, "部分异常")
        skipped = result._replace(probes={})
        self.assertEqual((skipped.online, skipped.marker, skipped.label), (False, "-", "未测"))
        self.assertFalse(skipped._replace(addresses=guard.Addresses()).skipped)


class GuardianLoopTests(GuardianLoopFixture):
    def setUp(self):
        super().setUp()
        # 这些场景逐轮模拟故障和恢复，真实间隔由 ProbeScheduleTests 单独验证。
        interval = patch.multiple(guard, CHECK_INTERVAL=1, MSI_UDP_CHECK_INTERVAL=1)
        interval.start()
        self.addCleanup(interval.stop)

    def test_all_probes_failing_rechecks_only_domestic_before_reconnect(self):
        probe = self.mocks["probe_internet"]
        domestic_failure = {("国内", 4): FAIL}
        probe.side_effect = [OFFLINE, domestic_failure, domestic_failure]
        with patch.object(guard.GuardianConsole, "event") as event:
            sleep, _ = self.run_rounds([WifiState.CONNECTED] * 3)
        self.assertEqual(probe.call_args_list, [
            call([4], regions=guard.REGIONS), call([4], regions=("国内",)), call([4], regions=("国内",)),
        ])
        self.assertEqual(self.mocks["read_addresses"].call_args_list, [call("WLAN")] * 3)
        self.assertEqual(self.udp.sample.call_count, 2)
        reconnect = self.mocks["reconnect_wifi"]
        reconnect.assert_called_once_with(report=event, restart_link=True, expected=ANY)
        self.assertEqual(reconnect.call_args.kwargs["expected"].probes, domestic_failure)
        self.assertTrue(any("国内" in c.args[0] for c in event.call_args_list))
        sleep.assert_any_call(10)
        self.mocks["send_ip_update_email"].assert_not_called()

    def test_ipv6_only_domestic_failure_triggers_reconnect_even_if_abroad_works(self):
        self.mocks["read_addresses"].return_value = guard.Addresses(ipv6="2001:db8::1")
        failed = {("国内", 6): FAIL, ("国外", 6): OK}
        self.mocks["probe_internet"].side_effect = [failed, failed, {("国内", 6): FAIL}]
        self.run_rounds([WifiState.CONNECTED] * 3)
        self.mocks["probe_internet"].assert_called_with([6], regions=("国内",))
        self.mocks["reconnect_wifi"].assert_called_once()
        self.mocks["send_ip_update_email"].assert_not_called()

    def test_either_domestic_version_working_resets_failures(self):
        self.mocks["read_addresses"].return_value = DUAL
        self.mocks["probe_internet"].side_effect = [
            DOMESTIC_DOWN, {**DOMESTIC_DOWN, ("国内", 4): OK},
            DOMESTIC_DOWN, {**DOMESTIC_DOWN, ("国内", 6): OK}, DOMESTIC_DOWN,
        ]
        self.run_rounds([WifiState.CONNECTED] * 5)
        self.assertEqual(self.udp.sample.call_count, 5)
        self.mocks["reconnect_wifi"].assert_not_called()

    def test_no_address_and_unknown_state_reset_domestic_failures(self):
        address = guard.Addresses(ipv4="192.0.2.10")
        self.mocks["read_addresses"].side_effect = [address, guard.Addresses(), address, address, address]
        self.run_rounds([WifiState.CONNECTED] * 3 + [WifiState.UNKNOWN, WifiState.CONNECTED])
        self.assertEqual(self.mocks["probe_internet"].call_args_list,
                         [call([4], regions=guard.REGIONS)] + [call([4], regions=("国内",))] * 2)
        self.assertEqual(self.udp.sample.call_count, 5)
        self.mocks["reconnect_wifi"].assert_not_called()

    def test_missing_or_unstarted_probe_does_not_confirm_domestic_failure(self):
        self.mocks["read_addresses"].return_value = DUAL
        missing = {("国内", 4): FAIL, ("国外", 4): OK}
        unstarted = guard.ProbeResult(False, "请求未启动", 0.0, attempted=False)
        probe = self.mocks["probe_internet"]
        probe.side_effect = [
            DOMESTIC_DOWN, missing, DOMESTIC_DOWN, {**DOMESTIC_DOWN, ("国内", 6): unstarted},
            DOMESTIC_DOWN, DOMESTIC_DOWN, {("国内", 4): FAIL, ("国内", 6): unstarted},
        ]
        sleep, _ = self.run_rounds([WifiState.CONNECTED] * 7)
        self.assertEqual(probe.call_args_list, [call([4, 6], regions=guard.REGIONS)] + [call([4, 6], regions=("国内",))] * 6)
        self.mocks["reconnect_wifi"].assert_not_called()
        self.assertNotIn(call(10), sleep.call_args_list)

    def test_domestic_failures_on_different_addresses_do_not_accumulate(self):
        self.mocks["read_addresses"].side_effect = [DUAL, DUAL._replace(ipv4="192.0.2.20"), DUAL]
        self.mocks["probe_internet"].return_value = DOMESTIC_DOWN
        self.run_rounds([WifiState.CONNECTED] * 3)
        self.assertEqual(self.udp.sample.call_count, 3)
        self.mocks["reconnect_wifi"].assert_not_called()

    def test_domestic_recheck_cancels_if_wifi_state_changed(self):
        for state in (WifiState.UNKNOWN, WifiState.DISCONNECTED):
            with self.subTest(state=state):
                self.mocks["read_wireless"].reset_mock()
                self.mocks["probe_internet"].reset_mock()
                self.udp.sample.reset_mock()
                self.run_rounds([WifiState.CONNECTED, WifiState.CONNECTED, state])
                self.assertEqual(self.udp.sample.call_count, 2)
                self.assertEqual(self.mocks["probe_internet"].call_args_list,
                                 [call([4], regions=guard.REGIONS), call([4], regions=("国内",))])
                self.mocks["reconnect_wifi"].assert_not_called()

    def test_domestic_recheck_cancels_if_address_changed_or_lost(self):
        for address in (DUAL._replace(ipv4="192.0.2.20"), DUAL._replace(ipv6=None), guard.Addresses()):
            with self.subTest(address=address):
                self.mocks["read_wireless"].reset_mock()
                self.mocks["probe_internet"].reset_mock()
                self.udp.sample.reset_mock()
                self.mocks["read_addresses"].side_effect = [DUAL, DUAL, address]
                self.mocks["probe_internet"].return_value = DOMESTIC_DOWN
                self.run_rounds([WifiState.CONNECTED] * 3)
                self.assertEqual(self.udp.sample.call_count, 2)
                self.assertEqual(self.mocks["probe_internet"].call_args_list,
                                 [call([4, 6], regions=guard.REGIONS), call([4, 6], regions=("国内",))])
                self.mocks["reconnect_wifi"].assert_not_called()

    def test_domestic_recovery_on_recheck_resets_failures(self):
        self.mocks["read_addresses"].return_value = DUAL
        self.mocks["probe_internet"].side_effect = [
            DOMESTIC_DOWN, DOMESTIC_DOWN, {("国内", 4): FAIL, ("国内", 6): OK}, DOMESTIC_DOWN,
        ]
        self.run_rounds([WifiState.CONNECTED] * 4)
        self.assertEqual(self.udp.sample.call_count, 3)
        self.mocks["reconnect_wifi"].assert_not_called()

    def test_both_reconnect_reasons_wait_ten_seconds_before_next_round(self):
        rounds = []
        self.udp.sample.side_effect = lambda: rounds.append(self.now)
        self.mocks["probe_internet"].side_effect = [OFFLINE, OFFLINE, {("国内", 4): FAIL}]
        states = [WifiState.CONNECTED] * 3 + [WifiState.DISCONNECTED] * 3 + [WifiState.UNKNOWN]
        sleep, _ = self.run_rounds(states)
        self.assertEqual(rounds, [0, 1, 11, 12, 22])
        self.assertEqual(sleep.call_args_list.count(call(10)), 2)
        reconnects = self.mocks["reconnect_wifi"].call_args_list
        self.assertEqual(len(reconnects), 2)
        self.assertTrue(reconnects[0].kwargs["restart_link"])
        self.assertFalse(reconnects[1].kwargs.get("restart_link", False))

    def test_disconnect_and_domestic_failure_counts_are_independent(self):
        states = [
            WifiState.DISCONNECTED, WifiState.UNKNOWN, WifiState.DISCONNECTED,
            WifiState.CONNECTED, WifiState.DISCONNECTED, WifiState.CONNECTED, WifiState.UNKNOWN,
        ]
        self.run_rounds(states)
        self.assertEqual(self.udp.sample.call_count, len(states))
        self.mocks["reconnect_wifi"].assert_not_called()
        self.assertEqual(self.mocks["probe_internet"].call_args_list,
                         [call([4], regions=guard.REGIONS), call([4], regions=("国内",))])

    def test_confirmed_disconnect_requests_reconnect(self):
        sleep, _ = self.run_rounds([WifiState.DISCONNECTED] * 3)
        sleep.assert_any_call(10)
        self.mocks["reconnect_wifi"].assert_called_once()
        self.mocks["probe_internet"].assert_not_called()

    def test_cancel_reconnect_if_final_check_no_longer_confirms_disconnect(self):
        for state in (WifiState.CONNECTED, WifiState.UNKNOWN):
            with self.subTest(state=state):
                self.mocks["read_wireless"].reset_mock()
                self.run_rounds([WifiState.DISCONNECTED, WifiState.DISCONNECTED, state])
                self.mocks["reconnect_wifi"].assert_not_called()

    def test_notify_once_after_internet_recovers(self):
        events = Mock()
        events.attach_mock(self.mocks["probe_internet"], "probe")
        events.attach_mock(self.mocks["send_ip_update_email"], "notify")
        events.probe.side_effect = [OFFLINE, ONLINE, ONLINE]
        self.run_rounds([WifiState.CONNECTED] * 3)
        self.assertEqual(events.mock_calls, [
            call.probe([4], regions=guard.REGIONS), call.probe([4], regions=("国内",)),
            call.notify("192.0.2.10", report=ANY), call.probe([4], regions=("国内",)),
        ])

    def test_no_address_still_samples_udp_and_never_reconnects(self):
        self.mocks["read_addresses"].return_value = guard.Addresses()
        _, output = self.run_rounds([WifiState.CONNECTED] * 3)
        self.assertIn("无可用地址", output)
        self.assertEqual(self.udp.sample.call_count, 3)
        self.mocks["probe_internet"].assert_not_called()
        self.mocks["reconnect_wifi"].assert_not_called()
        self.mocks["send_ip_update_email"].assert_not_called()

    def test_ipv6_only_can_be_online_without_sending_ipv4_mail(self):
        self.mocks["read_addresses"].return_value = guard.Addresses(ipv6="2606:4700::1")
        self.mocks["probe_internet"].return_value = {("国内", 6): OK, ("国外", 6): OK}
        _, output = self.run_rounds([WifiState.CONNECTED])
        self.mocks["probe_internet"].assert_called_once_with([6], regions=guard.REGIONS)
        self.assertIn("正常", output)
        self.assertIn("国内 -/20ms", output)
        self.mocks["send_ip_update_email"].assert_not_called()

    def test_foreign_success_allows_mail_without_suppressing_domestic_reconnect(self):
        self.mocks["read_addresses"].return_value = DUAL
        self.mocks["probe_internet"].side_effect = [
            DOMESTIC_DOWN, DOMESTIC_DOWN, {("国内", 4): FAIL, ("国内", 6): FAIL},
        ]
        _, output = self.run_rounds([WifiState.CONNECTED] * 3)
        self.mocks["probe_internet"].assert_called_with([4, 6], regions=("国内",))
        self.mocks["send_ip_update_email"].assert_called_once_with("192.0.2.10", report=ANY)
        self.assertIn("国内异常", output)
        self.assertIn("国内 IPv4 请求超时", output)
        self.mocks["reconnect_wifi"].assert_called_once()

    def test_changed_ip_during_outage_and_retry_after_mail_failure(self):
        self.mocks["read_addresses"].side_effect = [
            guard.Addresses(f"192.0.2.{n}") for n in [1, 2, 3, 3, 3]
        ]
        self.mocks["probe_internet"].side_effect = [ONLINE, OFFLINE, ONLINE, ONLINE, ONLINE]
        notify = self.mocks["send_ip_update_email"]
        notify.side_effect = [True, False, True]
        self.run_rounds([WifiState.CONNECTED] * 5)
        self.assertEqual(notify.call_args_list, [
            call("192.0.2.1", report=ANY), call("192.0.2.3", report=ANY),
            call("192.0.2.3", report=ANY),
        ])

    def test_ipv6_changes_do_not_resend_ipv4_or_force_reconnect(self):
        self.mocks["read_addresses"].side_effect = [
            guard.Addresses("192.0.2.10", f"2606:4700::{n}") for n in (1, 2, 3)
        ]
        self.mocks["probe_internet"].return_value = {
            ("国内", 4): OK, ("国内", 6): OK, ("国外", 4): FAIL, ("国外", 6): FAIL,
        }
        _, output = self.run_rounds([WifiState.CONNECTED] * 3)
        self.assertIn("国外异常", output)
        self.assertIn("2606:4700::3", output)
        self.mocks["send_ip_update_email"].assert_called_once_with("192.0.2.10", report=ANY)
        self.mocks["reconnect_wifi"].assert_not_called()

    def test_five_stages_precede_actions_and_skips_do_not_stop_udp(self):
        actions = []

        def record(name):
            def callback(*args, **kwargs):
                actions.append(name)
            return callback

        self.mocks["probe_internet"].return_value = ONLINE
        with patch.object(guard.GuardianConsole, "update", side_effect=record("output")):
            self.udp.sample.side_effect = record("udp")
            self.udp.handle_usage.side_effect = record("cleanup")
            self.mocks["send_ip_update_email"].side_effect = record("mail")
            self.run_rounds([WifiState.CONNECTED, WifiState.UNKNOWN, WifiState.DISCONNECTED])
        self.assertEqual(actions, ["udp", "output", "cleanup", "mail",
                                   "udp", "output", "cleanup", "udp", "output", "cleanup"])
        self.assertEqual(self.mocks["read_addresses"].call_args_list, [call("WLAN")] * 3)
        self.mocks["probe_internet"].assert_called_once_with([4], regions=guard.REGIONS)


if __name__ == "__main__":
    unittest.main()
