#!/usr/bin/env python3
"""Read-only recursive EFS2 dump over the on-device diag socket.

Walks the whole modem EFS filesystem (OPENDIR/READDIR/CLOSEDIR), pulls every regular
file (OPEN/READ/CLOSE), records symlinks via READLINK, and mirrors everything under
<outdir>/tree/<efs path>. Writes INDEX.tsv (path, type, mode, size, sha256). Resumable:
files already present on disk are skipped unless --force.

NO write/unlink/mkdir commands are ever sent. Self-orchestrates the bridge:
  host listener 127.0.0.1:PORT  <--(adb reverse)--  phone /vendor/bin/diag_socket_log

Requires: adb, a rooted device exposing /vendor/bin/diag_socket_log, and efs2_tool.py
next to this script. Set ANDROID_SERIAL if more than one device/emulator is attached.

usage: efs2_dump.py [--outdir DIR] [--port 2505] [--root /] [--force]

PRIVACY: EFS contains subscriber identifiers (ICCID/IMSI/loci). The resulting tree is
for your own device and should be kept local.
"""
import argparse, hashlib, importlib.util, os, socket, struct, subprocess, sys, threading, time

SER = os.environ.get('ANDROID_SERIAL')  # optional; empty -> adb's default device
def adb(*args):
    return ['adb'] + (['-s', SER] if SER else []) + list(args)

TOOL = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'efs2_tool.py')
spec = importlib.util.spec_from_file_location('eftool', TOOL)
E = importlib.util.module_from_spec(spec); spec.loader.exec_module(E)

OPENDIR, READDIR, CLOSEDIR, READLINK = 11, 12, 13, 7
T0 = time.time()
def log(m): sys.stderr.write('[%6.1fs] %s\n' % (time.time() - T0, m)); sys.stderr.flush()

class Dump(E.Diag):
    def req(self, pkt, cmd, tries=4, per=4.0):
        for _ in range(tries):
            try: self.c.sendall(E.frame(pkt))
            except OSError: return None
            dl = time.time() + per
            while time.time() < dl:
                self.c.settimeout(max(0.05, dl - time.time()))
                try: ch = self.c.recv(65536)
                except socket.timeout: break
                if not ch: return None
                self.buf += ch
                for p in self._frames():
                    if len(p) >= 4 and p[0] == E.F and p[1] == E.FS and (p[2] | (p[3] << 8)) == cmd:
                        return p[4:]
        return None

    def readlink(self, path):
        r = self.req(E.hdr(READLINK) + path.encode() + b'\0', READLINK)
        if not r or len(r) < 4 or struct.unpack_from('<I', r, 0)[0] != 0: return None
        return r[4:].split(b'\0', 1)[0].decode('latin1', 'replace')

    def listdir(self, path):
        """Yield (name, entry_type, mode, size) for a directory."""
        r = self.req(E.hdr(OPENDIR) + path.encode() + b'\0', OPENDIR)
        if not r or len(r) < 8: return
        dirp, err = struct.unpack_from('<II', r, 0)
        if err != 0: return
        try:
            seq = 1
            while seq < 100000:
                rr = self.req(E.hdr(READDIR) + struct.pack('<II', dirp, seq), READDIR)
                if rr is None or len(rr) < 36: break
                derr = struct.unpack_from('<I', rr, 8)[0]
                etype, mode, size = struct.unpack_from('<III', rr, 12)
                name = rr[36:].split(b'\0', 1)[0].decode('latin1', 'replace')
                if derr != 0 or not name: break
                if name not in ('.', '..'):
                    yield name, etype, mode, size
                seq += 1
        finally:
            self.req(E.hdr(CLOSEDIR) + struct.pack('<I', dirp), CLOSEDIR)

