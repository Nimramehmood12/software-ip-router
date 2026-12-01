#!/usr/bin/env python3
"""F7 - overlay traceroute. Sends ICMP Echo Requests with TTL = 1, 2, 3 ... from Host A
into the first router. Every router whose TTL runs out answers with ICMP Time Exceeded
(its address on the incoming link), so each reply reveals one hop and its RTT. The trace
ends when the destination answers with an Echo Reply (or a router says Unreachable).

Usage: python3 traceroute.py --config configs/hostA.json [--dst 10.0.6.2] [-m 30] [-q 3] [-w 2]
Run it inside Host A's namespace:  sudo ip netns exec hostA python3 traceroute.py ...
"""
import argparse
import itertools
import json
import os
import socket
import struct
import sys
import time

from icmp import (DEST_UNREACHABLE, ECHO_REPLY, ECHO_REQUEST, TIME_EXCEEDED,
                  build_echo, parse_icmp)
from ipv4 import PROTO_ICMP, build_ipv4, parse_ipv4
from ping import quoted_seq

_seq = itertools.count(1)


def probe(sock, gw, src, dst, ttl, ident, timeout, size=40):
    """Send one probe. Returns (kind, responder_ip, rtt_ms) or None on timeout.
    kind is 'ttl' (Time Exceeded), 'reply' (Echo Reply from dst) or 'unreach'."""
    seq = next(_seq) & 0xFFFF
    payload = (struct.pack("!d", time.time()) + bytes(range(256)))[:max(size, 8)]
    pkt = build_ipv4(src, dst, PROTO_ICMP, build_echo(ECHO_REQUEST, ident, seq, payload), ttl=ttl)
    t0 = time.perf_counter()
    sock.sendto(pkt, gw)
    deadline = t0 + timeout
    while True:
        remaining = deadline - time.perf_counter()
        if remaining <= 0:
            return None
        sock.settimeout(remaining)
        try:
            data, _ = sock.recvfrom(65535)
        except socket.timeout:
            return None
        t1 = time.perf_counter()
        try:
            ip = parse_ipv4(data)
            if not ip["checksum_ok"] or ip["proto"] != PROTO_ICMP:
                continue
            ic = parse_icmp(ip["payload"])
        except ValueError:
            continue
        if not ic["checksum_ok"]:
            continue
        rtt = (t1 - t0) * 1000.0
        if ic["type"] == ECHO_REPLY and ic.get("ident") == ident and ic.get("seq") == seq:
            return ("reply", ip["src"], rtt)
        if ic["type"] in (TIME_EXCEEDED, DEST_UNREACHABLE) and quoted_seq(ic["body"], ident) == seq:
            return ("ttl" if ic["type"] == TIME_EXCEEDED else "unreach", ip["src"], rtt)
        # anything else (late reply to an older probe, ...) is ignored


def trace(sock, src, gw, dst, max_hops=30, probes=3, timeout=2.0, ident=None, on_hop=None):
    """Run a traceroute on an already-bound socket.
    Returns a list of hops: {"ttl": n, "probes": [(kind, ip, rtt_ms) | None, ...], "reached": bool}"""
    ident = (os.getpid() & 0xFFFF) if ident is None else ident
    hops = []
    for ttl in range(1, max_hops + 1):
        results = [probe(sock, gw, src, dst, ttl, ident, timeout) for _ in range(probes)]
        hop = {"ttl": ttl, "probes": results,
               "reached": any(r and r[0] in ("reply", "unreach") for r in results)}
        hops.append(hop)
        if on_hop:
            on_hop(hop)
        if hop["reached"]:
            break
    return hops


def format_hop(hop):
    parts, last = [], None
    for r in hop["probes"]:
        if r is None:
            parts.append("*")
            continue
        kind, ip, rtt = r
        if ip != last:                       # print the address only when it changes
            parts.append(ip)
            last = ip
        parts.append("%.3f ms%s" % (rtt, " !N" if kind == "unreach" else ""))
    return "%2d  %s" % (hop["ttl"], "  ".join(parts))


def hop_mean_rtts(hops):
    """Mean RTT per hop in ms (None where every probe timed out)."""
    out = []
    for h in hops:
        v = [r[2] for r in h["probes"] if r]
        out.append(sum(v) / len(v) if v else None)
    return out


def main():
    ap = argparse.ArgumentParser(description="Overlay traceroute")
    ap.add_argument("--config", required=True, help="host JSON (e.g. configs/hostA.json)")
    ap.add_argument("--dst", default="10.0.6.2", help="overlay destination IP")
    ap.add_argument("-m", "--max-hops", type=int, default=30)
    ap.add_argument("-q", "--probes", type=int, default=3, help="probes per hop")
    ap.add_argument("-w", "--timeout", type=float, default=2.0, help="seconds to wait per probe")
    a = ap.parse_args()

    cfg = json.load(open(a.config))
    src = cfg["overlay_ip"]
    gw = (cfg["gateway_ip"], int(cfg["gateway_port"]))
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((cfg["bind_ip"], int(cfg["bind_port"])))
    print("traceroute to %s from %s, %d hops max, %d probes per hop" % (
        a.dst, src, a.max_hops, a.probes))
    try:
        hops = trace(sock, src, gw, a.dst, a.max_hops, a.probes, a.timeout,
                     on_hop=lambda h: print(format_hop(h), flush=True))
    except KeyboardInterrupt:
        return 130
    return 0 if hops and hops[-1]["reached"] else 1


if __name__ == "__main__":
    sys.exit(main())
