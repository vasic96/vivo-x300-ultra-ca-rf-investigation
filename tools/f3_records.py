#!/usr/bin/env python3
"""Offline, read-only: resolve hashed modem debug records (Qualcomm QShrink / F3) found
in QMDL captures, against a firmware string database.

A record is accepted only if the 4 bytes before the timestamp look like the real headers
(`<len> <0x80|0xc0> <x> 00`, e.g. `14 c0 06 00`) and the u32 at +8 is a known hash. This
removes most chance matches. Arguments are printed as raw u32 LE words (not fully decoded;
the first words matched printed values such as "Max DL CC" in practice).

You must supply the QShrink string DB yourself. It is derived from *your own* device's
firmware (the modem's QShrink/QSR hash->"file:line:format" table, e.g. decompressed from
the modem image's QDB) and is NOT shipped here. Expected format: colon-separated lines
`hash:...:...:...:source_file.c:format string`, i.e. field[0]=decimal hash (>0xffff),
field[4]=source filename, field[5]=format text.

usage: f3_records.py <qdb_strings.txt> <out_report.txt> <capture.qmdl> [<capture.qmdl> ...]
Progress on stderr.
"""
import collections, re, struct, sys, time

T0 = time.time()
def log(m): sys.stderr.write("[%6.1fs] %s\n" % (time.time() - T0, m)); sys.stderr.flush()

if len(sys.argv) < 4:
    sys.stderr.write(__doc__); sys.exit(2)
qdb_path = sys.argv[1]
out_path = sys.argv[2]
files = sys.argv[3:]

log("loading QShrink string DB: %s" % qdb_path)
db = {}
for line in open(qdb_path, 'r', errors='replace'):
    p = line.rstrip('\n').split(':', 5)
    if len(p) >= 6 and p[0].isdigit() and int(p[0]) > 0xffff:
        db[int(p[0])] = (p[4], p[1], p[5][:150])
log("hashes: %d" % len(db))

rx = re.compile(rb'(?=([\x0c-\x7f][\x80\xc0][\x00-\x1f]\x00))', re.S)
# Focus on the CA-capability / RF / MDB source files; widen as needed.
FOCUS = ('lte_rrc_cap_ca_mgr.c', 'lte_rrc_cap_ext_config.c', 'lte_rrc_mdb.c', 'lte_rrc_cap_efs.c',
         'lte_rrc_cap_nr5g.c', 'lte_rrc_cap_core.c', 'rflte_nv_parse_band_combos.c', 'rflte_mc_band_combos.c')
rep = []
for f in files:
    log("reading %s" % f)
    data = open(f, 'rb').read(); n = len(data)
    per_file = collections.Counter(); per_msg = collections.OrderedDict(); seen = 0
    for m in rx.finditer(data):
        i = m.start()
        if i + 12 > n: break
        h = struct.unpack_from('<I', data, i + 8)[0]
        v = db.get(h)
        if v is None: continue
        seen += 1; per_file[v[0]] += 1
        if v[0] in FOCUS:
            key = (v[0], v[1], v[2])
            if key not in per_msg:
                args = struct.unpack_from('<4I', data, i + 12) if i + 28 <= n else ()
                per_msg[key] = [0, i, data[i:i + 4].hex(), args]
            per_msg[key][0] += 1
    log("  %d header-checked records, %d distinct source files" % (seen, len(per_file)))
    rep.append("== %s  (%d bytes)  header-checked records: %d" % (f, n, seen))
    rep.append("   top source files: " + ", ".join("%s:%d" % kv for kv in per_file.most_common(12)))
    for (fn, ln, msg), (cnt, pos, hdr, args) in sorted(per_msg.items(), key=lambda kv: (kv[0][0], int(kv[0][1]))):
        rep.append("   %-30s L%-5s x%-4d hdr=%s args=%s  %s" % (fn, ln, cnt, hdr, ",".join(str(a) for a in args), msg[:95]))
    rep.append("")
open(out_path, 'w').write("\n".join(rep) + "\n")
log("wrote %s" % out_path)
