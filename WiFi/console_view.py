"""WiFi 守护的显示层。只生成文本行，不访问终端、网络或进程。"""

import re
import unicodedata
from typing import Any, NamedTuple, Optional

from colorama import Fore, Style

from msi_udp import MSI_UDP_THRESHOLD, Usage


ROW_LIMIT = 25
_HEAD = ("时间", "状态", "信号", "地址族", "国内v4", "国内v6", "国外v4", "国外v6",
         "总耗时", "未连", "MSI UDP", "占比")
_PROBES = (("国内", 4), ("国内", 6), ("国外", 4), ("国外", 6))
_ESCAPE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_CYAN = Fore.LIGHTCYAN_EX
_RED, _YELLOW, _GREEN = Fore.LIGHTRED_EX, Fore.LIGHTYELLOW_EX, Fore.LIGHTGREEN_EX
_DIM = Fore.LIGHTBLACK_EX


class Record(NamedTuple):
    time: str
    result: Any  # 主脚本的 NetworkCheck，避免反向导入启动入口。
    failures: int
    usage: Optional[Usage]


def _plain(value):
    """外部文本不可移动光标、注入颜色或另起一行。"""
    text = _ESCAPE.sub("", str(value))
    return "".join(" " if unicodedata.category(c) in ("Cc", "Cf", "Cs", "Zl", "Zp")
                   else c for c in text)


def _cells(char):
    if unicodedata.combining(char):
        return 0
    return 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1


def _width(text):
    return sum(map(_cells, text))


def _fit(text, space, right=False):
    """按终端显示列数截取和对齐，最后再着色，避免截断转义序列。"""
    used = 0
    for pos, char in enumerate(text):
        size = _cells(char)
        if used + size > space:
            text = text[:pos]
            break
        used += size
    pad = " " * (space - used)
    return pad + text if right else text + pad


def _paint(text, color):
    return f"{color}{text}{Style.RESET_ALL}" if color else text


def _status(marker):
    if marker == "●":
        return "正常", _GREEN
    if marker == "×":
        return "断开", _RED
    if marker == "-":
        return "未测", _DIM
    return "异常", _YELLOW


def _latency_color(value):
    """按表格中的整数毫秒着色。颜色仅提示快慢，不参与联网判定。"""
    if value == "-":
        return _DIM
    if value == "×":
        return _RED
    ms = int(value)
    if ms <= 100:
        return _GREEN
    if ms <= 250:
        return _CYAN
    if ms <= 500:
        return _YELLOW
    return _RED


def _values(record, threshold):
    result, usage = record.result, record.usage
    addr = result.addresses
    family = {(True, True): "双栈", (True, False): "IPv4", (False, True): "IPv6",
              (False, False): "-"}[bool(addr.ipv4), bool(addr.ipv6)]
    probes = []
    for key in _PROBES:
        probe = result.probes.get(key)
        if probe is None:
            probes.append("-")
        else:
            probes.append(f"{probe.elapsed * 1000:.0f}" if probe.ok else "×")
    return (_plain(record.time), _status(result.marker)[0], _plain(result.wireless.signal), family,
            *probes, f"{result.elapsed * 1000:.0f}", f"{record.failures}/{threshold}",
            str(usage.count) if usage else "-", f"{usage.percent:.2f}%" if usage else "-")


def format_record(record, threshold, include_time=True) -> str:
    """非交互输出可独立解读，每轮一行，没有颜色和光标控制。"""
    row = _values(record, threshold)
    addr = record.result.addresses
    prefix = f"{row[0]} " if include_time else ""
    latencies = [v + "ms" if v.isdigit() else v for v in row[4:8]]
    capacity = record.usage.capacity if record.usage else "-"
    return _plain(
        f"{prefix}{row[1]}  信号 {row[2]}  IPv4 {addr.ipv4 or '-'}  IPv6 {addr.ipv6 or '-'}  "
        f"国内 {latencies[0]}/{latencies[1]} 国外 {latencies[2]}/{latencies[3]}  "
        f"总耗时 {row[8]}ms  未连 {row[9]}  MSI UDP {row[10]}/{capacity} ({row[11]})"
    ).rstrip()


