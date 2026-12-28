"""用内存中的模拟网卡和地址链表验证第二阶段，不访问真实网络。"""

import ctypes as ct
import ipaddress
import socket
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import wlan_addresses as wlan


def entry(ip, *, state=4, origin=1, flags=0, tail=None):
    address = ipaddress.ip_address(ip)
    raw = bytearray(16 if address.version == 4 else 28)
    family = socket.AF_INET if address.version == 4 else socket.AF_INET6
    raw[:2] = int(family).to_bytes(2, "little")
    offset = 4 if address.version == 4 else 8
    raw[offset:offset + len(address.packed)] = address.packed
    data = ct.create_string_buffer(bytes(raw))
    item = wlan._Unicast()
    item.length = ct.sizeof(item)
    item.address = wlan._SocketAddress(ct.cast(data, ct.c_void_p), len(raw))
    item.dad_state, item.suffix_origin, item.flags = state, origin, flags
    item.next = tail
    return ct.cast(ct.pointer(item), ct.POINTER(wlan._Entry))


def adapter(name, *, up=True, tail=None):
    item = wlan._Adapter()
    item.length = ct.sizeof(item)
    item.friendly_name = name
    item.oper_status = 1 if up else 2
    if tail is not None:
        item.next = ct.pointer(tail)
    return item


def snapshot(first):
    def get(family, flags, reserved, buffer, size):
        if len(buffer) < 16384:
            ct.cast(size, ct.POINTER(ct.c_uint32))[0] = 16384
            return 111
        ct.memmove(buffer, ct.byref(first), ct.sizeof(first))
        return 0

    with patch.object(ct, "windll", create=True) as windows:
        api = windows.iphlpapi.GetAdaptersAddresses
        api.side_effect = get
        result = wlan.read_addresses("WLAN")
        assert api.call_count == 2
        return result


class WlanAddressTests(unittest.TestCase):
    def test_one_adapter_dual_stack_with_link_local_gateway(self):
        target = adapter("wlan")
        target.unicast = entry("10.0.0.12", tail=entry("2606:4700::12"))
        target.gateways = entry("10.0.0.1", tail=entry("fe80::1"))
        target.dns = entry("192.0.2.53", tail=entry("192.0.2.53"))
        other = adapter("TUN", tail=target)
        other.unicast = entry("198.18.0.1")
        self.assertEqual(snapshot(other), wlan.Addresses(
            "10.0.0.12", "2606:4700::12", ("10.0.0.1", "fe80::1"), ("192.0.2.53",), True,
        ))

    def test_no_usable_address(self):
        target = adapter("WLAN")
        head = None
        for ip in ("0.0.0.0", "169.254.0.2", "127.0.0.1", "224.0.0.1", "255.255.255.255",
                   "::", "::1", "fe80::1", "fd00::1", "ff02::1", "::ffff:192.0.2.4"):
            head = entry(ip, tail=head)
        for state in range(4):  # 无效、待确认、重复、已弃用
            head = entry("10.0.0.10", state=state, tail=head)
        target.unicast = head
        self.assertEqual(snapshot(target), wlan.Addresses(is_up=True))

    def test_ipv6_only_prefer_stable_but_allow_temporary(self):
        target = adapter("WLAN")
        target.unicast = entry("2606:4700::2", origin=5, flags=2, tail=entry("2606:4700::1"))
        self.assertEqual(snapshot(target), wlan.Addresses(ipv6="2606:4700::1", is_up=True))
        target.unicast = entry("2606:4700::2", origin=5, flags=2)
        self.assertEqual(snapshot(target), wlan.Addresses(ipv6="2606:4700::2", is_up=True))

    def test_down_or_missing_interface(self):
        target = adapter("WLAN", up=False)
        target.unicast = entry("10.0.0.1")
        self.assertEqual(snapshot(target), wlan.Addresses(is_up=False))
        target.friendly_name = "WLAN 2"
        result = snapshot(target)
        self.assertTrue(result.error)
        self.assertIsNone(result.ipv4)
        self.assertIsNone(result.is_up)

    @patch.object(wlan, "_read_windows", side_effect=OSError("failed"))
    @patch.object(wlan.psutil, "net_if_addrs")
    @patch.object(wlan.psutil, "net_if_stats")
    def test_psutil_fallback_uses_only_named_interface(self, stats, addrs, _read):
        stats.return_value = {"wlan": SimpleNamespace(isup=True)}
        addrs.return_value = {
            "TUN": [Mock(family=socket.AF_INET, address="198.18.0.1")],
            "wlan": [Mock(family=socket.AF_INET6, address="fe80::1%3"),
                     Mock(family=socket.AF_INET6, address="2606:4700::4%3")],
        }
        result = wlan.read_addresses("WLAN")
        self.assertTrue(result.error)
        self.assertIsNone(result.ipv4)
        self.assertEqual(result.ipv6, "2606:4700::4")
        addrs.side_effect = OSError("failed")
        self.assertTrue(wlan.read_addresses("WLAN").error)


if __name__ == "__main__":
    unittest.main()
