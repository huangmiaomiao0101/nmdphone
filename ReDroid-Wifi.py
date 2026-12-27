"""Offline Wi-Fi validation. Only inventory --live-readonly can contact a running container."""

import argparse
import json
from pathlib import Path
import subprocess
import sys

from ReDroidWifi import status_code
from ReDroidWifi.inventory import WrongDevice, analyze, collect_readonly
from ReDroidWifi.plan import REQUIRED, gate_report
from ReDroidWifi.state_machine import check_state


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, allow_abbrev=False, **kwargs)

    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(4, "invalid arguments: " + message + "\n")


def options(argv):
    parser = Parser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    inv = actions.add_parser("inventory", help="report G0 (synthetic example by default)")
    source = inv.add_mutually_exclusive_group()
    source.add_argument("--fixture", help="local inventory JSON")
    source.add_argument("--live-readonly", action="store_true", help="read a running local Docker container")
    inv.add_argument("--container", help="target for --live-readonly (default nmdphone)")
    check = actions.add_parser("check-state", help="M0 JSONL on stdout, diagnostic JSON on stderr")
    source = check.add_mutually_exclusive_group(required=True)
    source.add_argument("--fixture", help="one JSON frame or an array in capture order")
    source.add_argument("--wifi", help="local dumpsys wifi text")
    check.add_argument("--connectivity", help="local dumpsys connectivity text")
    check.add_argument("--route", help="local ip route show table all text")
    check.add_argument("--adb-peer", help="expected ADB peer IP visible inside Android")
    check.add_argument("--device-id", default="nmdphone")
    check.add_argument("--boot-id", default="unknown")
    gates = actions.add_parser("gate-report", help="evaluate an evidence bundle up through a selected gate")
    gates.add_argument("--fixture", help="local gate evidence JSON")
    gates.add_argument("--through", choices=tuple(REQUIRED), default="G5")
    args = parser.parse_args(argv)
    if args.action == "inventory" and args.container is not None and not args.live_readonly:
        parser.error("--container requires --live-readonly")
    if args.action == "check-state":
        if args.fixture and (args.connectivity or args.route):
            parser.error("do not mix JSON and text inputs")
        if not args.fixture and not (args.wifi and args.connectivity and args.route):
            parser.error("supply all three text files or --fixture")
    return args


def read_text(filename):
    if str(filename).startswith(("\\\\", "//")):
        raise OSError("local files only")
    path = Path(filename).resolve()
    if (path.as_posix().startswith(("//", "/proc/", "/sys/", "/dev/"))
            or not path.is_file()):
        raise OSError("local files only")
    return path.read_text(encoding="utf-8-sig")


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("duplicate JSON field")
    return data


def load(filename):
    data = json.loads(read_text(filename), object_pairs_hook=_unique)
    if not isinstance(data, (dict, list)):
        raise ValueError("expected evidence object or array")
    return data


def emit(value, stream=sys.stdout):
    print(json.dumps(value, allow_nan=False, separators=(",", ":")), file=stream)


def main(argv=None):
    args = options(argv)
    try:
        data = load(args.fixture) if args.fixture is not None else None
        if args.action == "inventory":
            if args.live_readonly:
                data = collect_readonly(container="nmdphone" if args.container is None else args.container)
            result = analyze(data)
            result["source"] = "live-readonly" if args.live_readonly else (
                "fixture" if args.fixture else "offline-example")
            result["exit_code"] = status_code(result["status"])
            emit(result)
        elif args.action == "gate-report":
            result = gate_report(data, args.through)
            emit(result)
        else:
            if data is None:
                data = {k: read_text(getattr(args, k)) for k in ("wifi", "connectivity", "route")}
            result = check_state(data, boot_id=args.boot_id, device_id=args.device_id,
                                 adb_peer=args.adb_peer)
            for row in result.pop("records"):
                emit(row)
            emit(result, sys.stderr)
        return result["exit_code"]
    except (WrongDevice, OSError, subprocess.SubprocessError):
        print("precondition failed: input, output or target unavailable", file=sys.stderr)
        return 4
    except (ValueError, RecursionError):
        print("invalid evidence: check JSON, field types, IP and timestamps", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
