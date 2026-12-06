"""Shouts "is anyone from my room here?" and collects the answers."""
import ipaddress
import os
import socket
import time

import psutil

from p2pchat import config
from p2pchat.discovery import protocol

DEBUG = bool(os.environ.get("MESHLINK_DEBUG"))


def _log(msg: str) -> None:
    if DEBUG:
        print(f"[discovery] {msg}")


def broadcast_targets() -> list[str]:
    """Default addresses, plus the subnet broadcast address of every
    network adapter (Ethernet, Wi-Fi, hotspot), on any OS."""
    targets = list(config.BROADCAST_ADDRESSES)
    for addrs in psutil.net_if_addrs().values():
        for a in addrs:
            if a.family != socket.AF_INET or not a.netmask:
                continue
            if a.address.startswith("127."):
                continue
            try:
                net = ipaddress.ip_network(f"{a.address}/{a.netmask}", strict=False)
            except ValueError:
                continue
            if net.prefixlen >= 31:          # point-to-point links have no broadcast
                continue
            b = str(net.broadcast_address)
            if b not in targets:
                targets.append(b)
    return targets


def find_peers(broadcast_id: bytes, node_id: bytes,
               udp_port: int = config.UDP_PORT,
               wait: float = config.DISCOVERY_WAIT,
               limit: int = config.MAX_OUT) -> list[tuple[str, int]]:
    """Returns [(ip, tcp_port), ...] for the first `limit` nodes that answer.
    Stops early once it has enough, otherwise waits `wait` seconds."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.bind(("", 0))                       # any free port: the answers come back here
    try:
        request = protocol.build(protocol.REQUEST, broadcast_id, node_id, 0)
        targets = broadcast_targets()
        _log(f"sending to {targets}")
        for _ in range(2):                   # UDP can lose packets, so ask twice
            for address in targets:
                try:
                    sock.sendto(request, (address, udp_port))
                except OSError as e:         # e.g. no network: skip this address
                    _log(f"send to {address} failed: {e}")

        found = {}                           # node_id -> (ip, tcp_port); keeps arrival order
        end = time.time() + wait
        while len(found) < limit:
            remaining = end - time.time()
            if remaining <= 0:
                break
            sock.settimeout(remaining)
            try:
                data, addr = sock.recvfrom(64)
            except socket.timeout:           # waited long enough
                break
            except ConnectionResetError:     # Windows: ICMP "port unreachable" from an earlier send
                continue
            except OSError as e:
                _log(f"receive failed: {e}")
                break
            packet = protocol.parse(data)
            if (packet is not None
                    and packet.kind == protocol.REPLY
                    and packet.broadcast_id == broadcast_id
                    and packet.node_id != node_id):
                _log(f"reply from {addr[0]}")
                found[packet.node_id] = (addr[0], packet.tcp_port)   # same node twice counts once
        return list(found.values())
    finally:
        sock.close()