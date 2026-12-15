"""Compile the recorded guest command, then link that exact object."""
import json
from pathlib import Path
import subprocess


def build_guest(source, build, sdk="/opt/wasi-sdk", target="wasm32", *,
                includes=(), flags=(), exports=("run",), link_flags=(), name="main"):
    source, build, sdk = (Path(path).resolve() for path in (source, build, sdk))
    build.mkdir(parents=True, exist_ok=True)
    compiler = sdk / "bin/clang"
    resource = subprocess.check_output([compiler, "-print-resource-dir"], text=True).strip()
    object_path, wasm = build / (name + ".o"), build / (name + ".wasm")
    command = [str(compiler), "--target=" + target,
               "--sysroot=" + str(sdk / "share/wasi-sysroot"), "-resource-dir=" + resource,
               *flags, *("-I" + str(Path(path).resolve()) for path in includes),
               "-c", str(source), "-o", str(object_path)]
    subprocess.run(command, cwd=build, check=True)
    (build / "guest_commands.json").write_text(json.dumps([
        {"directory": str(build), "file": str(source), "arguments": command}], indent=2) + "\n")
    subprocess.run([sdk / "bin/wasm-ld", "--no-entry", "--allow-undefined",
                    *("--export=" + field for field in exports), *link_flags,
                    object_path, "-o", wasm], cwd=build, check=True)
    return wasm
