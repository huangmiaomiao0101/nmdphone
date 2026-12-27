"""Offline Cuttlefish supplicant checks. Emit M0 v1 JSONL without loading the ELF."""

import argparse
import json
from pathlib import Path
import re
import shlex
import struct
import sys
from xml.etree import ElementTree as ET

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ReDroidAudit import schema
from ReDroidWifi import worst_exit


PACKAGE = "android.hardware.wifi.supplicant"
INSTANCE = "ISupplicant/default"
LINKER = "/system/bin/linker64"
SONAME = re.compile(r"[A-Za-z0-9_+.-]+\.so(?:\.\d+)*")
ELF = struct.Struct("<16sHHIQQQIHHHHHH")
PHDR = struct.Struct("<IIQQQQQQ")
DYN = struct.Struct("<qQ")


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def parse_elf(data):
    """Resolve DT_STRTAB as a virtual address, including in stripped PIE files."""
    require(len(data) >= ELF.size, "TRUNCATED_ELF")
    ident, kind, machine, version, _, phoff, _, _, ehsize, entsize, count, *_ = ELF.unpack_from(data)
    require(ident[:7] == b"\x7fELF\x02\x01\x01" and version == 1 and kind in (2, 3),
            "EXPECTED_ELF64_LITTLE_ENDIAN_EXEC_OR_DYN")
    require(ehsize == ELF.size and entsize == PHDR.size and 0 < count < 0xffff
            and ELF.size <= phoff <= len(data) - count * entsize, "INVALID_PROGRAM_HEADERS")
    segments = {}
    for i in range(count):
        tag, _, off, addr, _, size, memsz, _ = PHDR.unpack_from(data, phoff + i * entsize)
        if tag in (1, 2, 3):  # PT_LOAD, PT_DYNAMIC, PT_INTERP
            require(off + size <= len(data) and size <= memsz and addr + memsz <= 1 << 64,
                    "INVALID_SEGMENT_BOUNDS")
            segments.setdefault(tag, []).append((off, addr, size))

    def single(tag, name):
        entries = segments.get(tag, [])
        require(len(entries) == 1, "EXPECTED_ONE_" + name)
        return entries[0]

    def mapped(address, size):
        offsets = [off + address - base for off, base, length in segments.get(1, [])
                   if base <= address and address + size <= base + length]
        require(len(offsets) == 1, "INVALID_PT_LOAD_MAPPING")
        return offsets[0]

    pos, _, length = single(3, "PT_INTERP")
    raw = data[pos:pos + length]
    require(2 <= length <= 4096 and raw.endswith(b"\0") and b"\0" not in raw[:-1]
            and raw[:-1].isascii() and raw[:-1].decode().isprintable(), "INVALID_PT_INTERP")
    interpreter = raw[:-1].decode("ascii")
    pos, address, length = single(2, "PT_DYNAMIC")
    require(0 < length <= 1024 * 1024 and length % DYN.size == 0
            and mapped(address, length) == pos, "INVALID_PT_DYNAMIC")
    tags, indices = {}, []
    for cursor in range(pos, pos + length, DYN.size):
        tag, value = DYN.unpack_from(data, cursor)
        if tag == 0:  # DT_NULL
            break
        if tag == 1:  # DT_NEEDED
            indices.append(value)
        if tag in (5, 10):  # DT_STRTAB, DT_STRSZ
            require(tag not in tags, "DUPLICATE_DYNAMIC_TAG")
            tags[tag] = value
    else:
        raise ValueError("MISSING_DT_NULL")
    require(5 in tags and tags.get(10, 0) > 0 and indices, "MISSING_STRTAB_OR_DT_NEEDED")
    start = mapped(tags[5], tags[10])
    end = start + tags[10]
    needed = []
    for index in indices:
        p = start + index
        require(p < end, "DT_NEEDED_OUT_OF_RANGE")
        nul = data.find(b"\0", p, min(end, p + 256))
        require(nul > p and data[p:nul].isascii(), "INVALID_DT_NEEDED_STRING")
        name = data[p:nul].decode("ascii")
        require(SONAME.fullmatch(name), "INVALID_SONAME")
        needed.append(name)
    return machine, interpreter, needed


def parse_libraries(text):
    names = {line.strip() for line in text.splitlines()
             if line.strip() and not line.lstrip().startswith("#")}
    require(names and all(SONAME.fullmatch(name) for name in names), "INVALID_SYSTEM_LIBS")
    return names


def parse_manifest(text):
    require("<!DOCTYPE" not in text, "UNSUPPORTED_DOCTYPE")
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        raise ValueError("INVALID_XML") from None
    if root.tag != "manifest" or root.get("type") != "device":
        return False
    matches = [hal for hal in root.findall("hal")
               if hal.get("format") == "aidl" and (hal.findtext("name") or "").strip() == PACKAGE]
    if len(matches) != 1:
        return False
    hal = matches[0]
    versions = hal.findall("version")
    require(len(hal.findall("name")) == 1 and len(versions) <= 1, "AMBIGUOUS_AIDL_DECLARATION")
    version = (hal.findtext("version", "1") or "").strip()
    require(re.fullmatch(r"[1-9][0-9]{0,8}", version), "INVALID_AIDL_VERSION")
    if (any((fq.text or "").strip() == INSTANCE for fq in hal.findall("fqname"))
            or any((iface.findtext("name") or "").strip() == "ISupplicant"
                   and any((inst.text or "").strip() == "default" for inst in iface.findall("instance"))
                   for iface in hal.findall("interface"))):
        return {"interface": PACKAGE + "." + INSTANCE, "version": int(version)}
    return False


