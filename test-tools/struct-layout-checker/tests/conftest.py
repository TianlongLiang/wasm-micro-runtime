import json
import shutil
import subprocess
from pathlib import Path

import pytest

from utils.compiler.discovery import read_units

from .paths import ROOT


@pytest.fixture(scope="session", params=["clang", "gcc"])
def linux_build(tmp_path_factory, request):
    """Use one fresh Linux build for extraction and linked guest tests."""
    build = tmp_path_factory.mktemp("linux")
    subprocess.run(
        [
            "cmake",
            "-S",
            ROOT / "product-mini/platforms/linux",
            "-B",
            build,
            "-DCMAKE_C_COMPILER=" + shutil.which(request.param),
            "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON",
            "-DWAMR_BUILD_SIMD=0",
            "-DWAMR_BUILD_LIBC_BUILTIN=1",
            "-DWAMR_BUILD_LIBC_WASI=1",
            "-DWAMR_BUILD_LIB_PTHREAD=1",
        ],
        check=True,
    )
    subprocess.run(["cmake", "--build", build, "--target", "iwasm", "--parallel", "2"], check=True)
    return build


@pytest.fixture(scope="session")
def linux_wrappers(linux_build):
    commands = json.loads((linux_build / "compile_commands.json").read_text())
    selected = linux_build / "wrappers.json"
    names = {"libc_builtin_wrapper.c", "libc_wasi_wrapper.c", "lib_pthread_wrapper.c"}
    selected.write_text(json.dumps([c for c in commands if Path(c["file"]).name in names]))
    return {Path(u["source"]).name: u for u in read_units(selected, "native", implementation=True)}
