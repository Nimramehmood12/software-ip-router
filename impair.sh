#!/usr/bin/env bash
# F9 - per-link impairment control with tc netem (delay, jitter, loss) and tc tbf (bandwidth).
#
#   sudo ./impair.sh set   [--delay MS] [--jitter MS] [--loss PCT] [--rate MBIT] [--links 2,3|all]
#   sudo ./impair.sh clear [--links 2,3|all]
#   sudo ./impair.sh show  [--links 2,3|all]
#   add --dry-run before the command to print the tc commands without running them
#
# The impairment is applied on BOTH ends of each selected veth pair, so a link with
# --delay 20 adds 20 ms in each direction (a 5-link path adds ~200 ms to the RTT).
# qdisc layout:  root netem (delay/loss)  ->  child tbf (rate)   [either one may be absent]
set -euo pipefail
cd "$(dirname "$0")"
source ./lib_topology.sh

DRY=0
if [[ "${1:-}" == "--dry-run" ]]; then DRY=1; shift; fi
CMD="${1:-}"; shift || true

DELAY="" JITTER="" LOSS="" RATE="" SEL="all"      # SEL = which links (LINKS is the topology array)
while [[ $# -gt 0 ]]; do
  case "$1" in
    --delay)  DELAY="$2";  shift 2 ;;
    --jitter) JITTER="$2"; shift 2 ;;
    --loss)   LOSS="$2";   shift 2 ;;
    --rate)   RATE="$2";   shift 2 ;;
    --links)  SEL="$2";    shift 2 ;;
    *) echo "unknown option $1"; exit 1 ;;
  esac
done

run() { if [[ $DRY == 1 ]]; then echo "  $*"; else "$@"; fi; }

link_ids() {
  if [[ "$SEL" == all ]]; then echo "${ALL_LINK_IDS[@]}"; else echo "${SEL//,/ }"; fi
}

# ends of link $1 -> "ns dev" lines
ends() {
  local want="$1" entry i left right
  for entry in "${LINKS[@]}"; do
    read -r i left right <<< "$entry"
    if [[ "$i" == "$want" ]]; then echo "$left v${i}l"; echo "$right v${i}r"; return; fi
  done
  echo "no such link: $want" >&2; exit 1
}

clear_dev() { run ip netns exec "$1" tc qdisc del dev "$2" root 2>/dev/null || true; }

apply_dev() {
  local ns="$1" dev="$2" parent="root" netem=""
  clear_dev "$ns" "$dev"
  [[ -n "$DELAY" ]]  && netem+=" delay ${DELAY}ms${JITTER:+ ${JITTER}ms}"
  [[ -n "$LOSS" ]]   && netem+=" loss ${LOSS}%"
  if [[ -n "$netem" ]]; then
    run ip netns exec "$ns" tc qdisc add dev "$dev" root handle 1: netem$netem || {
      echo "tc netem is not available in this kernel." >&2
      echo "  Ubuntu VM: sudo apt install linux-modules-extra-\$(uname -r) && sudo modprobe sch_netem" >&2
      echo "  WSL2: the default kernel has no netem; use the Ubuntu VM instead." >&2
      exit 1
    }
    parent="parent 1:1"
  fi
  if [[ -n "$RATE" ]]; then
    # burst >= rate/HZ (~10 ms of traffic) + one MTU; latency bounds the tbf queue
    local burst=$(( ${RATE%.*} * 1000000 / 8 / 100 + 3000 ))
    run ip netns exec "$ns" tc qdisc add dev "$dev" $parent handle 10: tbf \
        rate "${RATE}mbit" burst "${burst}" latency 100ms
  fi
}

case "$CMD" in
  set)
    [[ -n "$DELAY$LOSS$RATE" ]] || { echo "set needs --delay, --loss and/or --rate"; exit 1; }
    for id in $(link_ids); do
      while read -r ns dev; do apply_dev "$ns" "$dev"; done < <(ends "$id")
    done
    echo "impairment set on links: $(link_ids)  (delay=${DELAY:-0}ms jitter=${JITTER:-0}ms loss=${LOSS:-0}% rate=${RATE:-unlimited}${RATE:+mbit})"
    ;;
  clear)
    for id in $(link_ids); do
      while read -r ns dev; do clear_dev "$ns" "$dev"; done < <(ends "$id")
    done
    echo "impairment cleared on links: $(link_ids)"
    ;;
  show)
    for id in $(link_ids); do
      while read -r ns dev; do echo "== link $id  $ns/$dev"; ip netns exec "$ns" tc qdisc show dev "$dev"; done < <(ends "$id")
    done
    ;;
  *) echo "usage: sudo $0 [--dry-run] set|clear|show [--delay MS] [--jitter MS] [--loss PCT] [--rate MBIT] [--links 2,3|all]"; exit 1 ;;
esac
