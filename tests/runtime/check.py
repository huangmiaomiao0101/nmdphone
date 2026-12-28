"""Offline acceptance for the runtime modules and Health Binder adapter."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
C_SUITES = (
    ("health", "health", ("health/health.c",)),
    ("bridge", "pages", ("bridge/pages.c",)),
    # test_route.c includes the real private hooks with offline platform stubs.
    ("route", "route", ("bridge/pages.c",)),
    # test_health_mock.c includes the service to check the private Binder ABI.
    ("health_mock", "health_mock", ("health/health.c", "bridge/pages.c")),
)
FLAGS = ["-std=gnu11", "-Wall", "-Wextra", "-Werror"]


def run(command, **kwargs):
    result = subprocess.run(command, cwd=ROOT, capture_output=True, timeout=90, **kwargs)
    if result.returncode or result.stderr:
        message = result.stdout + result.stderr
        # wsl.exe startup errors are UTF-16LE, unlike diagnostics from gcc.
        encoding = "utf-16-le" if command[0] == "wsl.exe" and b"\x00" in message else "utf-8"
        raise RuntimeError(f"{command[0]} (exit {result.returncode}): " +
                           message.decode(encoding, errors="replace").strip())
    return result.stdout.decode("utf-8").strip()


def check_c():
    gcc = shutil.which("gcc")
    prefix = []
    if not gcc:
        if os.name != "nt" or not shutil.which("wsl.exe"):
            raise RuntimeError("GCC required locally or in WSL Ubuntu")
        prefix = ["wsl.exe", "-d", "Ubuntu", "--exec"]
        gcc = "gcc"
    total = 0
    with tempfile.TemporaryDirectory(dir=HERE, prefix=".runtime-") as tmp:
        relative = Path(tmp).relative_to(ROOT).as_posix()
        env = dict(os.environ, TMP=tmp, TEMP=tmp, TMPDIR=tmp)
        if prefix:
            prefix.extend(["env", "TMPDIR=" + relative])
        print(run(prefix + [gcc, "--version"], env=env).splitlines()[0], flush=True)
        for module, unit, sources in C_SUITES:
            exe = relative + "/" + unit + (".exe" if os.name == "nt" and not prefix else "")
            command = [gcc, *FLAGS, "-IReDroidSurface", "-IReDroidSurface/health",
                       "-IReDroidSurface/bridge", *("ReDroidSurface/" + s for s in sources),
                       f"tests/runtime/test_{unit}.c", "-o", exe]
            run(prefix + command, env=env)
            output = run(prefix + [exe], env=env)
            tests = output.splitlines()
            if not tests or not all(re.fullmatch(r"ok [a-z0-9_]+", line) for line in tests):
                raise RuntimeError(f"{module}: no tests or invalid output: {output!r}")
            total += len(tests)
            print(f"{module}: {len(tests)} tests OK", flush=True)
        # Compile the unmocked Android sources too. No device or Android libraries needed.
        if prefix or sys.platform.startswith("linux"):
            run(prefix + [gcc, *FLAGS, "-D__ANDROID__", "-ffreestanding", "-fPIC", "-nostdlib", "-c",
                          "ReDroidSurface/route.c", "-o", relative + "/route.o"], env=env)
            run(prefix + [gcc, *FLAGS, "-D__ANDROID__", "-fPIE", "-nostdlib", "-c",
                          "ReDroidSurface/health_mock.c", "-o", relative + "/health_mock.o"], env=env)
    if not total:
        raise RuntimeError("no C tests")
    return total


def main():
    suite = unittest.defaultTestLoader.discover(str(HERE), pattern="test_*.py")
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if not result.testsRun or result.skipped or not result.wasSuccessful():
        raise RuntimeError("Python tests failed, absent or skipped")
    c_count = check_c()
    print(f"PASS: {c_count} C + {result.testsRun} Python")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
