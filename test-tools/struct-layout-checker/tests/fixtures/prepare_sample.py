"""Build a host and a linked Wasm guest and capture their exact compile commands."""
import argparse
from pathlib import Path
import shutil
import subprocess
import sys

if __package__:
    from .build_guest import build_guest
else:
    from build_guest import build_guest

TOOL = Path(__file__).resolve().parents[2]
SAMPLE = TOOL.parents[1] / "samples/wasm-host-struct-consistent"
BUILD = TOOL / "build/sample"


def run(*args):
    subprocess.run([str(a) for a in args], cwd=BUILD, check=True)


def prepare(short_enums=False, sdk="/opt/wasi-sdk"):
    cc = shutil.which("clang-21") or shutil.which("clang")
    if not cc:
        raise ValueError("Clang required")
    BUILD.mkdir(parents=True, exist_ok=True)
    profile = TOOL / "profiles/sample.json"
    wasm = BUILD / "main.wasm"
    run("cmake", "-S", SAMPLE, "-B", BUILD, "-DCMAKE_C_COMPILER=" + cc,
        "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON", "-DWAMR_BUILD_SIMD=0",
        "-DWAMR_CHECK_STRUCT_LAYOUT=ON", "-DWAMR_API_PROFILE=" + str(profile),
        "-DWAMR_API_WASM=" + str(wasm), "-DWAMR_API_DEPENDS=struct_check",
        "-DWAMR_SAMPLE_SHORT_ENUMS=" + ("ON" if short_enums else "OFF"))
    run("cmake", "--build", BUILD, "--target", "struct_check", "--parallel", 4)
    source = SAMPLE / "wasm-app/main.c"
    build_guest(source, BUILD, sdk, flags=("-O2",), includes=(SAMPLE / "shared",),
                exports=("run", "__heap_base", "__data_end"),
                link_flags=("-z", "stack-size=4096", "--initial-memory=65536"))
    run(sys.executable, TOOL / "main.py", "capture", "--profile", profile, "--wasm", wasm)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--short-enums", action="store_true")
    parser.add_argument("--wasi-sdk", default="/opt/wasi-sdk")
    args = parser.parse_args()
    prepare(args.short_enums, args.wasi_sdk)
