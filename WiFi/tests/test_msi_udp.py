"""运行 python -m unittest discover -s WiFi。所有清理目标和系统调用均用测试替身。"""

import unittest
from io import StringIO
from types import SimpleNamespace
from unittest.mock import Mock, patch

import msi_udp as msi


def process(pid=100, started=1.0):
    proc = Mock(pid=pid)
    proc.name.return_value = msi.MSI_EXE.name
    proc.exe.return_value = str(msi.MSI_EXE)
    proc.create_time.return_value = started
    return proc


class MonitorTests(unittest.TestCase):
    def test_port_range(self):
        for output in (b"Start Port : 49152\r\nNumber of Ports : 16384\r\n",
                       "起始端口：49152\n端口数：16384".encode()):
            with patch.object(msi.subprocess, "check_output", return_value=output):
                self.assertEqual(msi.dynamic_udp_range(), range(49152, 65536))
        with patch.object(msi.subprocess, "check_output", return_value=b"bad 65000\n9000"):
            with self.assertRaises(ValueError):
                msi.dynamic_udp_range()

    def test_only_matching_exe_and_unique_dynamic_ports(self):
        target, other, wrong_path = process(), process(101), process(102)
        other.name.return_value = "MSI_Central_Service.exe"
        wrong_path.exe.return_value = str(msi.MSI_EXE.with_name("other") / msi.MSI_EXE.name)
        procs = {p.pid: p for p in [target, other, wrong_path]}
        rows = [
            SimpleNamespace(pid=pid, laddr=SimpleNamespace(port=port))
            for pid, ports in [(100, [49999, 50000, 50000, 50009, 50010]),
                               (101, range(50000, 50009)), (102, range(50000, 50010))]
            for port in ports
        ]
        with patch.object(msi.psutil, "net_connections", return_value=rows) as connections, \
                patch.object(msi.psutil, "Process", side_effect=procs.get):
            usage = msi.measure(range(50000, 50010))
            connections.assert_called_once_with(kind="udp4")
            self.assertEqual((usage.identity, usage.count, usage.percent), ((100, 1.0), 2, 20))

    @patch.object(msi, "dynamic_udp_range", return_value=range(50000, 50100))
    @patch.object(msi, "request_cleanup")
    def test_sample_defers_cleanup_until_handled(self, request, _ports):
        monitor = msi.MsiUdpMonitor()
        target = process()
        with patch.object(msi, "measure", return_value=msi.Usage(target, 80, 100)) as measure:
            usage = monitor.sample()
            self.assertEqual(usage.percent, 80)
            self.assertIsNone(monitor.worker)
            self.assertIsNone(monitor.triggered)
            request.assert_not_called()
            monitor.handle_usage(usage)
            monitor.worker.join(timeout=1)
            measure.assert_called_once()
            request.assert_called_once_with((100, 1.0), monitor.report)

    @patch.object(msi, "dynamic_udp_range", return_value=range(49152, 65536))
    @patch.object(msi, "request_cleanup")
    def test_once_per_threshold_crossing(self, request, _ports):
        monitor = msi.MsiUdpMonitor()
        target = process()
        with patch.object(msi, "measure") as measure:
            for count, expected_calls in [(13107, 0), (13108, 1), (16325, 1), (0, 1), (16325, 2)]:
                measure.return_value = msi.Usage(target if count else None, count, 16384)
                usage = monitor.sample()
                self.assertEqual(usage.count, count)
                monitor.handle_usage(usage)
                if monitor.worker:
                    monitor.worker.join(timeout=1)
                self.assertEqual(request.call_count, expected_calls)
            request.assert_called_with((100, 1.0), monitor.report)

    @patch("sys.stdout", new_callable=StringIO)
    @patch.object(msi, "cleanup", return_value=False)
    def test_trigger_and_worker_report_to_event_line(self, cleanup, output):
        events = []
        monitor = msi.MsiUdpMonitor(report=events.append)
        monitor.handle_usage(msi.Usage(process(), 80, 100))
        monitor.worker.join(timeout=1)
        cleanup.assert_called_once_with((100, 1.0))
        self.assertEqual(output.getvalue(), "")
        self.assertEqual(len(events), 2)
        self.assertIn("触发一次清理", events[0])
        self.assertIn("取消本次清理", events[1])

    @patch.object(msi, "dynamic_udp_range", return_value=range(50000, 50100))
    def test_recheck_pid_creation_time_and_usage_before_kill(self, _ports):
        target = process()
        with patch.object(msi, "measure") as measure:
            measure.return_value = msi.Usage(target, 80, 100)
            self.assertFalse(msi.cleanup((100, 0.5)))
            self.assertFalse(msi.cleanup((101, 1.0)))
            measure.return_value = msi.Usage(target, 79, 100)
            self.assertFalse(msi.cleanup((100, 1.0)))
            target.kill.assert_not_called()
            measure.return_value = msi.Usage(target, 80, 100)
            self.assertTrue(msi.cleanup((100, 1.0)))
            target.kill.assert_called_once_with()

    @patch("sys.stdout", new_callable=StringIO)
    def test_unavailable_range_never_triggers(self, output):
        events = []
        monitor = msi.MsiUdpMonitor(report=events.append)
        with patch.object(msi, "dynamic_udp_range", side_effect=OSError("netsh unavailable")) as read, \
                patch.object(msi, "measure") as measure:
            for _ in range(2):
                usage = monitor.sample()
                self.assertIsNone(usage)
                monitor.handle_usage(usage)
            self.assertIsNone(monitor.worker)
            read.assert_called_once()
            measure.assert_not_called()
            self.assertEqual(output.getvalue(), "")
            self.assertEqual(len(events), 1)
            self.assertIn("UDP 检测失败", events[0])

    def test_process_exiting_between_sample_and_handling(self):
        monitor = msi.MsiUdpMonitor()
        target = process()
        usage = msi.Usage(target, 80, 100)
        target.create_time.side_effect = msi.psutil.NoSuchProcess(target.pid)
        with patch.object(msi, "request_cleanup") as request:
            monitor.handle_usage(usage)
            self.assertIsNone(monitor.worker)
            request.assert_not_called()

    def test_access_denied_requests_only_helper(self):
        with patch.object(msi, "cleanup", side_effect=msi.psutil.AccessDenied(100)), \
                patch.object(msi.ctypes, "windll", create=True) as windows, \
                patch.object(msi.psutil, "Process", side_effect=msi.psutil.NoSuchProcess(100)):
            launch = windows.shell32.ShellExecuteW
            launch.return_value = 42
            msi.request_cleanup((100, 1.0))
            args = launch.call_args.args
            self.assertEqual(args[1:3], ("runas", msi.sys.executable))
            self.assertIn("msi_udp.py", args[3])
            self.assertIn("--cleanup 100 1.0", args[3])
            self.assertNotIn("ZJUWLAN-Secure.py", args[3])


if __name__ == "__main__":
    unittest.main()
