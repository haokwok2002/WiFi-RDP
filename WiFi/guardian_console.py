"""守护程序的终端输出。交互时原地刷新，重定向时逐条写普通日志。"""

import shutil
import sys
import threading
import time
from collections import deque
from datetime import datetime

from console_view import ROW_LIMIT, Record, format_record, render


def _single_line(text):
    return "".join(c if c.isprintable() else " " for c in text)


def network_event(result, previous, last_probes=None):
    """只报告变化，避免不同备用站点交替成功时反复覆盖事件。"""
    if not result.probes and not result.skipped:
        if previous is None or (result.label, result.detail) != (previous.label, previous.detail):
            return f"{result.label}  {result.detail}"
        return ""

    if last_probes is None:
        last_probes = previous.probes if previous else {}
    old_failures = {k: p.detail for k, p in last_probes.items() if not p.ok}
    failures = {k: p.detail for k, p in result.probes.items()
                if not p.ok and old_failures.get(k) != p.detail}
    changes = []
    if failures:
        details = " | ".join(f"{r} IPv{v} {msg}" for (r, v), msg in sorted(failures.items()))
        changes.append(f"{result.label}  {details}")
    recovered = [f"{r} IPv{v}" for (r, v), p in sorted(result.probes.items())
                 if p.ok and (r, v) in old_failures]
    if recovered:
        changes.append("、".join(recovered) + " 已恢复")
    if changes:
        return " | ".join(changes)
    if result.probes and not last_probes and (previous is None or not previous.probes):
        return "已联网  " + result.detail
    if previous is None:
        return ""
    if result.addresses != previous.addresses:
        return result.addresses.error or "网卡地址、网关或 DNS 配置已更新"
    if result.wireless.bssid != previous.wireless.bssid:
        return f"接入点已切换至 {result.wireless.bssid}"
    return ""


class GuardianConsole:
    """主循环和 MSI 工作线程共用同一输出通道，事件不会挤掉检测记录。"""

    def __init__(self, wifi_name, interface, threshold, stream=None, log=None):
        self.wifi_name = wifi_name
        self.interface = interface
        self.threshold = threshold
        self.stream = sys.stdout if stream is None else stream
        self.log = log
        self.interactive = self.stream.isatty()
        self.records = deque(maxlen=ROW_LIMIT)
        self._last_probes = {}
        self.latest_event = ""
        self.started = time.monotonic()
        self.lock = threading.Lock()
        self.closed = False
        self.size = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        with self.lock:
            self.closed = True
            try:
                if self.size is not None:
                    # 退出或异常时恢复用户的原屏幕和光标。
                    self._write("\033[0m\033[?25h\033[?1049l\033[?25h")
            finally:
                if self.log is not None:
                    self.log.close()

    def _write(self, text):
        self.stream.write(text)
        self.stream.flush()

    def _emit(self, when, text, event=False):
        """输出和日志共用一份纯文本。写入失败只在界面提示，不递归写日志。"""
        line = _single_line(text)
        stamped = f"{when:%H:%M:%S}  {line}"
        if event:
            self.latest_event = stamped
        if not self.interactive:
            self._write(stamped + "\n")
        if self.log is not None:
            error = self.log.write(when, line)
            if error and not self.interactive:
                self._write(f"{when:%H:%M:%S}  [日志] {_single_line(error)}\n")

    def event(self, message):
        with self.lock:
            if self.closed:
                return
            self._emit(datetime.now(), message, event=True)
            if self.interactive and self.records:
                self._draw()

    def update(self, result, failures, usage):
        with self.lock:
            previous = self.records[-1].result if self.records else None
            addr, radio = result.addresses, result.wireless
            changed_ap = previous is None or (
                radio.ssid, radio.bssid
            ) != (previous.wireless.ssid, previous.wireless.bssid)
            changed_config = changed_ap or addr != previous.addresses
            if (result.skipped and usage is None and not changed_config
                    and radio.state == previous.wireless.state):
                return
            now = datetime.now()
            record = Record(now.strftime("%H:%M:%S"), result, failures, usage)
            self.records.append(record)
            self._emit(now, format_record(record, self.threshold, include_time=False))
            if changed_config:
                self._emit(now, f"[配置] {self.interface}  SSID {radio.ssid}  BSSID {radio.bssid}  "
                           f"网关 {', '.join(addr.gateways) or '-'}  DNS {', '.join(addr.dns) or '-'}"
                           f"  {addr.error}".rstrip())
            # 同一连接的未测轮保留上次实测结果，仅用于比较事件变化。
            if (changed_ap or (not result.probes and not result.skipped)
                    or addr.ipv4 != previous.addresses.ipv4
                    or addr.ipv6 != previous.addresses.ipv6):
                self._last_probes.clear()
            notice = network_event(result, previous, self._last_probes)
            self._last_probes.update(result.probes)
            if notice:
                self._emit(now, notice, event=True)
            if self.interactive:
                self._draw()

    def _draw(self):
        size = shutil.get_terminal_size(fallback=(120, 32))
        notice = self.latest_event
        if self.log is not None and self.log.error:
            notice = f"[日志] {self.log.error}"
        lines = render(self.records, time.monotonic() - self.started, notice,
                       size.columns, size.lines, self.wifi_name, self.interface, self.threshold)
        # 一次写完一帧。按行定位，末尾不用换行，防止滚动把抬头顶出窗口。
        prefix = "\033[?1049h\033[?25l" if self.size is None else ""
        if size != self.size:
            prefix += "\033[H\033[2J"
        self.size = size
        self._write(prefix + "".join(
            f"\033[{i};1H{line}\033[0m\033[K" for i, line in enumerate(lines, 1)
        ))
