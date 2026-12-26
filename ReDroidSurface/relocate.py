from pathlib import Path
from hashlib import sha256
# Relocate data strings in side-by-side copies only. Never edit an app or the input files.
def relocate(s):
 return (s.replace(b"libndk_translation",b"libmao_translation")
          .replace(b"/arm64",b"/xhs64").replace(b"ld.config.arm64",b"ld.config.xhs64"))
root=Path('xhs-side')
manifest=Path(__file__).with_name('r14.sha')
for row in manifest.read_text().splitlines():
 expected,line=row.split('  ',1)
 src=Path('r14')/line
 dst=root/relocate(line.encode()).decode()
 assert dst.name!=src.name or 'xhs64' in dst.parts
 dst.parent.mkdir(parents=True,exist_ok=True)
 data=src.read_bytes()
 if sha256(data).hexdigest()!=expected:
  raise ValueError(f'Unexpected runtime version: {src}')
 out=relocate(data)
 assert len(out)==len(data)
 dst.write_bytes(out)
 dst.chmod(src.stat().st_mode & 0o777)
