"""Build test guests and run the checker as an external command."""
import json
from pathlib import Path
import subprocess
import sys

from utils.paths import TOOL_DIR


def build_guest(source, build, target, *flags):
    sdk = Path("/opt/wasi-sdk")
    compiler = sdk / "bin/clang"
    resource = subprocess.check_output([compiler, "-print-resource-dir"], text=True).strip()
    command = [str(compiler), "--target=" + target,
               "--sysroot=" + str(sdk / "share/wasi-sysroot"), "-resource-dir=" + resource,
               *flags, "-c", str(source), "-o", "guest.o"]
    subprocess.run(command, cwd=build, check=True)
    (build / "guest_commands.json").write_text(json.dumps([
        {"directory": str(build), "file": str(source), "arguments": command}]))
    subprocess.run([sdk / "bin/wasm-ld", "--no-entry", "--allow-undefined",
                    "--export=run", "guest.o", "-o", "main.wasm"], cwd=build, check=True)


def invoke(build, command="check", *, native_db=None, guest_db=None):
    args = [sys.executable, TOOL_DIR / "main.py", command, "--format", "json"]
    if command == "check":
        args += ["--wasm", "main.wasm"]
    if native_db:
        args += ["--native-db", native_db]
    if guest_db:
        args += ["--guest-db", guest_db]
    proc = subprocess.run(args, cwd=build, capture_output=True, text=True)
    assert proc.stdout, proc.stderr
    result = json.loads(proc.stdout)
    assert result["exit_code"] == proc.returncode
    return result
