"""守护 ZJUWLAN-Secure，分协议检测国内外网络并监测 MSI 的 UDP 端口占用。"""

import json
import os
import re
import shutil
import smtplib
import ssl
import subprocess
import sys
import time
from email.message import EmailMessage
from enum import Enum
from functools import lru_cache
from pathlib import Path
from typing import Dict, NamedTuple, Tuple

from colorama import just_fix_windows_console

if __name__ == "__main__":
    # 从启动器或命令行运行时，避免在 WiFi 目录生成 __pycache__。
    sys.dont_write_bytecode = True

from connectivity import REGIONS, ProbeResult, probe_internet
from guardian_console import GuardianConsole
from guardian_log import DailyLog
from msi_udp import MsiUdpMonitor
from wlan_addresses import Addresses, read_addresses


just_fix_windows_console()


# 常用设置集中在这里；脚本和 WiFi 配置始终从脚本所在目录读取。
SCRIPT_DIR = Path(__file__).resolve().parent
WIFI_NAME = "ZJUWLAN-Secure"
WIFI_INTERFACE = "WLAN"  # 用这块无线网卡的地址供 RDP 连接，避免取到代理虚拟网卡。
PROFILE_PATH = "ZJUWLAN-Secure.xml"
BAT_FILENAME = "ZJUWLAN-Secure.bat"
MONITOR_IPV4 = True  # 控制 IPv4 邮件通知，不影响双栈检测。
FAIL_THRESHOLD = 2
CHECK_INTERVAL = 10  # WLAN、网卡地址和国内连通性共用同一轮检测。
FOREIGN_CHECK_INTERVAL = 60
MSI_UDP_CHECK_INTERVAL = 60
RECONNECT_DELAY = 10

# WLAN 查询和国内联网探测分别判定，触发重连前都要复查。
WIFI_QUERY_TIMEOUT = 1.0


@lru_cache(maxsize=1)
def load_mail_settings(path=SCRIPT_DIR / "settings.local.json"):
    """仅启用邮件时读取本机配置。报错时不输出配置内容。"""
    try:
        settings = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise ValueError("请复制 WiFi/settings.example.json 为 settings.local.json 并填写邮件设置。") from None
    except (OSError, ValueError):
        raise ValueError("无法读取 WiFi/settings.local.json，请检查权限和 JSON 格式。") from None
    if not isinstance(settings, dict):
        raise ValueError("WiFi/settings.local.json 应为 JSON 对象。")
    for field in ("SENDER_EMAIL", "SENDER_AUTH_CODE", "RECEIVER_EMAIL", "EMAIL_SUBJECT", "SMTP_SERVER"):
        if not isinstance(settings.get(field), str) or not settings[field].strip():
            raise ValueError(f"请在 WiFi/settings.local.json 中填写 {field}。")
    port = settings.get("SMTP_PORT")
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("请在 WiFi/settings.local.json 中填写有效的 SMTP_PORT。")
    return settings


class WifiState(Enum):
    CONNECTED = "已连接目标 WiFi"
    DISCONNECTED = "未连接目标 WiFi"
    UNKNOWN = "WiFi 状态未知"


class WirelessInfo(NamedTuple):
    state: WifiState
    reason: str
    ssid: str = "-"
    bssid: str = "-"
    signal: str = "-"


class NetworkCheck(NamedTuple):
    wireless: WirelessInfo
    addresses: Addresses
    probes: Dict[Tuple[str, int], ProbeResult]
    elapsed: float

    @property
    def online(self):
        return any(probe.ok for probe in self.probes.values())

    @property
    def skipped(self):
        return (self.wireless.state is WifiState.CONNECTED and not self.probes
                and bool(self.addresses.ipv4 or self.addresses.ipv6))

    @property
    def marker(self):
        if self.wireless.state is WifiState.DISCONNECTED:
            return "×"
        if self.wireless.state is WifiState.UNKNOWN:
            return "?"
        if self.skipped:
            return "-"
        if not self.online:
            return "!"
        return "●" if all(p.ok for p in self.probes.values()) else "◐"

    @property
    def label(self):
        if self.wireless.state is not WifiState.CONNECTED:
            return self.wireless.state.value
        if self.skipped:
            return "未测"
        if not self.probes:
            return "无可用地址"
        if not self.online:
            return "外网未确认"
        for region in REGIONS:
            tested = [p for (r, _), p in self.probes.items() if r == region]
            if tested and not any(p.ok for p in tested):
                return f"{region}异常"
        return "部分异常" if self.marker == "◐" else "网络正常"

    @property
    def detail(self):
        if self.wireless.state is not WifiState.CONNECTED:
            return self.wireless.reason
        if self.skipped:
            return "本轮未到探测时间"
        if not self.probes:
            return self.addresses.error or "WLAN 暂无有效 IPv4 或全局 IPv6"
        return " | ".join(
            f"{region} IPv{version} {outcome.detail}"
            for (region, version), outcome in sorted(self.probes.items())
        )


