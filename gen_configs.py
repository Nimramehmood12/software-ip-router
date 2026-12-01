#!/usr/bin/env python3
"""Generate configs/{r1..r5,hostA,hostB}.json.

Topology (link k == subnet 10.0.k.0/24, LEFT node = .1, RIGHT node = .2):
    1 hostA-r1   2 r1-r2   3 r2-r3   4 r3-r4   5 r4-r5   6 r5-hostB   (chain)
    7 r1-r3      8 r2-r4                                              (mesh shortcuts)

Static routes are computed here: for every subnet each router gets either a
connected route (out = the peer on that link) or the next hop on a shortest
router-to-router path (hop count; ties -> lowest link id).  With the mesh
enabled the path A->B is r1,r2,r4,r5 and B->A is r5,r4,r3,r1 (both shortcuts
get used, in opposite directions).  --no-mesh gives the plain 5-router chain.

  --mode netns     UDP sockets bind/send on the real veth IPs (10.0.k.x)
  --mode loopback  same overlay IPs, but UDP uses 127.0.k.x on the host's lo,
                   so everything can be tested without root/namespaces.
  --show           also print every router's forwarding table
"""
import argparse
import json
import os
from collections import deque

PORT = 5000
# (link id, left node, right node) - keep in sync with lib_topology.sh
LINKS = [(1, "hostA", "r1"), (2, "r1", "r2"), (3, "r2", "r3"), (4, "r3", "r4"),
         (5, "r4", "r5"), (6, "r5", "hostB"), (7, "r1", "r3"), (8, "r2", "r4")]
MESH_IDS = {7, 8}
ROUTERS = ["r1", "r2", "r3", "r4", "r5"]


def link_ip(lid, node, links):
    for k, left, right in links:
        if k == lid:
            return "10.0.%d.%d" % (k, 1 if node == left else 2)
    raise KeyError(lid)


def peer_of(lid, node, links):
    for k, left, right in links:
        if k == lid:
            return right if node == left else left
    raise KeyError(lid)


def router_adjacency(links):
    """router -> list of (link id, neighbouring router)"""
    adj = {r: [] for r in ROUTERS}
    for k, a, b in links:
        if a in adj and b in adj:
            adj[a].append((k, b))
            adj[b].append((k, a))
    return adj


def distances(sources, adj):
    dist = {s: 0 for s in sources}
    q = deque(sources)
    while q:
        n = q.popleft()
        for _, nb in adj[n]:
            if nb not in dist:
                dist[nb] = dist[n] + 1
                q.append(nb)
    return dist


def routes_for(router, links, adj):
    routes = []
    for sid, a, b in links:                       # one route per subnet
        if router in (a, b):                      # connected: hand to the peer on that link
            lid = sid
        else:
            attached = [n for n in (a, b) if n in adj]
            dist = distances(attached, adj)
            cands = [(dist.get(nb, 10 ** 9), k) for k, nb in adj[router]]
            lid = min(cands)[1]                   # fewest hops, then lowest link id
        peer = peer_of(lid, router, links)
        routes.append({"prefix": "10.0.%d.0/24" % sid,
                       "out_ip": link_ip(lid, peer, links), "out_port": PORT,
                       "local_bind_ip": link_ip(lid, router, links), "local_bind_port": PORT,
                       "via": "%s (link %d)" % (peer, lid)})
    return routes


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["netns", "loopback"], default="netns")
    ap.add_argument("--outdir", default="configs")
    ap.add_argument("--no-mesh", action="store_true", help="plain chain, ignore links 7 and 8")
    ap.add_argument("--show", action="store_true", help="print each router's forwarding table")
    a = ap.parse_args()
    u = (lambda ip: ip.replace("10.", "127.", 1)) if a.mode == "loopback" else (lambda ip: ip)
    links = [l for l in LINKS if not (a.no_mesh and l[0] in MESH_IDS)]
    adj = router_adjacency(links)
    os.makedirs(a.outdir, exist_ok=True)

    def dump(name, obj):
        with open(os.path.join(a.outdir, name + ".json"), "w") as f:
            json.dump(obj, f, indent=2)

    for r in ROUTERS:
        mine = sorted(k for k, left, right in links if r in (left, right))
        ips = [link_ip(k, r, links) for k in mine]
        routes = routes_for(r, links, adj)
        if a.show:
            print("== %s  (%s)" % (r, ", ".join(ips)))
            for rt in routes:
                print("   %-14s -> %-18s via %s" % (rt["prefix"], u(rt["out_ip"]), rt["via"]))
        for rt in routes:
            rt.pop("via")
            rt["out_ip"], rt["local_bind_ip"] = u(rt["out_ip"]), u(rt["local_bind_ip"])
        dump(r, {"name": r, "local_ips": ips,
                 "interfaces": [{"bind_ip": u(ip), "bind_port": PORT, "overlay_ip": ip}
                                for ip in ips],
                 "routes": routes})

    dump("hostA", {"name": "hostA", "overlay_ip": "10.0.1.1", "bind_ip": u("10.0.1.1"),
                   "bind_port": PORT, "gateway_ip": u("10.0.1.2"), "gateway_port": PORT})
    dump("hostB", {"name": "hostB", "overlay_ip": "10.0.6.2", "bind_ip": u("10.0.6.2"),
                   "bind_port": PORT, "gateway_ip": u("10.0.6.1"), "gateway_port": PORT})
    print("wrote configs for mode=%s mesh=%s into %s/" % (a.mode, "off" if a.no_mesh else "on",
                                                          a.outdir))


if __name__ == "__main__":
    main()
