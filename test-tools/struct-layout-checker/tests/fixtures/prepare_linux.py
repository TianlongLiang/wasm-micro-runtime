"""Build the pinned Linux configuration and its independent linked guest."""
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
ROOT = TOOL.parents[1]
BUILD = TOOL / "build/linux"


def run(args):
    subprocess.run([str(arg) for arg in args], check=True, cwd=ROOT)


def prepare(cc=None, sdk="/opt/wasi-sdk", build_native=True):
    cc = cc or shutil.which("clang-21") or shutil.which("clang")
    if not cc:
        raise ValueError("Clang compiler required to build the Linux fixture")
    cc = str(Path(cc).resolve())
    BUILD.mkdir(parents=True, exist_ok=True)
    run(["cmake", "-G", "Unix Makefiles", "-S", ROOT / "product-mini/platforms/linux",
         "-B", BUILD, "-DCMAKE_C_COMPILER=" + cc,
         "-DCMAKE_CXX_COMPILER=" + str(Path(cc).with_name("clang++")),
         "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON", "-DWAMR_BUILD_SIMD=0",
         "-DWAMR_BUILD_LIBC_BUILTIN=1", "-DWAMR_BUILD_LIBC_WASI=1",
         "-DWAMR_BUILD_LIB_PTHREAD=1", "-DWAMR_CHECK_STRUCT_LAYOUT=OFF"])
    if build_native:
        run(["cmake", "--build", BUILD, "--target", "iwasm", "-j2"])
    source = TOOL / "tests/fixtures/linux_guest.c"
    guest = build_guest(source, BUILD, sdk, "wasm32-wasi", name="guest",
                        flags=("-O1", "-g"), includes=(ROOT / "core/iwasm/libraries/lib-socket/inc",))
    run([sys.executable, TOOL / "main.py", "capture", "--profile", TOOL / "profiles/linux.json", "--wasm", guest])
    return guest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cc")
    parser.add_argument("--wasi-sdk", default="/opt/wasi-sdk")
    parser.add_argument("--configure-only", action="store_true")
    args = parser.parse_args()
    prepare(args.cc, args.wasi_sdk, not args.configure_only)
