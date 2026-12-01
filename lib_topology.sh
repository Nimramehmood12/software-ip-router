#!/usr/bin/env bash
# Shared topology definition, sourced by setup_topology.sh and impair.sh.
# Keep in sync with LINKS in gen_configs.py.
#
# Link k is subnet 10.0.k.0/24; the LEFT node gets .1, the RIGHT node gets .2.
# veth names: v<k>l (in the left namespace) and v<k>r (in the right namespace).
NODES=(hostA r1 r2 r3 r4 r5 hostB)
#      id left right
LINKS=("1 hostA r1"
       "2 r1 r2"
       "3 r2 r3"
       "4 r3 r4"
       "5 r4 r5"
       "6 r5 hostB"
       "7 r1 r3"      # mesh shortcut R1-R3
       "8 r2 r4")     # mesh shortcut R2-R4
ALL_LINK_IDS=(1 2 3 4 5 6 7 8)
