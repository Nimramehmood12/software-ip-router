#!/usr/bin/env bash
# No-root smoke test: same code, same topology, but UDP over 127.0.k.x instead of netns.
# Shows: ping (F6), traceroute (F7), ICMP Time Exceeded / Destination Unreachable (F5),
#        pinging a router, and the pcap check (F8).
# Usage: ./run_loopback_demo.sh [linear|trie] [--no-mesh]
set -euo pipefail
cd "$(dirname "$0")"
LOOKUP="${1:-linear}"
MESHFLAG="${2:-}"
python3 gen_configs.py --mode loopback --outdir configs_loopback $MESHFLAG
mkdir -p pcaps logs
PIDS=()
cleanup() { for p in "${PIDS[@]}"; do kill "$p" 2>/dev/null || true; done; wait 2>/dev/null || true; }
trap cleanup EXIT
for r in r1 r2 r3 r4 r5; do
  python3 router.py --config "configs_loopback/$r.json" --pcap "pcaps/$r.pcap" \
      --lookup "$LOOKUP" > "logs/$r.log" 2>&1 &
  PIDS+=($!)
done
python3 host_echo.py --config configs_loopback/hostB.json > logs/hostB.log 2>&1 &
PIDS+=($!)
sleep 1
H=configs_loopback/hostA.json
echo "### ping hostA -> hostB"
python3 ping.py --config $H -c 3 -i 0.2
echo; echo "### traceroute hostA -> hostB"
python3 traceroute.py --config $H -w 1
echo; echo "### ping with TTL=2 (expires at the 2nd router -> Time Exceeded)"
python3 ping.py --config $H -c 1 -t 2 -W 1 || true
echo; echo "### ping an unknown network 10.0.99.1 (-> Destination Unreachable)"
python3 ping.py --config $H --dst 10.0.99.1 -c 1 -W 1 || true
echo; echo "### ping router r3's own address (router answers Echo)"
python3 ping.py --config $H --dst 10.0.7.2 -c 2 -i 0.2 -W 1 || true
sleep 0.3
cleanup; trap - EXIT
echo; echo "--- router stats ---"
grep -h "stats" logs/r?.log | sed 's/^[0-9:]* //'
echo; echo "--- pcap check ---"
python3 pcap_check.py pcaps/r1.pcap pcaps/r2.pcap pcaps/r3.pcap pcaps/r4.pcap pcaps/r5.pcap | grep -E "pcap v|packets,"
