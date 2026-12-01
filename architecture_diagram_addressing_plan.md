# Architecture Diagram & Addressing Plan

**Project:** CS3001 Project 14 — Software IPv4 Router over a UDP Overlay  
**Team:** Shorouq Iqbal (24K-0914) & Nimra Mehmood (24K-0807) | Section BCS-5J  

---

## 1. Network Topology Diagram

The testbed consists of **7 isolated Linux network namespaces** (`hostA`, `r1`–`r5`, `hostB`) interconnected by **8 virtual Ethernet (`veth`) pairs**. Links 1–6 form a 5-router linear chain, while Links 7 and 8 add mesh shortcuts (`r1–r3` and `r2–r4`). Kernel IP forwarding (`net.ipv4.ip_forward`) is disabled (`0`) in every namespace so all packet forwarding is performed exclusively by our Python data plane.

```mermaid
graph LR
    hostA["hostA<br/>(ping / traceroute / bench_net)<br/>10.0.1.1"]
    r1["r1 (router.py)"]
    r2["r2 (router.py)"]
    r3["r3 (router.py)"]
    r4["r4 (router.py)"]
    r5["r5 (router.py)"]
    hostB["hostB<br/>(host_echo.py)<br/>10.0.6.2"]

    hostA ---|"Link 1: 10.0.1.0/24<br/>v1l (.1) — v1r (.2)"| r1
    r1 ---|"Link 2: 10.0.2.0/24<br/>v2l (.1) — v2r (.2)"| r2
    r2 ---|"Link 3: 10.0.3.0/24<br/>v3l (.1) — v3r (.2)"| r3
    r3 ---|"Link 4: 10.0.4.0/24<br/>v4l (.1) — v4r (.2)"| r4
    r4 ---|"Link 5: 10.0.5.0/24<br/>v5l (.1) — v5r (.2)"| r5
    r5 ---|"Link 6: 10.0.6.0/24<br/>v6l (.1) — v6r (.2)"| hostB

    r1 -.-|"Link 7 (Mesh): 10.0.7.0/24<br/>v7l (.1) — v7r (.2)"| r3
    r2 -.-|"Link 8 (Mesh): 10.0.8.0/24<br/>v8l (.1) — v8r (.2)"| r4
```

---

## 2. Addressing Plan

Each link `k` is assigned subnet `10.0.k.0/24`. The **left** node receives `.1` on interface `v<k>l`, and the **right** node receives `.2` on interface `v<k>r`. Every overlay link uses **UDP port `5000`** on both ends.

| Link ID | Type | Subnet | Left Node | Left Interface & IP | Right Node | Right Interface & IP | UDP Port |
|---|---|---|---|---|---|---|---|
| **1** | Chain | `10.0.1.0/24` | `hostA` | `v1l` — `10.0.1.1` | `r1` | `v1r` — `10.0.1.2` | `5000` |
| **2** | Chain | `10.0.2.0/24` | `r1` | `v2l` — `10.0.2.1` | `r2` | `v2r` — `10.0.2.2` | `5000` |
| **3** | Chain | `10.0.3.0/24` | `r2` | `v3l` — `10.0.3.1` | `r3` | `v3r` — `10.0.3.2` | `5000` |
| **4** | Chain | `10.0.4.0/24` | `r3` | `v4l` — `10.0.4.1` | `r4` | `v4r` — `10.0.4.2` | `5000` |
| **5** | Chain | `10.0.5.0/24` | `r4` | `v5l` — `10.0.5.1` | `r5` | `v5r` — `10.0.5.2` | `5000` |
| **6** | Chain | `10.0.6.0/24` | `r5` | `v6l` — `10.0.6.1` | `hostB` | `v6r` — `10.0.6.2` | `5000` |
| **7** | Mesh Shortcut | `10.0.7.0/24` | `r1` | `v7l` — `10.0.7.1` | `r3` | `v7r` — `10.0.7.2` | `5000` |
| **8** | Mesh Shortcut | `10.0.8.0/24` | `r2` | `v8l` — `10.0.8.1` | `r4` | `v8r` — `10.0.8.2` | `5000` |

*(Note: In `--mode loopback` testing, overlay IPv4 headers retain `10.0.k.x` addresses while UDP sockets bind to `127.0.k.x:5000` on the host loopback interface.)*

---

## 3. Devices, Interfaces & Software Roles

