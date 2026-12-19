#!/usr/bin/env python3
# EFS2-over-diag client (protocol from s25-ultra-tweaks efstool.c). Server mode.
# Commands: stat/get (read); wtest/put/rm (write) -- writes are explicit.
# Usage: efs2_tool.py <host> <port> <cmd> [args]
#   stat <efs> | get <efs> <local> | put <local> <efs> | rm <efs> | wtest <efs_scratch>
import sys, socket, struct

F=0x4B; FS=0x13
HELLO,OPEN,CLOSE,READ,WRITE,UNLINK,STAT,SYNC,SYNCST=0,2,3,4,5,8,15,48,49
CHUNK=1024
OFLAG_W=0o1101

def crc16(b):
    c=0xFFFF
    for x in b:
        c^=x
        for _ in range(8): c=(c>>1)^0x8408 if c&1 else c>>1
    return c^0xFFFF
def frame(pkt):
    d=pkt+struct.pack('<H',crc16(pkt)); o=bytearray()
    for x in d:
        if x in (0x7d,0x7e): o+=bytes([0x7d,x^0x20])
        else: o.append(x)
    o.append(0x7e); return bytes(o)
def hdr(cmd): return bytes([F,FS,cmd&0xff,(cmd>>8)&0xff])

class Diag:
    def __init__(s,host,port):
        ls=socket.socket(socket.AF_INET,socket.SOCK_STREAM)
        ls.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
        ls.bind((host,port)); ls.listen(1); ls.settimeout(25)
        sys.stderr.write("listening %s:%d...\n"%(host,port)); sys.stderr.flush()
        s.c,_=ls.accept(); ls.close(); s.buf=bytearray(); s.seq=1
    def _frames(s):
        while True:
            i=s.buf.find(0x7e)
            if i<0: return
            seg=bytes(s.buf[:i]); del s.buf[:i+1]
            if not seg: continue
            u=bytearray(); k=0
            while k<len(seg):
                if seg[k]==0x7d and k+1<len(seg): u.append(seg[k+1]^0x20); k+=2
                else: u.append(seg[k]); k+=1
            if len(u)>=3 and crc16(bytes(u[:-2]))==(u[-2]|(u[-1]<<8)): yield bytes(u[:-2])
    def req(s,pkt,cmd):
        s.c.sendall(frame(pkt)); s.c.settimeout(8)
        while True:
            for p in s._frames():
                if len(p)>=4 and p[0]==F and p[1]==FS and (p[2]|(p[3]<<8))==cmd: return p[4:]
            try: ch=s.c.recv(65536)
            except socket.timeout: return None
            if not ch: return None
            s.buf+=ch
    def hello(s):
        b=hdr(HELLO)+b''.join(struct.pack('<I',0x100000) for _ in range(6))+struct.pack('<IIII',1,1,1,0xFFFFFFFF)
        r=s.req(b,HELLO); return r is not None and len(r)>=28 and struct.unpack_from('<I',r,24)[0]==1
    def stat(s,path):
        r=s.req(hdr(STAT)+path.encode()+b'\0',STAT)
        if r is None or len(r)<12: return None
        return dict(result=struct.unpack_from('<I',r,0)[0],mode=struct.unpack_from('<I',r,4)[0],size=struct.unpack_from('<I',r,8)[0])
    def get_file(s,path,out):
        st=s.stat(path)
        if not st or st['result']!=0: print("stat fail",st); return False
        r=s.req(hdr(OPEN)+struct.pack('<II',0,0)+path.encode()+b'\0',OPEN)
        fd=struct.unpack_from('<I',r,0)[0]; err=struct.unpack_from('<I',r,4)[0]
        if err: print("open err",err); return False
        data=bytearray(); off=0
        while True:
            rr=s.req(hdr(READ)+struct.pack('<III',fd,CHUNK,off),READ)
            got=struct.unpack_from('<I',rr,8)[0]; rerr=struct.unpack_from('<I',rr,12)[0]
            if rerr: print("read err",rerr); break
            data+=rr[16:16+got]; off+=got
            if got<CHUNK: break
        s.req(hdr(CLOSE)+struct.pack('<I',fd),CLOSE)
        open(out,'wb').write(data); print("GET %s -> %s (%d bytes)"%(path,out,len(data))); return True
    def put_file(s,data,path):
        st=s.stat(path); perm=(st['mode']&0o777) if (st and st['result']==0) else 0o777
        r=s.req(hdr(OPEN)+struct.pack('<II',OFLAG_W,perm)+path.encode()+b'\0',OPEN)
        if r is None or len(r)<8: print("open(w) short"); return False
        fd=struct.unpack_from('<I',r,0)[0]; err=struct.unpack_from('<I',r,4)[0]
        if err: print("open(w) err",err); return False
        off=0
        while off<len(data):
            chunk=data[off:off+CHUNK]
            rr=s.req(hdr(WRITE)+struct.pack('<II',fd,off)+chunk,WRITE)
            if rr is None or len(rr)<16: print("write short @",off); return False
            wrote=struct.unpack_from('<I',rr,8)[0]; werr=struct.unpack_from('<I',rr,12)[0]
            if werr or wrote!=len(chunk): print("write fail @",off,"err",werr,"wrote",wrote); return False
            off+=len(chunk)
        s.req(hdr(CLOSE)+struct.pack('<I',fd),CLOSE)
        s.sync(); print("PUT %s (%d bytes)"%(path,len(data))); return True
    def unlink(s,path):
        r=s.req(hdr(UNLINK)+path.encode()+b'\0',UNLINK)
        res=struct.unpack_from('<I',r,0)[0] if r and len(r)>=4 else -1
        print("UNLINK %s -> result=%d"%(path,res)); return res
    def sync(s):
        s.seq+=1; r=s.req(hdr(SYNC)+struct.pack('<H',s.seq)+b'/\0',SYNC)
        if r is None or len(r)<10 or struct.unpack_from('<I',r,6)[0]!=0: print("  sync init?"); return
        token=struct.unpack_from('<I',r,2)[0]
        import time
        for _ in range(30):
            time.sleep(0.2); s.seq+=1
            q=s.req(hdr(SYNCST)+struct.pack('<H',s.seq)+struct.pack('<I',token)+b'/\0',SYNCST)
            if q is None: continue
            if len(q)==7: st=q[2]; serr=struct.unpack_from('<I',q,3)[0]
            elif len(q)>=11: st=q[6]; serr=struct.unpack_from('<I',q,7)[0]
            else: continue
            if serr!=0: print("  sync err",serr); return False
            if st==1: print("  sync ok (flushed to flash)"); return True
        print("  sync (no confirm)"); return False

