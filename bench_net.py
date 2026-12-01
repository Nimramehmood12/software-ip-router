#!/usr/bin/env python3
"""F10 (network part) - one measurement trial, run inside Host A's namespace.

Sends --count ICMP Echo Requests to --dst at an offered rate of --pps, pipelined (not
stop-and-wait, so link delay does not throttle the sender), waits --drain seconds for the
stragglers, then optionally runs a traceroute for per-hop latency. Prints ONE JSON object:

  sent, received, loss_pct, offered_pps, delivered_pps      (forwarding rate end to end)
  rtt_min_ms / rtt_mean_ms / rtt_max_ms / rtt_stdev_ms
  hop_rtt_ms   [mean RTT to hop 1, hop 2, ... (null = no reply)]   (with --trace)

run_experiments.py calls this once per trial. Example by hand:
  sudo ip netns exec hostA python3 bench_net.py --config configs/hostA.json --trace
"""
import argparse
import json
import os
import select
import socket
import statistics
import struct
import sys
import time

from icmp import ECHO_REPLY, ECHO_REQUEST, build_echo, parse_icmp
from ipv4 import PROTO_ICMP, build_ipv4, parse_ipv4
from traceroute import hop_mean_rtts, trace


def flood(sock, src, gw, dst, count, pps, size, drain, ident):
    sent_at, rtts = {}, []
    payload_pad = bytes(range(256)) * (size // 256 + 1)
    start = time.perf_counter()
    last_send = None
    i = 0
    while True:
        now = time.perf_counter()
        if i < count and now >= start + i / pps:
            payload = (struct.pack("!d", time.time()) + payload_pad)[:max(size, 8)]
            pkt = build_ipv4(src, dst, PROTO_ICMP, build_echo(ECHO_REQUEST, ident, i, payload))
            sock.sendto(pkt, gw)
            sent_at[i] = time.perf_counter()
            i += 1
            if i == count:
                last_send = sent_at[i - 1]
            continue
        if i >= count and now >= last_send + drain:
            break
        wait = (start + i / pps - now) if i < count else (last_send + drain - now)
        if select.select([sock], [], [], max(0.0, min(wait, 0.05)))[0]:
            while True:                                  # drain everything that is queued
                try:
                    sock.settimeout(0)
                    data, _ = sock.recvfrom(65535)
                except (BlockingIOError, socket.timeout):
                    break
                t1 = time.perf_counter()
                try:
                    ip = parse_ipv4(data)
                    if not ip["checksum_ok"] or ip["proto"] != PROTO_ICMP:
                        continue
                    ic = parse_icmp(ip["payload"])
                except ValueError:
                    continue
                if ic["checksum_ok"] and ic["type"] == ECHO_REPLY and ic.get("ident") == ident:
                    seq = ic["seq"]
                    if seq in sent_at:
                        rtts.append((t1 - sent_at.pop(seq)) * 1000.0)   # pop => count dup once
    send_window = max(last_send - start, 1e-9)
    return rtts, send_window


def main():
    ap = argparse.ArgumentParser(description="One network measurement trial")
    ap.add_argument("--config", required=True)
    ap.add_argument("--dst", default="10.0.6.2")
    ap.add_argument("--count", type=int, default=200, help="echo requests to send")
    ap.add_argument("--pps", type=float, default=100, help="offered rate, packets/s")
    ap.add_argument("--size", type=int, default=56, help="ICMP payload bytes")
    ap.add_argument("--drain", type=float, default=2.0, help="seconds to wait for late replies")
    ap.add_argument("--trace", action="store_true", help="also run a traceroute (per-hop RTT)")
    ap.add_argument("--trace-timeout", type=float, default=2.0)
    a = ap.parse_args()

    cfg = json.load(open(a.config))
    src = cfg["overlay_ip"]
    gw = (cfg["gateway_ip"], int(cfg["gateway_port"]))
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((cfg["bind_ip"], int(cfg["bind_port"])))
    ident = os.getpid() & 0xFFFF

    rtts, window = flood(sock, src, gw, a.dst, a.count, a.pps, a.size, a.drain, ident)
    got = len(rtts)
    out = {
        "sent": a.count, "received": got,
        "loss_pct": round(100.0 * (a.count - got) / a.count, 2),
        "offered_pps": round(a.count / window, 1),
        "delivered_pps": round(got / window, 1),
        "rtt_min_ms": round(min(rtts), 3) if rtts else None,
        "rtt_mean_ms": round(statistics.mean(rtts), 3) if rtts else None,
        "rtt_max_ms": round(max(rtts), 3) if rtts else None,
        "rtt_stdev_ms": round(statistics.stdev(rtts), 3) if len(rtts) > 1 else None,
    }
    if a.trace:
        hops = trace(sock, src, gw, a.dst, timeout=a.trace_timeout, ident=ident)
        out["hop_rtt_ms"] = [None if v is None else round(v, 3) for v in hop_mean_rtts(hops)]
        out["trace_reached"] = bool(hops and hops[-1]["reached"])
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
