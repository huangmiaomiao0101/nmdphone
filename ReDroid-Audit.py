"""M0 JSONL v1 audit. All subcommands default to static, local input."""

import argparse
import sys

from ReDroidAudit import collector, diff, schema, tracefs_parser


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, allow_abbrev=False, **kwargs)

    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(4, f"{self.prog}: {message}\n")


def options(argv):
    parser = Parser(description=__doc__)
    commands = parser.add_subparsers(dest="operation", required=True)
    collect = commands.add_parser("collect", help="read an offline fixture or an existing Linux target")
    mode = collect.add_mutually_exclusive_group(required=True)
    mode.add_argument("--fixture", metavar="DIR", help="snapshot.json, cgroup/, proc/, optional instances/")
    mode.add_argument("--live", action="store_true", help="only in Linux, never starts any services")
    collect.add_argument("--init-pid", type=int, help="existing nmdphone init PID, required with --live")
    collect.add_argument("--device-id", help="expected Android boot marker for --live")
    trace = commands.add_parser("parse-trace", help="decode a static nmdprobe export")
    trace.add_argument("export", help="export root or its instances/nmdprobe directory")
    trace.add_argument("--device-id", default="nmdphone")
    trace.add_argument("--boot-id", required=True, help="boot ID recorded at export")
    trace.add_argument("--captured-at", help="RFC3339 UTC timestamp of export")
    for command in (collect, trace):
        command.add_argument("--run-id", help="UUID, generated if omitted")
        command.add_argument("-o", "--output", help="new JSONL file (default stdout)")
    compare = commands.add_parser("diff", help="compare two runs and produce a Markdown summary")
    compare.add_argument("baseline")
    compare.add_argument("candidate")
    compare.add_argument("-o", "--output", "--report", help="new Markdown file (default stdout)")
    validate = commands.add_parser("validate", help="check schema, evidence and exit status")
    validate.add_argument("input")
    return parser.parse_args(argv)


def main(argv=None):
    args = options(argv)
    try:
        if args.operation == "diff":
            report = diff.inspect_files(args.baseline, args.candidate)
            schema.write_bytes(args.output, report.markdown().encode("utf-8"))
            return report.code
        if args.operation == "validate":
            report = diff.inspect_files(args.input)
            print(f"rows={sum(report.after.values())} exit={report.code}")
            for code, message in report.findings:
                print(f"[{code}] {message}", file=sys.stderr)
            return report.code
        if args.operation == "collect":
            rows = collector.collect(args.fixture, live=args.live, init_pid=args.init_pid, device_id=args.device_id,
                                     run_id=args.run_id)
        else:
            run = schema.Run(args.device_id, args.boot_id, args.run_id, args.captured_at)
            tracefs_parser.parse_trace(args.export, run)
            rows = run.rows
        schema.write_jsonl(args.output, rows)
        return diff.assess(rows).code
    except schema.ContractError as exc:
        print(f"contract error: {exc}", file=sys.stderr)
        return 3
    except schema.PrerequisiteError as exc:
        print(f"precondition: {exc}", file=sys.stderr)
        return 4
    except FileExistsError:
        print("output already exists", file=sys.stderr)
        return 4
    except OSError:
        print("input or output unavailable", file=sys.stderr)
        return 4


if __name__ == "__main__":
    sys.exit(main())
