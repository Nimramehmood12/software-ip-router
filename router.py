#!/usr/bin/env python3
"""F2 - software IPv4 router. One UDP datagram == one raw IPv4 packet.

Pipeline: recv -> parse -> verify checksum -> TTL check -> TTL-1 + new checksum
          -> lookup() -> pcap log -> send to next hop.

F5 (ICMP): on_ttl_expired() -> Time Exceeded (type 11/0), on_no_route() -> Destination
Unreachable (type 3/0), on_local_delivery() -> Echo Reply for pings addressed to the router.
Error messages are sourced from the router's address on the INCOMING link (that is what
traceroute prints), carry the original IP header + 8 payload bytes (RFC 792), are routed
back with the normal lookup() and are written to the pcap like any other packet.
"""
import argparse
import json
import logging
import selectors
import signal
import socket
import sys

from icmp import (DEST_UNREACHABLE, ECHO_REPLY, ECHO_REQUEST, TIME_EXCEEDED,
                  build_echo, build_icmp, parse_icmp)
from ipv4 import PROTO_ICMP, build_ipv4, decrement_ttl, parse_ipv4
from pcap_logger import PcapWriter
from routing_table import RoutingTable

log = logging.getLogger("router")

# ICMP error types: never generate an error about one of these (RFC 1812 4.3.2.7)
ICMP_ERROR_TYPES = {3, 4, 5, 11, 12}


