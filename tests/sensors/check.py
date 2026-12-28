"""Offline GCC acceptance for the Sensors HAL core and Binder/FMQ adapter."""

from pathlib import Path
import os
import re
import shutil
import subprocess
import sys
import tempfile


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def main() -> int:
    gcc = shutil.which("gcc")
    if not gcc and os.name == "nt" and shutil.which("wsl.exe"):
        return subprocess.call(
            ["wsl.exe", "-d", "Ubuntu", "--cd", str(ROOT), "--",
             "python3", "-B", "tests/sensors/check.py"], cwd=ROOT
        )
    if not gcc:
        sys.exit("GCC is required. No tests ran.")

    with tempfile.TemporaryDirectory(prefix=".build-", dir=HERE) as tmp:
        env = dict(os.environ, TMPDIR=tmp, TEMP=tmp, TMP=tmp)
        flags = ["-std=gnu11", "-Wall", "-Wextra", "-Werror", "-O2",
                 "-IReDroidSurface/sensors"]
        sources = ["ReDroidSurface/sensors/sensors_core.c",
                   "ReDroidSurface/sensors/sensors_fmq.c"]
        print("gcc", *flags, flush=True)
        if sys.platform == "linux":
            # Also assemble the Bionic entry point excluded from the host stub.
            subprocess.run([gcc, *flags, "-fPIE", "-fno-stack-protector",
                            "-U_FORTIFY_SOURCE", "-fno-builtin", "-c",
                            "ReDroidSurface/sensors_mock.c", "-o", str(Path(tmp) / "mock.o")],
                           cwd=ROOT, env=env, check=True, timeout=90)
        seen = set()
        # test_mock_wire.c includes sensors_mock.c to reach its static entry points.
        for suite, extra in (("sensors", []),
                             ("mock_wire", ["-DSENSORS_MOCK_HOST_TEST", "-pthread"])):
            binary = Path(tmp) / (suite + (".exe" if os.name == "nt" else ""))
            subprocess.run([gcc, *flags, *extra, *sources, f"tests/sensors/test_{suite}.c",
                            "-o", str(binary.relative_to(ROOT))],
                           cwd=ROOT, env=env, check=True, timeout=90)
            run = subprocess.run([str(binary)], cwd=tmp, env=env, text=True,
                                 stdout=subprocess.PIPE, timeout=30)
            print(run.stdout, end="", flush=True)
            run.check_returncode()
            cases = re.findall(r"^ok (\w+)$", run.stdout, re.MULTILINE)
            if (not cases or seen.intersection(cases) or len(set(cases)) != len(cases) or
                    run.stdout.splitlines()[-1] != f"PASS {len(cases)}"):
                sys.exit("Missing, duplicate, or inconsistent test results.")
            seen.update(cases)
        print(f"PASS {len(seen)} total")
    return 0


if __name__ == "__main__":
    sys.exit(main())