def walk(d, root, outdir, idx, force, counts):
    stack = [root]; seen = set()
    while stack:
        cur = stack.pop()
        if cur in seen: continue
        seen.add(cur)
        entries = list(d.listdir(cur)); counts['dirs'] += 1
        if counts['dirs'] % 25 == 0:
            log('dirs=%d files=%d bytes=%d  (at %s)' % (counts['dirs'], counts['files'], counts['bytes'], cur))
        for name, etype, mode, size in entries:
            full = (cur.rstrip('/') + '/' + name) if cur != '/' else '/' + name
            ifmt = mode & 0xF000
            if ifmt == 0x4000:                       # directory
                stack.append(full)
            elif ifmt == 0xA000:                     # symlink -> record target, don't follow
                tgt = d.readlink(full)
                idx.write('%s\tsymlink\t%#06o\t0\t-> %s\n' % (full, mode, tgt)); idx.flush()
                counts['links'] += 1
            else:                                    # regular / item-file -> pull
                local = os.path.join(outdir, 'tree', full.lstrip('/'))
                if os.path.exists(local) and os.path.getsize(local) > 0 and not force:
                    counts['skip'] += 1; continue
                os.makedirs(os.path.dirname(local), exist_ok=True)
                ok = d.get_file(full, local)
                if ok and os.path.exists(local):
                    b = open(local, 'rb').read()
                    idx.write('%s\t%s\t%#06o\t%d\t%s\n' % (
                        full, 'itemfile' if ifmt == 0xE000 else 'file', mode, len(b),
                        hashlib.sha256(b).hexdigest())); idx.flush()
                    counts['files'] += 1; counts['bytes'] += len(b)
                else:
                    idx.write('%s\tERROR\t%#06o\t%d\t(read failed)\n' % (full, mode, size)); idx.flush()
                    counts['err'] += 1

def server(port, outdir, root, force, done):
    d = Dump('127.0.0.1', port)
    log('bridge accepted'); time.sleep(2.0)
    if not d.hello(): log('HELLO failed (stale diag_socket_log? run `diag_socket_log -k`)'); done['ok'] = False; return
    log('HELLO ok; walking from %s' % root)
    os.makedirs(outdir, exist_ok=True)
    counts = dict(dirs=0, files=0, links=0, skip=0, err=0, bytes=0)
    with open(os.path.join(outdir, 'INDEX.tsv'), 'a') as idx:
        if idx.tell() == 0: idx.write('# efs_path\ttype\tmode\tsize\tsha256_or_target\n')
        walk(d, root, outdir, idx, force, counts)
    log('DONE dirs=%d files=%d links=%d skip=%d err=%d bytes=%d'
        % (counts['dirs'], counts['files'], counts['links'], counts['skip'], counts['err'], counts['bytes']))
    done['ok'] = True

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--outdir', default=os.path.abspath('./efs_dump'))
    ap.add_argument('--port', type=int, default=2505)
    ap.add_argument('--root', default='/')
    ap.add_argument('--force', action='store_true')
    a = ap.parse_args(); a.outdir = os.path.abspath(a.outdir)
    done = {}
    th = threading.Thread(target=server, args=(a.port, a.outdir, a.root, a.force, done), daemon=True)
    th.start(); time.sleep(1.5)
    subprocess.run(adb('shell', '/vendor/bin/diag_socket_log', '-k'), capture_output=True, timeout=15)  # clear stale bridge
    time.sleep(1)
    subprocess.run(adb('reverse', 'tcp:%d' % a.port, 'tcp:%d' % a.port), capture_output=True, timeout=15)
    br = subprocess.Popen(adb('shell', '/vendor/bin/diag_socket_log', '-a', '127.0.0.1', '-p', str(a.port), '-r', '3'),
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    th.join()
    try: br.terminate(); br.wait(timeout=3)
    except Exception: pass
    subprocess.run(adb('shell', '/vendor/bin/diag_socket_log', '-k'), capture_output=True, timeout=10)
    subprocess.run(adb('reverse', '--remove', 'tcp:%d' % a.port), capture_output=True, timeout=10)

if __name__ == '__main__':
    main()