class Router:
    def __init__(self, cfg: dict, pcap_path: str = None, backend: str = "linear"):
        self.name = cfg["name"]
        self.local_ips = set(cfg.get("local_ips", []))
        self.table = RoutingTable.from_config_dict(cfg, backend)
        self.socks = {}                          # (bind_ip, port) -> UDP socket
        self.iface_ip = {}                       # UDP socket -> router's overlay IP on that link
        for itf in cfg["interfaces"]:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.bind((itf["bind_ip"], int(itf.get("bind_port", 5000))))
            self.socks[(itf["bind_ip"], int(itf.get("bind_port", 5000)))] = s
            self.iface_ip[s] = itf.get("overlay_ip", itf["bind_ip"])
        self.pcap = PcapWriter(pcap_path) if pcap_path else None
        self.running = True
        self.stats = dict(rx=0, fwd=0, bad_header=0, bad_checksum=0,
                          ttl_expired=0, no_route=0, local=0, send_err=0,
                          icmp_sent=0, echo_replied=0)

    # ---------------- lookup + ICMP hooks (F3/F4/F5) ----------------
    def lookup(self, dst_int: int):
        """Standalone lookup interface (F3 linear now, F4 trie via --lookup trie)."""
        return self.table.lookup(dst_int)

    def on_ttl_expired(self, raw: bytes, ip: dict, in_sock):
        """F5: TTL ran out here -> ICMP Time Exceeded (type 11, code 0) to the sender."""
        self.stats["ttl_expired"] += 1
        log.info("%s: TTL expired %s -> %s", self.name, ip["src"], ip["dst"])
        self._send_icmp_error(raw, ip, in_sock, TIME_EXCEEDED, 0)

    def on_no_route(self, raw: bytes, ip: dict, in_sock):
        """F5: lookup() returned None -> ICMP Destination Unreachable (type 3, code 0)."""
        self.stats["no_route"] += 1
        log.info("%s: no route to %s", self.name, ip["dst"])
        self._send_icmp_error(raw, ip, in_sock, DEST_UNREACHABLE, 0)

    def on_local_delivery(self, raw: bytes, ip: dict, in_sock):
        """Packet addressed to one of this router's own IPs: answer ICMP Echo Requests
        (so routers can be pinged / used as traceroute targets), ignore the rest."""
        self.stats["local"] += 1
        if ip["proto"] == PROTO_ICMP:
            try:
                ic = parse_icmp(ip["payload"])
            except ValueError:
                return
            if ic["type"] == ECHO_REQUEST and ic["checksum_ok"]:
                reply = build_ipv4(ip["dst"], ip["src"], PROTO_ICMP,
                                   build_echo(ECHO_REPLY, ic["ident"], ic["seq"], ic["body"]),
                                   ttl=64)
                if self._send_generated(reply):
                    self.stats["echo_replied"] += 1
                return
        log.info("%s: packet for router itself from %s (proto %d, ignored)",
                 self.name, ip["src"], ip["proto"])

    # ---------------- helpers for packets the router creates ----------------
    def _send_icmp_error(self, raw: bytes, ip: dict, in_sock, icmp_type: int, code: int):
        # Never answer an ICMP error with an ICMP error, and only for first fragments.
        if ip["frag_offset"] != 0:
            return
        if ip["proto"] == PROTO_ICMP and ip["payload"] and ip["payload"][0] in ICMP_ERROR_TYPES:
            return
        quoted = raw[:ip["header_len"] + 8]              # original header + first 8 bytes
        src = self.iface_ip.get(in_sock) or sorted(self.local_ips)[0]
        icmp = build_icmp(icmp_type, code, b"\x00\x00\x00\x00", quoted)
        pkt = build_ipv4(src, ip["src"], PROTO_ICMP, icmp, ttl=64)
        if self._send_generated(pkt):
            self.stats["icmp_sent"] += 1

    def _send_generated(self, pkt: bytes) -> bool:
        """Route a packet this router created itself (ICMP) using the normal lookup."""
        route = self.lookup(int.from_bytes(pkt[16:20], "big"))
        if route is None:
            log.info("%s: no route back for generated packet, dropped", self.name)
            return False
        return self._transmit(pkt, route)

    def _transmit(self, pkt: bytes, route) -> bool:
        """pcap-log the packet and send it out of the route's socket."""
        if self.pcap:
            self.pcap.write(pkt)
        out = self.socks.get((route.local_bind_ip, route.local_bind_port))
        if out is None:
            log.error("%s: route %s uses unknown local socket %s:%d", self.name,
                      route.prefix, route.local_bind_ip, route.local_bind_port)
            return False
        try:
            out.sendto(pkt, (route.out_ip, route.out_port))
            return True
        except OSError as e:
            self.stats["send_err"] += 1
            log.warning("%s: send failed: %s", self.name, e)
            return False

    # ---------------- data plane ----------------
    def handle(self, data: bytes, addr, in_sock):
        self.stats["rx"] += 1
        try:
            ip = parse_ipv4(data)
        except ValueError as e:
            self.stats["bad_header"] += 1
            log.warning("%s: malformed packet from %s dropped: %s", self.name, addr, e)
            return
        if not ip["checksum_ok"]:
            self.stats["bad_checksum"] += 1
            log.warning("%s: bad IPv4 checksum from %s dropped", self.name, addr)
            return
        if ip["dst"] in self.local_ips:
            self.on_local_delivery(data, ip, in_sock)
            return
        if ip["ttl"] <= 1:
            self.on_ttl_expired(data, ip, in_sock)
            return
        pkt = decrement_ttl(data)
        route = self.lookup(ip["dst_int"])
        if route is None:
            self.on_no_route(data, ip, in_sock)
            return
        if self._transmit(pkt, route):
            self.stats["fwd"] += 1
            log.debug("%s: %s -> %s ttl %d->%d via %s:%d", self.name, ip["src"],
                      ip["dst"], ip["ttl"], ip["ttl"] - 1, route.out_ip, route.out_port)

    def run(self):
        sel = selectors.DefaultSelector()
        for s in self.socks.values():
            sel.register(s, selectors.EVENT_READ)
        log.info("%s: up, %d routes, lookup=%s, listening on %s", self.name,
                 len(self.table), self.table._backend, sorted(self.socks))
        try:
            while self.running:
                for key, _ in sel.select(timeout=0.5):
                    try:
                        data, addr = key.fileobj.recvfrom(65535)
                    except OSError as e:
                        log.warning("recv error: %s", e)
                        continue
                    self.handle(data, addr, key.fileobj)
        finally:
            if self.pcap:
                self.pcap.close()
            log.info("%s: stats %s", self.name, self.stats)


def main():
    ap = argparse.ArgumentParser(description="Software IPv4 router over UDP overlay")
    ap.add_argument("--config", required=True)
    ap.add_argument("--pcap", help="raw-IP pcap output path")
    ap.add_argument("--lookup", choices=["linear", "trie"], default="linear")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    with open(a.config) as f:
        cfg = json.load(f)
    r = Router(cfg, a.pcap, a.lookup)

    def stop(*_):
        r.running = False
    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    r.run()


if __name__ == "__main__":
    sys.exit(main())