def rc_lines(text):
    """Tokenize the extracted service fragment, including Android line continuations."""
    pending = ""
    continued = False
    for number, line in enumerate(text.splitlines(), 1):
        if not continued and line.lstrip().startswith("#"):
            continue
        pending += line.lstrip()
        continued = pending.endswith("\\")
        if continued:
            pending = pending[:-1]
            continue
        lexer = shlex.shlex(pending, posix=True)
        lexer.whitespace_split = True
        lexer.quotes = '"'
        try:
            words = list(lexer)
        except ValueError:
            raise ValueError(f"INVALID_RC_QUOTING_LINE_{number}") from None
        if words:
            yield number, words
        pending = ""
    require(not continued, "DANGLING_RC_CONTINUATION")


def parse_rc(text):
    """Accept the Cuttlefish service subset only. Never import other init actions."""
    require("\0" not in text, "INVALID_RC_NUL")
    lines = iter(rc_lines(text))
    _, service = next(lines, (None, []))
    require(len(service) >= 3 and service[:2] == ["service", "wpa_supplicant"],
            "EXPECTED_SUPPLICANT_SERVICE")
    require(service[2] in ("/vendor/bin/hw/wpa_supplicant",
                           "/apex/com.google.cf.wifi/bin/hw/wpa_supplicant"),
            "UNEXPECTED_SERVICE_EXECUTABLE")
    options = {}
    for number, (key, *args) in lines:
        valid = False
        if key in ("disabled", "oneshot"):
            valid = not args
        elif key in ("user", "group", "class"):
            valid = (bool(args) and (key != "user" or len(args) == 1)
                     and all(re.fullmatch(r"[A-Za-z0-9_.-]+", a) for a in args))
        elif key == "capabilities":
            valid = bool(args) and all(re.fullmatch(r"[A-Z][A-Z0-9_]*", a) for a in args)
        elif key == "seclabel":
            valid = len(args) == 1 and re.fullmatch(r"u:r:[A-Za-z0-9_]+:s0", args[0])
        elif key == "interface":
            valid = args == ["aidl", PACKAGE + "." + INSTANCE]
        elif key == "socket":
            valid = (len(args) == 5 and args[:2] == ["wpa_wlan0", "dgram"]
                     and re.fullmatch(r"0?[0-7]{3}", args[2])
                     and all(re.fullmatch(r"[A-Za-z0-9_]+", a) for a in args[3:]))
        require(valid and key not in options, f"INVALID_OR_DUPLICATE_RC_OPTION_LINE_{number}")
        options[key] = args
    require("interface" in options, "MISSING_AIDL_INTERFACE")
    return {"service": service[1], "executable": service[2], "interface": options["interface"][1],
            "user": options.get("user"), "group": options.get("group")}


def read_file(path, limit, root=None):
    path = schema.local_path(path)
    if (root is not None and not path.is_relative_to(root)) or not path.is_file():
        raise schema.PrerequisiteError("missing or non-local input")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    require(len(data) <= limit, "INPUT_TOO_LARGE")
    return data


def verify(bundle, system_libs, *, captured=None):
    run = schema.Run("cuttlefish-x86_64", "offline")
    codes = []

    def emit(key, value, error=None, code=1):
        run.emit("capability", "supplicant_bundle", "wpa_supplicant", key, value,
                 status="FAIL" if error else "PASS", reason=error)
        codes.append(code if error else 0)

    root = schema.local_path(bundle)

    def check(key, path, parser, *, binary=False, parent=root):
        try:
            data = read_file(path, (64 if binary else 1) << 20, parent)
            result = parser(data if binary else data.decode("utf-8-sig"))
            if captured is not None and parent is not None:
                # G2 publishes only these parsed bytes after checking the whole verdict.
                captured[path.name] = data
            return result
        except (OSError, schema.PrerequisiteError):
            emit(key, None, "INPUT_UNAVAILABLE", 4)
        except UnicodeError:
            emit(key, None, "INVALID_UTF8", 3)
        except ValueError as exc:
            emit(key, None, str(exc), 3)
        return None

    elf = check("supplicant.elf", root / "wpa_supplicant", parse_elf, binary=True)
    libs = check("supplicant.system_libs", system_libs, parse_libraries, parent=None)
    if elf:
        machine, interp, needed = elf
        emit("supplicant.e_machine", machine, None if machine == 62 else "EXPECTED_X86_64")
        emit("supplicant.pt_interp", interp, None if interp == LINKER else "EXPECTED_LINKER64")
        emit("supplicant.dt_needed", needed)
        if libs:
            missing = sorted(set(needed) - libs)
            emit("supplicant.missing_libs", missing, "MISSING_DEPENDENCIES" if missing else None)
    if libs:
        emit("supplicant.system_libs", len(libs))
    manifest = check("supplicant.vintf", root / "manifest.xml", parse_manifest)
    if manifest is not None:
        emit("supplicant.vintf", manifest, None if manifest else "MISSING_AIDL_SUPPLICANT_DEFAULT")
    service = check("supplicant.init_rc", root / "init.rc", parse_rc)
    if service:
        emit("supplicant.init_rc", service)
    return run.rows, worst_exit(codes)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(4, message + "\n")


def main(argv=None):
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("bundle", help="directory with wpa_supplicant, manifest.xml and init.rc")
    parser.add_argument("--system-libs", required=True, help="target library inventory, one SONAME per line")
    args = parser.parse_args(argv)
    try:
        rows, code = verify(args.bundle, args.system_libs)
        schema.write_jsonl(None, rows)
        print(json.dumps({"exit_code": code, "failed": [r["key"] for r in rows if r["status"] == "FAIL"]}),
              file=sys.stderr)
        return code
    except (schema.PrerequisiteError, OSError):
        print("Local input or output unavailable", file=sys.stderr)
        return 4


if __name__ == "__main__":
    sys.exit(main())
