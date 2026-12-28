"""从同一块 Windows 网卡读取可用地址、默认网关和 DNS。"""

import ctypes as ct
import ipaddress
import socket
from typing import NamedTuple, Optional, Tuple

import psutil


class Addresses(NamedTuple):
    ipv4: Optional[str] = None
    ipv6: Optional[str] = None
    gateways: Tuple[str, ...] = ()
    dns: Tuple[str, ...] = ()
    is_up: Optional[bool] = None
    error: str = ""


# Windows SDK iptypes.h。只声明读取到的前缀，指针由 GetAdaptersAddresses 的缓冲区持有。
class _SocketAddress(ct.Structure):
    _fields_ = [("data", ct.c_void_p), ("length", ct.c_int)]

    def ip(self):
        if not self.data or self.length < 2:
            return None
        raw = ct.string_at(self.data, min(self.length, 28))
        family = int.from_bytes(raw[:2], "little")
        if family == socket.AF_INET and len(raw) >= 16:
            return ipaddress.IPv4Address(raw[4:8])
        if family == socket.AF_INET6 and len(raw) >= 28:
            return ipaddress.IPv6Address(raw[8:24])
        return None


class _Entry(ct.Structure):
    pass


# 网关、DNS、单播地址链表共用的前缀。
_Entry._fields_ = [
    ("length", ct.c_uint32), ("flags", ct.c_uint32),
    ("next", ct.POINTER(_Entry)), ("address", _SocketAddress),
]


class _Unicast(_Entry):
    _fields_ = [
        ("prefix_origin", ct.c_uint32), ("suffix_origin", ct.c_uint32),
        ("dad_state", ct.c_uint32),
    ]


class _Adapter(ct.Structure):
    pass


_Adapter._fields_ = [
    ("length", ct.c_uint32), ("index", ct.c_uint32),
    ("next", ct.POINTER(_Adapter)), ("name", ct.c_void_p),
    ("unicast", ct.POINTER(_Entry)), ("anycast", ct.c_void_p),
    ("multicast", ct.c_void_p), ("dns", ct.POINTER(_Entry)),
    ("suffix", ct.c_void_p), ("description", ct.c_void_p),
    ("friendly_name", ct.c_wchar_p), ("mac", ct.c_ubyte * 8),
    ("mac_length", ct.c_uint32), ("flags", ct.c_uint32),
    ("mtu", ct.c_uint32), ("if_type", ct.c_uint32),
    ("oper_status", ct.c_uint32), ("ipv6_index", ct.c_uint32),
    ("zones", ct.c_uint32 * 16), ("prefix", ct.c_void_p),
    ("tx_speed", ct.c_uint64), ("rx_speed", ct.c_uint64),
    ("wins", ct.c_void_p), ("gateways", ct.POINTER(_Entry)),
]

_GLOBAL_V6 = ipaddress.IPv6Network("2000::/3")
_DAD_PREFERRED = 4
_TRANSIENT = 2
_RANDOM_SUFFIX = 5
_IF_UP = 1
_INCLUDE_GATEWAYS = 0x80
_BUFFER_OVERFLOW = 111


def _select(candidates):
    """允许校园网私有 IPv4。IPv6 优先使用稳定全局单播地址。"""
    ipv4 = ipv6 = None
    for _, ip in sorted(candidates, key=lambda item: item[0]):
        if ip is None or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved:
            continue
        if ip.version == 4 and ip.packed[0] and ipv4 is None:
            ipv4 = str(ip)
        elif ip.version == 6 and ip in _GLOBAL_V6 and ip.is_global and ipv6 is None:
            ipv6 = str(ip)
    return ipv4, ipv6


def _entries(pointer):
    while pointer:
        item = pointer.contents
        yield item
        pointer = item.next


def _servers(pointer):
    # IPv6 网关常为链路本地地址，不能套用本机全局地址的筛选规则。
    ips = (entry.address.ip() for entry in _entries(pointer))
    return tuple(dict.fromkeys(str(ip) for ip in ips if ip and not ip.is_unspecified))


def _unicast(pointer):
    for entry in _entries(pointer):
        if entry.length < ct.sizeof(_Unicast):
            continue
        item = _Unicast.from_address(ct.addressof(entry))
        if item.dad_state != _DAD_PREFERRED:
            continue
        temporary = bool(item.flags & _TRANSIENT) or item.suffix_origin == _RANDOM_SUFFIX
        yield temporary, item.address.ip()


def _read_windows(interface):
    get = ct.windll.iphlpapi.GetAdaptersAddresses
    get.argtypes = [ct.c_uint32, ct.c_uint32, ct.c_void_p, ct.c_void_p, ct.POINTER(ct.c_uint32)]
    get.restype = ct.c_uint32
    size = ct.c_uint32(15 * 1024)
    for _ in range(3):
        buffer = ct.create_string_buffer(size.value)
        code = get(socket.AF_UNSPEC, _INCLUDE_GATEWAYS, None, buffer, ct.byref(size))
        if code != _BUFFER_OVERFLOW:
            break
    if code:
        raise OSError(f"GetAdaptersAddresses 错误 {code}")

    for adapter in _entries(ct.cast(buffer, ct.POINTER(_Adapter))):
        if adapter.length < ct.sizeof(_Adapter):
            raise OSError("网卡信息不完整")
        if (adapter.friendly_name or "").casefold() != interface.casefold():
            continue
        up = adapter.oper_status == _IF_UP
        v4, v6 = _select(_unicast(adapter.unicast)) if up else (None, None)
        return Addresses(v4, v6, _servers(adapter.gateways), _servers(adapter.dns), up)
    return Addresses(error=f"未识别到网卡 {interface}")


def read_addresses(interface: str) -> Addresses:
    """优先一次查询双栈配置。系统接口异常时只从同名网卡获取地址。"""
    try:
        return _read_windows(interface)
    except (OSError, AttributeError, ValueError) as exc:
        error = f"网关与 DNS 未确认（{exc}）"
    try:
        for name, rows in psutil.net_if_addrs().items():
            if name.casefold() != interface.casefold():
                continue
            stats = psutil.net_if_stats().get(name)
            up = stats.isup if stats else None
            candidates = (
                (False, ipaddress.ip_address(row.address.split("%", 1)[0]))
                for row in rows if row.family in (socket.AF_INET, socket.AF_INET6)
            )
            v4, v6 = _select(candidates) if up is not False else (None, None)
            return Addresses(v4, v6, is_up=up, error=error)
        return Addresses(error=f"未识别到网卡 {interface}")
    except (OSError, ValueError, psutil.Error) as exc:
        return Addresses(error=f"读取网卡地址失败（{exc}）")
