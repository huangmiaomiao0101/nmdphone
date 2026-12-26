"""Run inside Ubuntu. Compare ordinary AArch64 code with CASA on a local ReDroid."""
import argparse, io, subprocess, tarfile, os
parser=argparse.ArgumentParser()
parser.add_argument('container',nargs='?',default=os.getenv('NMD_CONTAINER','nmdphone'))
c=parser.parse_args().container
if not c.isascii() or not c.isalnum() or not c[0].islower(): parser.error('use an alphanumeric container name')
def docker(*args,**kw):
 return subprocess.run(['docker',*args],timeout=15,**kw)
if docker('exec',c,'getprop','ro.boot.maord',capture_output=True,check=True).stdout.strip()!=c.encode():
 raise SystemExit('Unexpected device')
# Minimal ELF64 PIE. Reserve a stack slot initialized to 0, compare to 0,
# store 42 on equality, then return the slot as the exit status.
import struct
for name,insn in [('basic',0xd503201f),('casa',0x88e07c41)]:
 code=struct.pack('<9I',0xd10043ff,0x910003e2,0xb900005f,0x52800000,0x52800541,insn,0xb9400040,0xd2800ba8,0xd4000001)
 p=struct.pack
 hdr=p('<16sHHIQQQIHHHHHH',b'\x7fELF\x02\x01\x01',3,183,1,512,64,768,0,64,56,4,64,6,5)
 def ph(t,flags,off,size):return p('<IIQQQQQQ',t,flags,off,off,off,size,size,8 if t!=1 else 4096)
 interp=b'/system/bin/linker64\0'
 dyn=b''.join(p('<QQ',*a) for a in [(4,400),(5,432),(6,448),(10,1),(11,24),(0,0)])
 b=hdr+ph(6,4,64,224)+ph(1,5,0,1152)+ph(3,4,560,len(interp))+ph(2,4,288,len(dyn))
 names=b'\0.dynamic\0.dynstr\0.dynsym\0.hash\0.shstrtab\0'

 b=b.ljust(288,b'\0')+dyn
 b=b.ljust(400,b'\0')+p('<IIII',1,1,0,0)
 b=b.ljust(512,b'\0')+code
 b=b.ljust(560,b'\0')+interp
 b=b.ljust(600,b'\0')+names
 b=b.ljust(832,b'\0')
 for n,t,o,s,l,e in [(b'.dynamic',6,288,len(dyn),2,16),(b'.dynstr',3,432,1,0,0),(b'.dynsym',11,448,24,2,24),(b'.hash',5,400,16,3,4),(b'.shstrtab',3,600,len(names),0,0)]:
  b+=p('<IIQQQQIIQQ',names.index(n),t,2,o,o,s,l,0,8,e)

 path='/data/local/tmp/probe-'+name
 stream=io.BytesIO()
 with tarfile.open(fileobj=stream,mode='w') as tar:
  f=tarfile.TarInfo('probe-'+name)
  f.mode=0o755
  f.size=len(b)
  tar.addfile(f,io.BytesIO(b))
 docker('cp','-',c+':/data/local/tmp/',input=stream.getvalue(),check=True)
 runner='/system/bin/ndk_translation_program_runner_binfmt_misc_arm64'
 rc=docker('exec',c,'timeout','5',runner,path,path).returncode
 expected=0 if name=='basic' else 42
 print(c,name,'exit',rc,'expected',expected)
 if rc!=expected:
  raise SystemExit('Probe failed. Check logcat for SIGILL or loader errors.')