def main():
    host,port,cmd=sys.argv[1],int(sys.argv[2]),sys.argv[3]
    d=Diag(host,port)
    if not d.hello(): print("HELLO failed"); return
    print("HELLO ok")
    if cmd=='stat': print(d.stat(sys.argv[4]))
    elif cmd=='get': d.get_file(sys.argv[4],sys.argv[5])
    elif cmd=='put': d.put_file(open(sys.argv[4],'rb').read(),sys.argv[5])
    elif cmd=='rm': d.unlink(sys.argv[4])
    elif cmd=='install':   # install <local> <efs>  : write + readback-verify (no reboot)
        local,efs=sys.argv[4],sys.argv[5]
        want=open(local,'rb').read()
        print("--- writing %d bytes to %s"%(len(want),efs))
        if not d.put_file(want,efs): print("INSTALL: write failed"); return
        import os
        tmp=(os.path.dirname(sys.argv[0]) or '.')+'/_install_readback.bin'
        d.get_file(efs,tmp)
        got=open(tmp,'rb').read()
        print("INSTALL readback byte-exact:", got==want, "(%d vs %d)"%(len(got),len(want)))
        print("INSTALL RESULT:", "PASS" if got==want else "FAIL")
    elif cmd=='wtest':
        p=sys.argv[4]; payload=b'EFS2_WTEST_'+bytes(range(32))*4   # 139 bytes dummy
        print("--- write dummy to scratch path",p)
        if not d.put_file(payload,p): print("WTEST: write failed"); return
        import os
        tmp=os.path.join(os.path.dirname(sys.argv[0]) or '.', '_wtest_readback.bin')
        d.get_file(p,tmp)
        rb=open(tmp,'rb').read()
        print("WTEST readback matches:", rb==payload, "(%d vs %d bytes)"%(len(rb),len(payload)))
        d.unlink(p)
        st=d.stat(p)
        print("WTEST after unlink, stat result:", st['result'] if st else None, "(nonzero/none = gone)")
        print("WTEST OVERALL:", "PASS" if rb==payload and (not st or st['result']!=0) else "CHECK")

if __name__=='__main__': main()
