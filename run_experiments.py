#!/usr/bin/env python3
"""F9 + F10 - run the network experiments: 3 trials per condition, mean and stdev.

  E2 delay : tc netem delay 20 / 100 / 200 ms on every link  -> RTT, per-hop RTT (traceroute)
  E3 loss  : tc netem loss 0 / 2 / 5 %           on every link  -> ping success, loss, delivery rate
  E4 rate  : tc tbf rate 1 / 10 / 100 Mbit       on every link  -> delivery rate under a bandwidth cap
  (E1, lookup scaling linear vs trie, is bench_lookup.py)

Prerequisites (root):  ./setup_topology.sh up   and   ./run_routers.sh start trie
Usage:  sudo python3 run_experiments.py [--exp e2 e3 e4] [--runs 3] [--links all] [--quick] [--dry-run]

Writes results/net_trials.csv (every trial) and results/net_summary.csv (mean / stdev).
Impairments are applied on both ends of every selected link, so a delay of D ms adds D ms per
link per direction (RTT grows by about 2 x D x links-on-path) and loss p applies per link crossing.
"""
import argparse
import csv
import json
import os
import statistics
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PATH_LINKS = 5          # links crossed one way by A->B and B->A with the mesh enabled (6 without)

METRICS = ["loss_pct", "rtt_mean_ms", "rtt_stdev_ms", "rtt_max_ms", "delivered_pps"]


def sh(cmd, dry, capture=False):
    if dry:
        print("  $", " ".join(cmd))
        return ""
    r = subprocess.run(cmd, cwd=HERE, capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit("command failed: %s\n%s%s" % (" ".join(cmd), r.stdout, r.stderr))
    return r.stdout


def mean_sd(vals):
    vals = [v for v in vals if v is not None]
    if not vals:
        return None, None
    return statistics.mean(vals), (statistics.stdev(vals) if len(vals) > 1 else 0.0)


def plan(a):
    """-> list of (experiment, label, impair-args, bench-args)"""
    q = a.quick
    out = []
    if "e2" in a.exp:
        for d in a.delays:
            rtt_bound = 2.0 * d * PATH_LINKS / 1000.0
            out.append(("E2_delay", "%gms" % d, ["--delay", str(d)],
                        ["--count", "30" if q else "100", "--pps", "50",
                         "--drain", "%.1f" % (rtt_bound + 1.5), "--trace",
                         "--trace-timeout", "%.1f" % (rtt_bound + 1.5)]))
    if "e3" in a.exp:
        for p in a.losses:
            impair = ["--loss", str(p)] if p > 0 else None
            out.append(("E3_loss", "%g%%" % p, impair,
                        ["--count", "100" if q else "300", "--pps", "100", "--drain", "1.5",
                         "--trace", "--trace-timeout", "1.0"]))
    if "e4" in a.exp:
        for r in a.rates:
            out.append(("E4_rate", "%gMbit" % r, ["--rate", str(r)],
                        ["--count", "400" if q else "800", "--pps", "400", "--size", "1000",
                         "--drain", "1.5"]))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--exp", nargs="+", default=["e2", "e3", "e4"], choices=["e2", "e3", "e4"])
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--links", default="all", help="links to impair, e.g. 'all' or '2,3'")
    ap.add_argument("--delays", type=float, nargs="+", default=[20, 100, 200])
    ap.add_argument("--losses", type=float, nargs="+", default=[0, 2, 5])
    ap.add_argument("--rates", type=float, nargs="+", default=[1, 10, 100])
    ap.add_argument("--quick", action="store_true", help="fewer packets per trial (smoke test)")
    ap.add_argument("--dry-run", action="store_true", help="print commands only")
    a = ap.parse_args()

    if not a.dry_run:
        if os.geteuid() != 0:
            sys.exit("run with sudo")
        if "hostA" not in sh(["ip", "netns", "list"], False):
            sys.exit("namespaces missing: run ./setup_topology.sh up and ./run_routers.sh start trie")
    os.makedirs(os.path.join(HERE, "results"), exist_ok=True)

    trials, summary = [], []
    try:
        for exp, label, impair, bench in plan(a):
            print("\n=== %s  %s  (%d runs)" % (exp, label, a.runs))
            sh(["./impair.sh", "clear", "--links", a.links], a.dry_run)
            if impair:
                sh(["./impair.sh", "set"] + impair + ["--links", a.links], a.dry_run)
            rows = []
            for run in range(1, a.runs + 1):
                cmd = ["ip", "netns", "exec", "hostA", "python3", "bench_net.py",
                       "--config", "configs/hostA.json"] + bench
                out = sh(cmd, a.dry_run)
                if a.dry_run:
                    continue
                m = json.loads(out)
                rows.append(m)
                trials.append([exp, label, run] + [m.get(k) for k in METRICS] +
                              [";".join("" if v is None else str(v) for v in m.get("hop_rtt_ms", []))])
                print("  run %d: loss=%s%%  rtt=%s ms  delivered=%s pps  hops=%s" % (
                    run, m["loss_pct"], m["rtt_mean_ms"], m["delivered_pps"], m.get("hop_rtt_ms", "-")))
            if rows:
                srow = [exp, label, len(rows)]
                for k in METRICS:
                    mu, sd = mean_sd([r.get(k) for r in rows])
                    srow += [None if mu is None else round(mu, 3), None if sd is None else round(sd, 3)]
                ok = [100.0 - r["loss_pct"] for r in rows]
                mu, sd = mean_sd(ok)
                srow += [round(mu, 2), round(sd, 2)]
                hops = [r.get("hop_rtt_ms") for r in rows if r.get("hop_rtt_ms")]
                if hops:
                    n = max(len(h) for h in hops)
                    means = []
                    for i in range(n):
                        mu, _ = mean_sd([h[i] for h in hops if i < len(h)])
                        means.append("" if mu is None else "%.3f" % mu)
                    srow.append(";".join(means))
                else:
                    srow.append("")
                summary.append(srow)
    finally:
        sh(["./impair.sh", "clear", "--links", a.links], a.dry_run)   # always leave links clean

    if a.dry_run:
        return 0
    with open(os.path.join(HERE, "results", "net_trials.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["experiment", "condition", "run"] + METRICS + ["hop_rtt_ms_per_hop"])
        w.writerows(trials)
    head = ["experiment", "condition", "runs"]
    for k in METRICS:
        head += [k + "_mean", k + "_stdev"]
    head += ["ping_success_pct_mean", "ping_success_pct_stdev", "hop_rtt_ms_mean_per_hop"]
    with open(os.path.join(HERE, "results", "net_summary.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(head)
        w.writerows(summary)

    col = {h: i for i, h in enumerate(head)}
    print("\n%-9s %-9s %12s %14s %14s %14s" % ("exp", "cond", "success %", "RTT mean ms", "RTT sd (runs)", "delivered pps"))
    for s in summary:
        print("%-9s %-9s %12s %14s %14s %14s" % (
            s[0], s[1], s[col["ping_success_pct_mean"]], s[col["rtt_mean_ms_mean"]],
            s[col["rtt_mean_ms_stdev"]], s[col["delivered_pps_mean"]]))
    print("\nsaved results/net_trials.csv and results/net_summary.csv")
    return 0


if __name__ == "__main__":
    sys.exit(main())
