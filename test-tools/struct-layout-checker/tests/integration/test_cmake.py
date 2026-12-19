"""Check the arguments CMake passes to the two checker targets."""

import subprocess

from ..paths import ROOT


def test_cmake_forwards_additional_checker_arguments(tmp_path):
    # Inspect generated commands so this checks argument boundaries without
    # requiring compiler databases or Wasm artifacts for a native build.
    source = ROOT / "product-mini/platforms/linux"
    build = tmp_path / "cmake"
    module = tmp_path / "app.wasm"
    module.write_bytes(b"")
    flags = [
        "-DWAMR_BUILD_SIMD=0",
        "-DWAMR_CHECK_STRUCT_LAYOUT=ON",
        "-DWAMR_API_WASM=" + str(module),
        "-DWAMR_API_LAYOUT_SOURCE=" + str(tmp_path / "shared.c"),
        "-DWAMR_API_ARGS=--native-target;runtime_lib;--waivers;"
        + str(tmp_path / "reviewed exceptions.json")
        + ";--format;json",
        "-DWAMR_API_CHECK_ARGS=--guest-target;one;--guest-target;two;--wasm;"
        + str(tmp_path / "second app.wasm"),
        "-DWAMR_API_LAYOUT_ARGS=--guest-target;one;--shared-header;"
        + str(tmp_path / "shared types.h"),
    ]
    subprocess.run(
        ["cmake", "-G", "Unix Makefiles", "-S", str(source), "-B", str(build), *flags],
        check=True,
        capture_output=True,
    )
    for target in ("check_wamr_api", "check_wamr_layout"):
        text = (build / "CMakeFiles" / (target + ".dir") / "build.make").read_text()
        assert "--native-target runtime_lib" in text
        assert "--format json" in text
        assert '"' + str(tmp_path / "reviewed exceptions.json") + '"' in text
        assert "--guest-target one" in text
        if target == "check_wamr_api":
            assert "--guest-target two" in text and "second app.wasm" in text
            assert "--shared-header" not in text
        else:
            assert "--shared-header" in text and "shared types.h" in text
            assert "--guest-target two" not in text and "second app.wasm" not in text
