"""Add the legacy local mutex name to the Android 16 guest linker's static symbols.

No change to loaded segments, dynamic symbols, bindings, or mutex implementation.
This build only. Refuse a different layout or any static symbol index consumers.
"""
from hashlib import sha256
from pathlib import Path
import struct
import sys


def build(src):
    if sha256(src).hexdigest() != "29c98141e26f44f81ce6830046e6677193df327040dd5671f60b3a151c303bfc":
        raise ValueError("Unrecognized Android 16 guest linker")
    ph, sh = struct.unpack_from("<QQ", src, 32)
    ps, pn, ss, sn = struct.unpack_from("<HHHH", src, 54)
    sections = [struct.unpack_from("<IIQQQQIIQQ", src, sh+i*ss) for i in range(sn)]
    idx, = (i for i, s in enumerate(sections) if s[1] == 2)
    sym = sections[idx]
    names = sections[sym[6]]
    if sym[9] != 24 or names[1] != 3 or (sym[2] | names[2]) & 2 or any(s[6] == idx for s in sections):
        raise ValueError("Unsupported static symbol table")
    strings = src[names[4]:names[4]+names[5]]
    table = src[sym[4]:sym[4]+sym[5]]
    name = b"__dl__ZL10g_dl_mutex\0"
    matches = [i for i in range(0, len(table), 24)
               if strings.startswith(b"__dl_g_dl_mutex\0", struct.unpack_from("<I", table, i)[0])]
    pos, = matches
    if table[pos+4] != 1 or pos >= sym[7]*24 or name in strings:
        raise ValueError("Expected a single local object")
    alias = struct.pack("<I", len(strings)) + table[pos+4:pos+24]
    boundary = sym[7]*24
    updated = table[:boundary] + alias + table[boundary:]
    # Keep section headers at their original file offsets. The new tables are
    # appended outside PT_LOAD and the old table data remains untouched.
    output = bytearray(src)
    output.extend(bytes(-len(output) % 8))
    for index, data in [(idx, updated), (sym[6], strings + name)]:
        struct.pack_into("<QQ", output, sh + index*ss + 24, len(output), len(data))
        output.extend(data)
    struct.pack_into("<I", output, sh+idx*ss+44, sym[7]+1)
    for i in range(pn):
        _, _, off, _, _, size = struct.unpack_from("<IIQQQQ", src, ph+i*ps)
        if output[off:off+size] != src[off:off+size]:
            raise ValueError("Program segment changed")
    return output


if __name__ == "__main__":
    result = build(Path(sys.argv[1]).read_bytes())
    with Path(sys.argv[2]).open("xb") as target:
        target.write(result)
    print(sha256(result).hexdigest())
