"""Prepare the sample's native and guest builds for the layout checker."""

import json
import os
import shutil
import subprocess
from pathlib import Path

SAMPLE = Path(__file__).resolve().parents[1]
BUILD = SAMPLE / "cmake_build/checker"


def build_guest(sdk):
    """Record the same guest compile command used by the standalone demo."""
    fragment = subprocess.check_output(
        [SAMPLE / "wasm-app/build.sh", BUILD, "-MJ", "-"],
        cwd=BUILD,
        text=True,
        env={**os.environ, "WASI_SDK_PATH": str(Path(sdk).resolve())},
    )
    # Clang emits one comma-terminated entry for this single C source.
    command = json.loads(fragment.rstrip().rstrip(","))
    (BUILD / "guest_commands.json").write_text(json.dumps([command], indent=2) + "\n")


def prepare_sample(sdk, *, compiler="clang", short_enums=False):
    """Build both sides of the sample with optional short enums on the host."""
    cc = shutil.which(compiler)
    if not cc:
        raise ValueError(f"native C compiler not found: {compiler}")
    cc = str(Path(cc).absolute())
    BUILD.mkdir(parents=True, exist_ok=True)
    configure = [
        "cmake",
        "-S",
        SAMPLE,
        "-B",
        BUILD,
        "-DCMAKE_C_COMPILER=" + cc,
        "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON",
        "-DWAMR_BUILD_SIMD=0",
        "-DWAMR_CHECK_STRUCT_LAYOUT=ON",
        "-DWAMR_API_WASM=" + str(BUILD / "main.wasm"),
        "-DWAMR_API_DEPENDS=struct_check",
        "-DWAMR_API_LAYOUT_SOURCE=" + str(SAMPLE / "src/native_impl.c"),
        "-DWAMR_SAMPLE_SHORT_ENUMS=" + ("ON" if short_enums else "OFF"),
    ]
    subprocess.run(configure, cwd=BUILD, check=True)
    # Switching compilers can cause CMake to discard the other cache options.
    if "WAMR_CHECK_STRUCT_LAYOUT:BOOL=ON" not in (BUILD / "CMakeCache.txt").read_text():
        subprocess.run(configure, cwd=BUILD, check=True)
    subprocess.run(
        ["cmake", "--build", BUILD, "--target", "struct_check", "--parallel", "4"],
        cwd=BUILD,
        check=True,
    )
    build_guest(sdk)