| Device (Namespace) | Assigned Overlay IPs | Process / Scripts | Role |
|---|---|---|---|
| **hostA** | `10.0.1.1` | `ping.py`, `traceroute.py`, `bench_net.py` | Originates ICMP Echo Requests and Traceroute probes; measures RTT, loss, and delivery rate. |
| **r1** | `10.0.1.2`, `10.0.2.1`, `10.0.7.1` | `router.py` | Edge router for `hostA`; connects to `r2` and mesh shortcut `r3`. |
| **r2** | `10.0.2.2`, `10.0.3.1`, `10.0.8.1` | `router.py` | Core router; connects to `r1`, `r3`, and mesh shortcut `r4`. |
| **r3** | `10.0.3.2`, `10.0.4.1`, `10.0.7.2` | `router.py` | Core router; connects to `r2`, `r4`, and mesh shortcut `r1`. |
| **r4** | `10.0.4.2`, `10.0.5.1`, `10.0.8.2` | `router.py` | Core router; connects to `r3`, `r5`, and mesh shortcut `r2`. |
| **r5** | `10.0.5.2`, `10.0.6.1` | `router.py` | Edge router for `hostB`; connects to `r4` and `hostB`. |
| **hostB** | `10.0.6.2` | `host_echo.py` | Destination host; listens on UDP `5000` and replies to ICMP Echo Requests with Echo Replies. |

---

## 4. Packet Encapsulation & Router Data Plane

Each UDP datagram sent on port `5000` carries **one complete raw IPv4 packet** (20-byte IPv4 header built with Python `struct` + ICMP payload).

```text
+---------------------------+----------------------------+---------------------+
| Outer UDP Overlay (5000)  | Raw IPv4 Header (20 bytes) | ICMP Header + Data  |
| (veth link transport)     | (TTL, Proto=1, Checksum)   | (Echo / Error)      |
+---------------------------+----------------------------+---------------------+
```

### Per-Packet Router Pipeline (`router.py`)

```mermaid
flowchart TD
    A[Receive UDP Datagram] --> B[Parse IPv4 Header & Verify RFC 1071 Checksum]
    B -->|Invalid| C[Drop Packet]
    B -->|Valid| D{Dst IP in local_ips?}
    D -->|Yes| E[Local Delivery: Reply if ICMP Echo Request]
    D -->|No| F{TTL <= 1?}
    F -->|Yes| G[Generate ICMP Time Exceeded Type 11/0]
    F -->|No| H[Decrement TTL & Recompute IPv4 Checksum]
    H --> I[Longest-Prefix Match: Linear or Binary Trie]
    I -->|No Match| J[Generate ICMP Destination Unreachable Type 3/0]
    I -->|Matched| K[Write Packet to Raw-IP .pcap]
    K --> L[Forward via Outgoing UDP Socket]
```

---

## 5. Communication Flows

Static shortest-hop forwarding tables are generated by `gen_configs.py` (ties broken by lowest link ID):

* **Forward Path (Mesh Enabled — 5 Hops):**  
  `hostA (10.0.1.1)` → `r1 (10.0.1.2)` → `r2 (10.0.2.2)` → `r4 (10.0.8.2)` → `r5 (10.0.5.2)` → `hostB (10.0.6.2)`  
  *(Uses mesh shortcut Link 8: `r2–r4`.)*
* **Return Path (Mesh Enabled — 5 Hops):**  
  `hostB (10.0.6.2)` → `r5 (10.0.6.1)` → `r4 (10.0.5.1)` → `r3 (10.0.4.1)` → `r1 (10.0.7.1)` → `hostA (10.0.1.1)`  
  *(Uses mesh shortcut Link 7: `r1–r3`.)*
* **Chain-Only Path (`--no-mesh` / `MESH=0` — 6 Hops):**  
  `hostA` ↔ `r1` ↔ `r2` ↔ `r3` ↔ `r4` ↔ `r5` ↔ `hostB`
* **ICMP Error Flow (Time Exceeded / Destination Unreachable):**  
  When TTL reaches `0` or no prefix matches, the router constructs an ICMP error sourced from its **incoming interface IP**, quotes the original IPv4 header + first 8 payload bytes (RFC 792), logs it to its `.pcap`, and routes it back to `hostA` via its forwarding table.
* **Link Impairment Layer (`impair.sh`):**  
  Controlled delay, jitter, and packet loss (`tc netem`, root handle `1:`) and bandwidth caps (`tc tbf`, child handle `10:`) are applied symmetrically to both ends (`v<k>l` and `v<k>r`) of selected `veth` pairs.