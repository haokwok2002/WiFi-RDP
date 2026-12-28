"""监测 MSI Center 占用的 Windows IPv4 动态 UDP 端口。"""

import ctypes
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import NamedTuple, Optional

import psutil


MSI_UDP_THRESHOLD = 80  # 单个 MSI.CentralServer.exe 占动态端口池的百分比
MSI_EXE = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / (
    "MSI/MSI Center/MSI.CentralServer.exe"
)
NETSH = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/netsh.exe"
MONITOR_ERRORS = (OSError, psutil.Error, ValueError, subprocess.SubprocessError)


def dynamic_udp_range():
    """兼容中英文 netsh。读不到实际范围时不猜测阈值。"""
    output = subprocess.check_output(
        [str(NETSH), "int", "ipv4", "show", "dynamicport", "udp"],
        stderr=subprocess.DEVNULL, timeout=1,
    )
    start, size = map(int, re.findall(rb"(?m)([0-9]+)[ \t\r]*$", output))
    if not (0 < start < 65536 and 0 < size <= 65536 - start):
        raise ValueError("无效的 UDP 动态端口范围")
    return range(start, start + size)


class Usage(NamedTuple):
    process: Optional[psutil.Process]
    count: int
    capacity: int

    @property
    def percent(self):
        return self.count * 100 / self.capacity

    @property
    def identity(self):
        return (self.process.pid, self.process.create_time()) if self.process else None


def measure(ports):
    """按 PID 去重本地端口。若存在多个实例，只处理占用最高的单个实例。"""
    by_pid = {}
    for entry in psutil.net_connections(kind="udp4"):
        if entry.pid and entry.laddr and entry.laddr.port in ports:
            by_pid.setdefault(entry.pid, set()).add(entry.laddr.port)

    for pid, used in sorted(by_pid.items(), key=lambda pair: len(pair[1]), reverse=True):
        try:
            proc = psutil.Process(pid)
            if proc.name().casefold() != MSI_EXE.name.casefold():
                continue
            if Path(proc.exe()) == MSI_EXE:
                return Usage(proc, len(used), len(ports))
        except psutil.NoSuchProcess:
            continue
    return Usage(None, 0, len(ports))


def cleanup(identity):
    """在实际执行时重读端口、路径和创建时间，避免误清理复用 PID 的进程。"""
    usage = measure(dynamic_udp_range())
    if not usage.process or usage.identity != identity or usage.percent < MSI_UDP_THRESHOLD:
        return False
    usage.process.kill()
    return True


def request_cleanup(identity, report=print):
    """仅在需要时向 Windows 请求管理员权限，不提升整个 WiFi 脚本。"""
    pid, started = identity
    try:
        try:
            if not cleanup(identity):
                report(f"[MSI] PID {pid} 或端口占用已变化，取消本次清理。")
                return
        except psutil.AccessDenied:
            args = subprocess.list2cmdline([
                "-I", "-B", str(Path(__file__).resolve()), "--cleanup", str(pid), str(started),
            ])
            result = ctypes.windll.shell32.ShellExecuteW(
                None, "runas", sys.executable, args, None, 0,
            )
            if result <= 32:
                raise OSError(f"管理员授权未成功，Windows 返回 {result}")
        # ShellExecuteW 成功只表示已启动辅助程序，仍需确认旧进程退出。
        for _ in range(20):
            try:
                if psutil.Process(pid).create_time() != started:
                    break
            except psutil.NoSuchProcess:
                break
            time.sleep(0.5)
        else:
            report(f"[MSI] PID {pid} 仍在运行，请检查管理员权限。")
            return
        report(f"[MSI] 已确认原进程 PID {pid} 退出。")
    except MONITOR_ERRORS as exc:
        report(f"[MSI] 清理未完成：{exc}")


class MsiUdpMonitor:
    def __init__(self, report=print):
        self.report = report
        self.ports = None
        self.refresh_at = 0
        self.triggered = None
        self.error = None
        self.worker = None

    def sample(self) -> Optional[Usage]:
        """只采集本轮占用，清理决策留到状态输出后。"""
        try:
            now = time.monotonic()
            if now >= self.refresh_at:
                self.ports = None
                self.refresh_at = now + 30
                self.ports = dynamic_udp_range()
                self.refresh_at = now + 300
            if self.ports is None:
                return None
            usage = measure(self.ports)
            self.error = None
            return usage
        except MONITOR_ERRORS as exc:
            if self.error != str(exc):
                self.error = str(exc)
                self.report(f"[MSI] UDP 检测失败，跳过清理：{exc}")
            return None

    def handle_usage(self, usage: Optional[Usage]) -> None:
        """状态输出后调用，同一进程持续超限期间只启动一次后台复核。"""
        if usage is None:
            return
        if usage.percent < MSI_UDP_THRESHOLD:
            self.triggered = None
            return
        if self.worker and self.worker.is_alive():
            return
        try:
            identity = usage.identity
            if identity is None or identity == self.triggered:
                return
            self.report(f"[MSI] UDP 占用 {usage.count}/{usage.capacity} "
                        f"({usage.percent:.2f}%)，触发一次清理，PID {identity[0]}。")
            self.worker = threading.Thread(
                target=request_cleanup, args=(identity, self.report), daemon=True,
            )
            self.worker.start()
            self.triggered = identity
        except (psutil.Error, OSError, RuntimeError) as exc:
            self.report(f"[MSI] 无法启动清理：{exc}")


if __name__ == "__main__" and len(sys.argv) == 4 and sys.argv[1] == "--cleanup":
    cleanup((int(sys.argv[2]), float(sys.argv[3])))
