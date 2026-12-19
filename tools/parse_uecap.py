#!/usr/bin/env python3
"""Summarise / diff advertised LTE CA combos from UE-EUTRA-Capability dumps.

Input is a Wireshark/tshark verbose text dissection of a UECapabilityInformation message
(the `supportedBandCombinationReduced-r13` section). Produces a per-combo distinct-band
histogram and examples; with two files, also diffs them (useful for before/after an EFS
write, or vivo-vs-other-device comparisons).

usage:
  parse_uecap.py <capA.txt>              # summarise one capture
  parse_uecap.py <capA.txt> <capB.txt>   # summarise both and diff

Produce the input with e.g.:
  scat -t qc -d capture.qmdl -F out.pcap        # decode the qmdl
  tshark -r out.pcap -V -Y lte-rrc.ueCapabilityInformation > capA.txt
"""
import re, sys, collections

def parse(path):
    lines = open(path, errors='replace').read().splitlines()
    start = next((i for i, l in enumerate(lines) if 'supportedBandCombinationReduced-r13:' in l), None)
    if start is None:
        return None
    base_indent = len(lines[start]) - len(lines[start].lstrip())
    combos, cur = [], None
    for l in lines[start + 1:]:
        if not l.strip():
            continue
        ind = len(l) - len(l.lstrip())
        if ind <= base_indent:
            break
        s = l.strip()
        if ind == base_indent + 4 and s.startswith('Item'):
            if cur is not None: combos.append(cur)
            cur = []
        m = re.search(r'bandEUTRA-r13:\s*(\d+)', s)
        if m and cur is not None:
            cur.append(int(m.group(1)))
    if cur is not None: combos.append(cur)
    return combos

def stats(cs, name):
    if not cs:
        print(f"{name}: no supportedBandCombinationReduced-r13 section found"); return
    d = collections.Counter(len(set(c)) for c in cs)
    print(f"\n{name}: {len(cs)} combos; distinct-band histogram = {dict(sorted(d.items()))}")
    print("  max distinct bands:", max(len(set(c)) for c in cs))
    for k in sorted(d):
        ex = ['+'.join('B%d' % b for b in c) for c in cs if len(set(c)) == k][:6]
        print(f"   {k}-band examples:", ex)

def main():
    if len(sys.argv) < 2:
        sys.stderr.write(__doc__); sys.exit(2)
    a = parse(sys.argv[1]); stats(a, sys.argv[1])
    if len(sys.argv) >= 3:
        b = parse(sys.argv[2]); stats(b, sys.argv[2])
        print("\nidentical combo list:", a == b)
        if a and b and a != b:
            sa, sb = set(map(tuple, a)), set(map(tuple, b))
            print("  only in A:", len(sa - sb), [list(x) for x in list(sa - sb)[:10]])
            print("  only in B:", len(sb - sa), [list(x) for x in list(sb - sa)[:10]])

if __name__ == '__main__':
    main()