def _dashes(width):
    """使用单列 ASCII 字符，中文终端中也能对齐。"""
    return ("-- " * (width // 3) + "--")[:width].rstrip().ljust(width, "-")


def _band(parts, space):
    """把标题或底栏嵌入虚线，不为边框额外占用行。"""
    spare = space - 8 - sum(_width(_ESCAPE.sub("", part)) for part in parts)
    gap, remainder = divmod(spare, len(parts) - 1)
    line = _paint("+-- ", _DIM) + parts[0]
    for i, part in enumerate(parts[1:]):
        width = gap + int(i < remainder)
        line += _paint(" " + _dashes(width - 2) + " ", _DIM) + part
    return line + _paint(" --+", _DIM)


def _columns(space, framed=False):
    # 80 列窗口仍保留所有数据，仅把“国内v4”等缩成“国内4”。
    titles = list(_HEAD)
    if space < 82:
        for i in range(4, 8):
            titles[i] = titles[i].replace("v", "")
    sizes = list(map(_width, titles))
    sizes[0], sizes[11] = 9, 7  # 最新行指针 + HH:MM:SS、100.00%
    visible = list(range(len(titles)))
    for index in (3, 8, 11, 9, 10, 2, 7, 5, 6, 4, 1):
        if sum(sizes[i] for i in visible) + len(visible) - 1 <= space:
            break
        visible.remove(index)
    sizes[0] = min(space, sizes[0])
    # 优先保留数据列。宽度足够时才在无线、国内、国外、耗时与 MSI 之间画竖线。
    slots = max(1, len(visible) - 1)
    available = space - sum(sizes[i] for i in visible)
    groups = {4, 6, 8, 10} if framed and available >= slots + 8 else set()
    gap, extra = divmod(available - 2 * len(groups), slots)
    gaps = [""]
    joints = []
    pos = sizes[0]
    for i, column in enumerate(visible[1:]):
        width = gap + int(i < extra)
        if column in groups:
            width += 2
            left = width // 2
            joints.append(pos + left)
            gaps.append(" " * left + _paint("|", _DIM) + " " * (width - left - 1))
        else:
            gaps.append(" " * width)
        pos += width + sizes[column]

    edge = _paint("|", _DIM)
    if framed:
        edges = [0, *(pos + 2 for pos in joints), space + 3]
        spans = [b - a - 1 for a, b in zip(edges, edges[1:])]
        separator = _paint("+" + "+".join(_dashes(n) for n in spans) + "+", _DIM)
        empty = _paint("|" + "|".join(" " * n for n in spans) + "|", _DIM)
    else:
        separator = _paint(_dashes(space), _DIM)
        empty = ""

    def line(values, colors, active=False):
        output = "".join(
            gap_text + _paint(_fit(values[i], sizes[i], right=i > 1),
                              Fore.LIGHTWHITE_EX if active and colors[i] == _DIM else colors[i])
            for i, gap_text in zip(visible, gaps)
        )
        if active:
            # 最新记录使用蓝灰色底，保留状态、延迟等列各自的前景色。
            output = "\033[48;2;32;57;76m" + output.replace(Style.RESET_ALL, Fore.RESET) + Style.RESET_ALL
        return edge + " " + output + " " + edge if framed else output

    head = line(titles, [_DIM] * len(titles))

    def data(record, threshold, active):
        values = list(_values(record, threshold))
        values[0] = (">" if active else " ") + values[0]
        colors = [_CYAN if active else _DIM, _status(record.result.marker)[1], "", _DIM]
        if active and record.result.marker == "-":
            colors[1] = Fore.WHITE  # 深色高亮行用浅灰显示未测状态。
        colors.extend(_latency_color(value) for value in values[4:8])
        high = record.usage and record.usage.percent >= MSI_UDP_THRESHOLD
        colors.extend(["", _RED if record.failures else _DIM,
                       _RED if high else "", _RED if high else _DIM])
        return line(values, colors, active)

    return head, data, separator, empty


def _headline(current, elapsed, space, wifi_name, framed=False):
    state, color = _status(current.result.marker) if current else ("等待检测", _DIM)
    hours, seconds = divmod(max(0, int(elapsed)), 3600)
    uptime = f"运行 {hours:02}:{seconds // 60:02}:{seconds % 60:02}"
    title = f"{_plain(wifi_name)} · WiFi 守护"
    if _width(title + state + uptime) + (16 if framed else 4) > space:
        title = "WiFi 守护"
    if framed:
        return _band([_paint(title, _CYAN), _paint(state, color), _paint(uptime, _DIM)], space)
    if _width(title + state + uptime) + 4 > space:
        uptime = ""
    if _width(title + state) + 2 > space:
        return _paint(_fit(state, space), color)
    gap = space - _width(title + state + uptime)
    left = gap // 2 if uptime else gap
    return (_paint(title, _CYAN) + " " * left + _paint(state, color)
            + " " * (gap - left) + _paint(uptime, _DIM))


def _metadata(current, space, interface, capacity, framed=False):
    addr = current.result.addresses if current else None
    ipv4 = _plain(addr.ipv4) if addr and addr.ipv4 else "-"
    ipv6 = _plain(addr.ipv6) if addr and addr.ipv6 else "-"
    name = _plain(interface)
    # 先按纯文本选择能完整显示地址的布局，再仅给实际地址着色。
    for labels in (("网卡 ", "IPv4 ", "IPv6 ", "UDP 容量 "), ("", "", "", "UDP ")):
        available = space - _width("".join(labels) + name + ipv4 + ipv6 + str(capacity))
        if available >= 6:
            v4 = _paint(ipv4, _GREEN) if ipv4 != "-" else "-"
            v6 = _paint(ipv6, _GREEN) if ipv6 != "-" else "-"
            gap, extra = divmod(available if framed else 6, 3)
            fields = (name, v4, v6, str(capacity))
            return "".join((" " * (gap + int(i <= extra)) if i else "") + label + value
                           for i, (label, value) in enumerate(zip(labels, fields)))
    meta = f"{name}  IPv4 {'有' if ipv4 != '-' else '-'}  IPv6 {'有' if ipv6 != '-' else '-'}"
    return _fit(meta, space)


def render(records, elapsed: float, event: str, width: int, height: int,
           wifi_name: str, interface: str, threshold: int) -> list[str]:
    """返回一帧。预留终端最右一列，缩小窗口时优先保留最近的数据。"""
    if width < 2 or height < 1:
        return []
    space = width - 1
    rows = list(records)[-ROW_LIMIT:]
    current = rows[-1] if rows else None
    # 紧凑表格最少需 78 列，两侧各留两列。窄窗口收起外框。
    framed = space >= 82 and height >= 6
    inner = space - 4 if framed else space
    head, data, rule, empty = _columns(inner, framed)
    if height < 3:
        return ([head] if height == 2 else []) + [data(current, threshold, True) if current else ""]

    top = [_headline(current, elapsed, space, wifi_name, framed)]
    if height >= 5:
        # 表头保留最近测得的端口池容量，占用数和占比仅出现在采样行。
        capacity = next((row.usage.capacity for row in reversed(rows) if row.usage), "-")
        meta = _metadata(current, inner, interface, capacity, framed)
        if framed:
            meta = _paint("| ", _DIM) + meta + _paint(" |", _DIM)
        top.append(meta)
    if height >= ROW_LIMIT + 6:
        top.append(rule)
    top.append(head)
    if height >= 6:
        top.append(rule)
    bottom = [rule] if height >= ROW_LIMIT + 7 else []
    count = min(ROW_LIMIT, height - len(top) - len(bottom) - int(height >= 4))
    rows = rows[-count:]
    body = [empty] * (count - len(rows))
    body.extend(data(row, threshold, i == len(rows) - 1) for i, row in enumerate(rows))

    if height >= 4:
        notice = _plain(event or "")
        legend = f"最近 {len(rows)} 条  延迟单位 ms  × 失败  - 未测"
        if framed:
            if _width(legend + notice) + 16 > space:
                legend = f"最近 {len(rows)} 条  耗时 ms"
            if _width(legend + notice) + 16 > space:
                legend = f"最近 {len(rows)} 条"
            room = space - _width(legend) - 16
            if _width(notice) > room:
                notice = _fit(notice, room - 3).rstrip() + "..."
            bottom.append(_band([_paint(legend, _CYAN), notice], space))
        else:
            if space < _width(legend) + 24:
                legend = "耗时 ms" if space >= 32 else ""
            right = max(0, space - _width(legend) - 2)
            bottom.append(_paint(legend, _CYAN) + " " * min(2, space) + _fit(notice, right, right=True))
    return top + body + bottom
