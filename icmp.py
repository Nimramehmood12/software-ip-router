"""Minimal ICMP helpers (RFC 792). Echo is used by ping; Time Exceeded (type 11)
and Destination Unreachable (type 3) are used by router.py (F5) and traceroute.py (F7)."""
import struct

from ipv4 import compute_checksum

ECHO_REPLY = 0
DEST_UNREACHABLE = 3
ECHO_REQUEST = 8
TIME_EXCEEDED = 11


def build_icmp(icmp_type: int, code: int, rest: bytes, body: bytes = b"") -> bytes:
    """type, code, checksum, 4 bytes 'rest of header', body."""
    assert len(rest) == 4
    msg = struct.pack("!BBH", icmp_type, code, 0) + rest + body
    csum = compute_checksum(msg)
    return struct.pack("!BBH", icmp_type, code, csum) + rest + body


def build_echo(icmp_type: int, ident: int, seq: int, payload: bytes) -> bytes:
    return build_icmp(icmp_type, 0, struct.pack("!HH", ident, seq), payload)


def _quote_original(orig_raw: bytes) -> bytes:
    """RFC 792: original IPv4 header (IHL*4 bytes) + first 8 bytes of payload."""
    if not orig_raw:
        return b""
    ihl = (orig_raw[0] & 0x0F) * 4
    return orig_raw[:ihl + 8]


def build_time_exceeded(orig_raw: bytes, code: int = 0) -> bytes:
    """ICMP Time Exceeded (Type 11, Code 0 = TTL expired in transit)."""
    return build_icmp(TIME_EXCEEDED, code, b"\x00\x00\x00\x00", _quote_original(orig_raw))


def build_dest_unreachable(orig_raw: bytes, code: int = 0) -> bytes:
    """ICMP Destination Unreachable (Type 3, Code 0 = Net, Code 1 = Host)."""
    return build_icmp(DEST_UNREACHABLE, code, b"\x00\x00\x00\x00", _quote_original(orig_raw))


def parse_icmp(data: bytes) -> dict:
    if len(data) < 8:
        raise ValueError("ICMP message too short")
    icmp_type, code, csum = struct.unpack("!BBH", data[:4])
    out = {"type": icmp_type, "code": code, "checksum": csum,
           "rest": data[4:8], "body": data[8:],
           "checksum_ok": compute_checksum(data) == 0}
    if icmp_type in (ECHO_REQUEST, ECHO_REPLY):
        out["ident"], out["seq"] = struct.unpack("!HH", data[4:8])
    return out