def read_wifi_interfaces():
    """netsh 查询失败时保留错误原因，不把缺少输出当作无线断开。"""
    try:
        result = subprocess.run(
            ["netsh", "wlan", "show", "interfaces"],
            capture_output=True,
            timeout=WIFI_QUERY_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        return "", "netsh 查询超时"
    except OSError as exc:
        return "", f"无法运行 netsh（{exc}）"
    if result.returncode != 0:
        return "", f"netsh 查询失败（退出码 {result.returncode}）"
    try:
        return result.stdout.decode("utf-8"), ""
    except UnicodeDecodeError:
        # 启动器使用 UTF-8，中文系统直接运行 Python 时也可能输出 GBK。
        return result.stdout.decode("gbk", errors="replace"), ""


def wifi_fields(output):
    """只读指定网卡，避免把其他接口的状态与目标 SSID 拼在一起。"""
    fields = {}
    selected = False
    for line in output.splitlines():
        parts = re.split(r"[:：]", line, maxsplit=1)
        if len(parts) != 2:
            continue
        key, value = parts[0].strip().lower(), parts[1].strip()
        if key in ("name", "名称", "接口名称"):
            if selected:
                break
            selected = value.casefold() == WIFI_INTERFACE.casefold()
        if selected:
            fields[key] = value
    return fields


def classify_wifi(fields):
    if not fields:
        return WifiState.UNKNOWN, f"未识别到网卡 {WIFI_INTERFACE}"
    state = fields.get("state", fields.get("状态", "")).lower()
    ssid = fields.get("ssid")
    if state in ("disconnected", "已断开连接", "已断开", "未连接", "断开连接"):
        return WifiState.DISCONNECTED, "无线已断开"
    if state in ("connected", "已连接") and ssid and "\ufffd" not in ssid:
        if ssid == WIFI_NAME:
            return WifiState.CONNECTED, "已连接"
        return WifiState.DISCONNECTED, "已连接其他 WiFi"
    return WifiState.UNKNOWN, f"无线状态正在变化或信息不完整（{state or '未知'}）"


def parse_wifi_state(output):
    return classify_wifi(wifi_fields(output))


def read_wireless():
    """一次查询同时获取 SSID、接入点和信号，避免跨网卡或跨时刻拼接。"""
    output, error = read_wifi_interfaces()
    if error:
        return WirelessInfo(WifiState.UNKNOWN, error)
    fields = wifi_fields(output)
    state, reason = classify_wifi(fields)
    return WirelessInfo(
        state, reason, fields.get("ssid", "-"),
        fields.get("ap bssid", fields.get("bssid", "-")),
        fields.get("signal", fields.get("信号", "-")),
    )


def get_wifi_state():
    info = read_wireless()
    return info.state, info.reason


def get_current_wifi_info():
    info = read_wireless()
    print(f"[{WIFI_INTERFACE}] {info.reason}  SSID {info.ssid}  "
          f"BSSID {info.bssid}  信号 {info.signal}")


def is_target_wifi_connected():
    return get_wifi_state()[0] is WifiState.CONNECTED


def available_versions(addresses):
    return [v for v, ip in ((4, addresses.ipv4), (6, addresses.ipv6)) if ip]


def check_network(*, regions=REGIONS):
    """阶段 1–4。无线状态不明确时，跳过外网探测，仍保留网卡地址诊断。"""
    started = time.monotonic()
    wireless = read_wireless()
    addresses = read_addresses(WIFI_INTERFACE)
    versions = available_versions(addresses)
    probes = {}
    if wireless.state is WifiState.CONNECTED and versions and regions:
        probes = probe_internet(versions, regions=regions)
    return NetworkCheck(wireless, addresses, probes, time.monotonic() - started)


def check_connection():
    """保留原三元组接口，失败时包含具体原因。"""
    result = check_network()
    return result.online, result.detail, result.elapsed


def is_internet_connected():
    """保留布尔值接口，便于单独检查网络状态。"""
    return check_connection()[0]


def domestic_failed(addresses, probes):
    """每个可用协议族都必须有实际失败结果；没有地址或结果缺失时不重连。"""
    versions = available_versions(addresses)
    for version in versions:
        outcome = probes.get(("国内", version))
        if outcome is None or not outcome.attempted or outcome.ok:
            return False
    return bool(versions)


def link_identity(wireless, addresses):
    return wireless.bssid, addresses.ipv4, addresses.ipv6


def same_connection(expected):
    radio = read_wireless()
    if radio.state is not WifiState.CONNECTED:
        return False
    addresses = read_addresses(WIFI_INTERFACE)
    return link_identity(radio, addresses) == link_identity(expected.wireless, expected.addresses)


def confirm_domestic_failure(result, report):
    if not same_connection(result):
        report("[跳过重连] 无线状态、接入点或地址已变化，下一轮重新判断。")
        return False
    probes = probe_internet(available_versions(result.addresses), regions=("国内",))
    if not domestic_failed(result.addresses, probes):
        report("[跳过重连] 国内探测已恢复或复测未能确认故障。")
        return False
    report("[国内复测] " + " | ".join(
        f"IPv{v} {p.detail}" for (_, v), p in sorted(probes.items())
    ))
    return True


def reconnect_wifi(report=print, *, restart_link=False, expected=None):
    """国内故障时先保证配置导入成功、连接未变，再主动重建指定 WLAN 的连接。"""
    profile = SCRIPT_DIR / PROFILE_PATH

    def wlan(*args):
        try:
            return subprocess.run(
                ["netsh", "wlan", *args], stdout=subprocess.DEVNULL,
                stderr=subprocess.STDOUT, timeout=5,
            ).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False

    interface = f"interface={WIFI_INTERFACE}"
    imported = wlan("add", "profile", f"filename={profile}", interface, "user=all")
    if restart_link:
        if not imported:
            report("[跳过重连] 无法导入 WiFi 配置，保留当前连接。")
            return False
        if expected is None or not same_connection(expected):
            report("[跳过重连] 复测期间无线状态、接入点或地址发生变化。")
            return False
        # disconnect 可能超时或失败，仍要尝试连回目标网络。
        wlan("disconnect", interface)
    if wlan("connect", f"name={WIFI_NAME}", interface):
        report(f"[重连] 已请求连接 {WIFI_NAME}，等待 {RECONNECT_DELAY} 秒。")
    else:
        report(f"[重连] 连接命令未成功，{RECONNECT_DELAY} 秒后重新检测。")
    return True


def check_wifi_profile_exists():
    """首次运行时，从 Windows 导出已经手动连接过的 WiFi 配置。"""
    profile = SCRIPT_DIR / PROFILE_PATH
    if profile.exists():
        print(f"[WiFi] 配置文件已就绪：{profile.name}")
        return

    print(f"[WiFi] 正在导出 {WIFI_NAME} 的配置文件...")
    existing = set(SCRIPT_DIR.glob("*.xml"))
    subprocess.run(
        ["netsh", "wlan", "export", "profile", f"name={WIFI_NAME}", "key=clear"],
        cwd=SCRIPT_DIR,
        stdout=subprocess.DEVNULL,
    )
    exported = sorted(
        path for path in SCRIPT_DIR.glob(f"*{WIFI_NAME}*.xml")
        if path not in existing
    )
    if not exported:
        raise RuntimeError("WiFi 配置导出失败；请先手动连接目标 WiFi。")
    exported[0].replace(profile)
    print(f"[WiFi] 配置文件已保存：{profile.name}")


def check_startup_bat():
    """缺少启动器时生成一份；绝对路径允许将 bat 复制到 Startup。"""
    bat_path = SCRIPT_DIR / BAT_FILENAME
    if bat_path.exists():
        print(f"[启动器] 已就绪：{bat_path.name}")
        return

    content = f"""@echo off
chcp 65001 >nul
title wifi_guardian_gh
set "PYTHON_PATH={sys.executable}"
set "SCRIPT_PATH={Path(__file__).resolve()}"
set "PYTHONIOENCODING=utf-8"

if not exist "%PYTHON_PATH%" (
    echo 找不到 Python 解释器：%PYTHON_PATH%
    echo 请按任意键关闭窗口...
    pause >nul
    exit /b 1
)
if not exist "%SCRIPT_PATH%" (
    echo 找不到 WiFi 脚本：%SCRIPT_PATH%
    echo 请按任意键关闭窗口...
    pause >nul
    exit /b 1
)

"%PYTHON_PATH%" "%SCRIPT_PATH%"
if errorlevel 1 (
    echo 脚本已异常退出，请查看上方错误信息。
    echo 请按任意键关闭窗口...
    pause >nul
)
"""
    bat_path.write_text(content, encoding="utf-8")
    print(f"[启动器] 已生成：{bat_path.name}")


def get_local_ipv4():
    return read_addresses(WIFI_INTERFACE).ipv4


def send_ip_update_email(ip, report=print):
    """通过现有邮箱配置通知 RDP 客户端新的地址。"""
    settings = load_mail_settings()
    message = EmailMessage()
    message["Subject"] = settings["EMAIL_SUBJECT"]
    message["From"] = settings["SENDER_EMAIL"]
    message["To"] = settings["RECEIVER_EMAIL"]
    message.set_content(
        f"您好，这是来自 WiFi 守护脚本的通知邮件。\n\nWiFi IPv4 地址已更新：{ip}"
    )
    try:
        context = ssl.create_default_context()
        with smtplib.SMTP_SSL(
            settings["SMTP_SERVER"], settings["SMTP_PORT"], context=context, timeout=3
        ) as server:
            server.login(settings["SENDER_EMAIL"], settings["SENDER_AUTH_CODE"])
            server.send_message(message)
    except Exception as exc:
        report(f"[邮件] 发送失败：{exc}")
        return False
    report("[邮件] IP 更新通知已发送。")
    return True


def main_loop(log=None):
    """交互时固定抬头与最近 25 次检测，所有运行事件走同一输出通道。"""
    with GuardianConsole(WIFI_NAME, WIFI_INTERFACE, FAIL_THRESHOLD, log=log) as console:
        monitor(console)


def monitor(console):
    failures = 0
    domestic_failures = 0
    last_link = None
    # 原地换版时继承已通知的地址，普通启动仍在首次联网时发信。
    notified_ip = os.environ.pop("WIFI_GUARDIAN_NOTIFIED_IPV4", None)
    next_foreign_check = next_udp_check = time.monotonic()
    udp_monitor = MsiUdpMonitor(report=console.event)
    while True:
        check_started = time.monotonic()
        # 每轮使用刚读取的 WLAN 状态和地址测国内，国外到期时在同一轮并行探测。
        check_foreign = check_started >= next_foreign_check
        result = check_network(regions=REGIONS if check_foreign else ("国内",))
        if check_foreign and result.probes:
            next_foreign_check = check_started + FOREIGN_CHECK_INTERVAL
        # UDP 采样独立于联网检测，断网时也按分钟检查。未采样时不沿用旧值。
        usage = None
        sample_udp = check_started >= next_udp_check
        if sample_udp:
            usage = udp_monitor.sample()
            next_udp_check = check_started + MSI_UDP_CHECK_INTERVAL
        disconnected = result.wireless.state is WifiState.DISCONNECTED
        failures = failures + 1 if disconnected else 0
        if (result.wireless.state is WifiState.CONNECTED
                and domestic_failed(result.addresses, result.probes)):
            link = link_identity(result.wireless, result.addresses)
            domestic_failures = domestic_failures + 1 if link == last_link else 1
            last_link = link
        else:
            domestic_failures = 0
            last_link = None
        console.update(result, failures, usage)

        if sample_udp:
            udp_monitor.handle_usage(usage)
        ip = result.addresses.ipv4
        if MONITOR_IPV4 and result.online and ip and ip != notified_ip:
            if send_ip_update_email(ip, report=console.event):
                notified_ip = ip

        requested = False
        if failures >= FAIL_THRESHOLD:
            wifi, reason = get_wifi_state()
            if wifi is WifiState.DISCONNECTED:
                requested = reconnect_wifi(report=console.event)
            else:
                console.event(f"[跳过重连] {reason}")
            failures = 0
        elif domestic_failures:
            console.event(f"[国内探测] 所有可测协议均失败 {domestic_failures}/{FAIL_THRESHOLD}")
            if domestic_failures >= FAIL_THRESHOLD:
                if confirm_domestic_failure(result, console.event):
                    requested = reconnect_wifi(report=console.event, restart_link=True, expected=result)
                domestic_failures = 0
                last_link = None

        if requested:
            time.sleep(RECONNECT_DELAY)
            continue
        time.sleep(max(0, CHECK_INTERVAL - (time.monotonic() - check_started)))


def main():
    if MONITOR_IPV4:
        try:
            load_mail_settings()
        except ValueError as exc:
            raise SystemExit(f"[邮件] {exc}") from None
    if shutil.which("curl.exe") is None:
        raise RuntimeError("找不到 curl.exe，无法执行限时网络检测。")
    print("═" * 58)
    print(f"  {WIFI_NAME} 网络守护程序")
    print("═" * 58)
    get_current_wifi_info()
    check_wifi_profile_exists()
    check_startup_bat()
    print("[初始化] 完成，开始监测网络。")
    try:
        main_loop(DailyLog(SCRIPT_DIR / "logs"))
    except KeyboardInterrupt:
        print("\n[退出] 网络监测已停止。")


if __name__ == "__main__":
    main()
