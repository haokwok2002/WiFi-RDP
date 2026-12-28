"""分地区、分协议族探测互联网。各组独立取首个成功结果，共用一个截止时间。"""

import subprocess
import time
from typing import NamedTuple


PROBE_TIMEOUT = 3.0
BACKUP_START_DELAY = 0.5  # 国内外 IPv4、IPv6 共用，首选明确失败时立即启用备用。
STATUS_MARKER = b"\n__STATUS__:"
REGIONS = ("国内", "国外")


class Probe(NamedTuple):
    name: str
    url: str
    status: int = 204
    body: bytes = b""


class ProbeResult(NamedTuple):
    ok: bool
    detail: str
    elapsed: float
    attempted: bool = True  # 当整组 curl 都无法启动时，不用本地执行错误判定网络断开。


HUAWEI = Probe("Huawei", "http://connectivitycheck.platform.hicloud.com/generate_204")
XIAOMI = Probe("Xiaomi", "http://connect.rom.miui.com/generate_204")
VIVO = Probe("vivo", "https://wifi.vivo.com.cn/generate_204")
YOUTUBE = Probe("YouTube", "https://www.youtube.com/generate_204")
GOOGLE = Probe("Google", "https://www.google.com/generate_204")
PROBES = {
    ("国内", 4): (HUAWEI, XIAOMI, VIVO),
    ("国内", 6): (HUAWEI, VIVO),
    ("国外", 4): (YOUTUBE, GOOGLE),
    ("国外", 6): (YOUTUBE, GOOGLE),
}


def start_probe(probe, region, version, deadline):
    remaining = deadline - time.monotonic()
    if remaining < 0.1:
        return None
    # 国内跳过显式 HTTP 代理，国外沿用 curl 的代理环境。两者都可能经过 TUN。
    proxy_args = ["--noproxy", "*"] if region == "国内" else []
    try:
        return subprocess.Popen(
            [
                "curl.exe", "-q", "--silent", f"--ipv{version}", *proxy_args,
                "--max-time", f"{remaining:.3f}", "--max-filesize", "1024",
                "--header", "Cache-Control: no-cache", "--header", "Pragma: no-cache",
                "--write-out", r"\n__STATUS__:%{http_code}",
                f"{probe.url}?fresh={time.time_ns()}",
            ],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
    except OSError:
        return None


def probe_result(process, probe):
    """未完成返回 None，成功返回空串，失败返回原因。"""
    if process is None:
        return "请求未启动"
    if process.poll() is None:
        return None
    output, _ = process.communicate()
    if process.returncode:
        return {
            5: "代理解析失败", 6: "DNS 解析失败", 7: "连接失败", 28: "超时",
            35: "TLS 握手失败", 60: "证书校验失败", 63: "响应过大",
        }.get(process.returncode, f"curl 错误 {process.returncode}")
    body, separator, status = output.rpartition(STATUS_MARKER)
    if not separator or not status.strip().isdigit():
        return "无有效状态码"
    if status.strip() != str(probe.status).encode("ascii"):
        return f"HTTP {status.strip().decode('ascii')}"
    if body != probe.body:
        return "正文不符"
    return ""


def stop_pending(jobs):
    for process in jobs.values():
        if process is not None:
            if process.poll() is None:
                try:
                    process.kill()
                except OSError:
                    pass  # 进程可能刚好自行退出。
            process.communicate()
    jobs.clear()


def probe_internet(versions, regions=REGIONS):
    """仅测指定地区和有地址的协议族。国内故障复测不发起国外请求。"""
    started = time.monotonic()
    deadline = started + PROBE_TIMEOUT
    results = {}
    pending = {}
    attempted = set()
    backup_at = {}
    errors = {}
    try:
        for key, probes in PROBES.items():
            if key[0] in regions and key[1] in versions:
                primary = probes[0]
                # 启动 curl 也需要时间。各组从自己的首选请求开始等，共用整轮截止时间。
                backup_at[key] = time.monotonic() + BACKUP_START_DELAY
                pending[key] = {primary: start_probe(primary, *key, deadline)}
                errors[key] = {}

        while pending:
            for key, jobs in list(pending.items()):
                for probe, process in list(jobs.items()):
                    if process is not None:
                        attempted.add(key)
                    error = probe_result(process, probe)
                    if error is None:
                        continue
                    del jobs[probe]
                    if not error:
                        results[key] = ProbeResult(True, probe.name, time.monotonic() - started)
                        break
                    errors[key][probe] = error

                now = time.monotonic()
                if key not in results and now < deadline:
                    if key in backup_at and (not jobs or now >= backup_at[key]):
                        del backup_at[key]
                        for probe in PROBES[key][1:]:
                            jobs[probe] = start_probe(probe, *key, deadline)
                    if jobs:
                        continue
                if key not in results:
                    reason = " / ".join(
                        f"{p.name} {errors[key].get(p, '超时')}" for p in PROBES[key]
                    )
                    results[key] = ProbeResult(False, reason, now - started, key in attempted)
                stop_pending(jobs)
                del pending[key]
            if pending:
                time.sleep(min(0.01, max(0, deadline - time.monotonic())))
        return results
    finally:
        for jobs in pending.values():
            stop_pending(jobs)
