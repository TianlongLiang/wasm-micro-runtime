"""Real Linux C declarations exercise WASI, pthread and builtin providers."""

import json
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

from ..paths import FIXTURES, ROOT
from .cli_helpers import build_guest, invoke

GUEST = FIXTURES / "linux_guest.c"
INCLUDE = "-I" + str(ROOT / "core/iwasm/libraries/lib-socket/inc")


@pytest.mark.parametrize("implementation", [False, True])
def test_linux_linked_c_imports(linux_build, implementation):
    build_guest(GUEST, linux_build, "wasm32-wasi", "-O1", INCLUDE)
    options = ["--implementation"] if implementation else []
    result = invoke(linux_build, "check", *options)
    assert result["scope"] == ("implementation" if implementation else "interface")
    assert result["exit_code"] == (0 if implementation else 2), result["findings"]
    assert result["coverage"]["providers"] == 262
    assert result["coverage"]["imports"] == 6
    assert result["coverage"]["verified"] == (6 if implementation else 5)
    assert result["coverage"]["records_checked"] == int(implementation)
    fd_read = next(i for i in result["imports"] if i["field"] == "fd_read")
    assert fd_read["status"] == ("verified" if implementation else "unverified")
    if not implementation:
        assert any(
            f["field"] == "fd_read" and f["code"] == "LAYOUT_POINTER" for f in result["findings"]
        )
    assert sorted(i["module"] + "." + i["field"] for i in result["imports"]) == [
        "env.clock",
        "env.pthread_self",
        "wasi_snapshot_preview1.fd_read",
        "wasi_snapshot_preview1.sock_get_reuse_addr",
        "wasi_snapshot_preview1.sock_set_recv_buf_size",
        "wasi_snapshot_preview1.sock_set_send_buf_size",
    ]


def test_linux_lint_from_another_wamr_tree(linux_build, tmp_path):
    entries = json.loads((linux_build / "compile_commands.json").read_text())
    sources = {"wasm_runtime_common.c", "main.c"}
    for entry in entries:
        source = Path(entry["file"])
        if source.name in sources:
            copy = tmp_path / source.name
            shutil.copyfile(source, copy)
            args = entry.get("arguments") or shlex.split(entry.pop("command"))
            args[args.index(str(source))] = str(copy)
            args[1:1] = ["-iquote", str(source.parent)]
            entry.update(file=str(copy), arguments=args)
            sources.remove(source.name)
    assert not sources
    db = tmp_path / "compile_commands.json"
    db.write_text(json.dumps(entries))
    report = invoke(linux_build, "lint", native_db=db)
    assert report["exit_code"] == 0, report["findings"]
    assert report["coverage"]["providers"] == 262


@pytest.mark.parametrize("implementation", [False, True])
def test_linux_socket_getters_match_wasi_output_width(linux_build, tmp_path, implementation):
    build_guest(GUEST, tmp_path, "wasm32-wasi", "-O1", INCLUDE, "-DTEST_SOCKET_BUFFER_SIZE")
    options = ["--implementation"] if implementation else []
    report = invoke(
        tmp_path,
        "check",
        *options,
        native_db=linux_build,
        guest_db=tmp_path / "guest_commands.json"
    )
    assert report["exit_code"] == (0 if implementation else 2), report["findings"]
    assert report["coverage"]["imports"] == 8
    assert report["coverage"]["verified"] == (8 if implementation else 7)
    getters = [
        i
        for i in report["imports"]
        if i["field"] in {"sock_get_recv_buf_size", "sock_get_send_buf_size"}
    ]
    assert len(getters) == 2 and all(i["status"] == "verified" for i in getters)
    assert {item["field"] for item in report["imports"] if "get_" in item["field"]} == {
        "sock_get_recv_buf_size",
        "sock_get_send_buf_size",
        "sock_get_reuse_addr",
    }


@pytest.mark.parametrize("implementation", [False, True])
def test_linux_socket_wrong_guest_output_width_is_a_mismatch(linux_build, tmp_path, implementation):
    source = tmp_path / "guest.c"
    source.write_text("""
#include <stdint.h>
__attribute__((import_module("wasi_snapshot_preview1"),
               import_name("sock_get_recv_buf_size")))
extern int getter(int fd, uint64_t *out);
int run(void) { uint64_t size = 0; return getter(0, &size); }
""")
    build_guest(source, tmp_path, "wasm32-wasi", "-O1")
    options = ["--implementation"] if implementation else []
    report = invoke(
        tmp_path,
        "check",
        *options,
        native_db=linux_build,
        guest_db=tmp_path / "guest_commands.json"
    )
    assert report["exit_code"] == 1, report["findings"]
    assert any(
        f["field"] == "sock_get_recv_buf_size"
        and f["path"].startswith("param[1]")
        and f["code"].startswith("LAYOUT")
        for f in report["findings"]
    )


def test_wasi_threads_as_the_first_and_only_registration(tmp_path):
    # With no earlier libc registration, initialization and the first
    # registration still share a forward jump to the same failure label.
    subprocess.run(
        [
            "cmake",
            "-S",
            ROOT / "product-mini/platforms/linux",
            "-B",
            tmp_path,
            "-DCMAKE_C_COMPILER=" + shutil.which("clang"),
            "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON",
            "-DWAMR_BUILD_SIMD=0",
            "-DWAMR_BUILD_LIBC_BUILTIN=0",
            "-DWAMR_BUILD_LIBC_WASI=0",
            "-DWAMR_BUILD_LIB_PTHREAD=0",
            "-DWAMR_BUILD_LIB_WASI_THREADS=1",
        ],
        check=True,
    )
    report = invoke(tmp_path, "lint")
    assert report["exit_code"] == 0, report["findings"]
    assert [(p["module"], p["field"]) for p in report["providers"]] == [("wasi", "thread-spawn")]


def test_debug_runtime_resolves_the_same_tables_without_inline_libc(tmp_path):
    subprocess.run(
        [
            "cmake",
            "-S",
            ROOT / "product-mini/platforms/linux",
            "-B",
            tmp_path,
            "-DCMAKE_BUILD_TYPE=Debug",
            "-DCMAKE_C_COMPILER=" + shutil.which("clang"),
            "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON",
            "-DWAMR_BUILD_SIMD=0",
        ],
        check=True,
    )
    report = invoke(tmp_path, "lint")
    assert report["exit_code"] == 0, report["findings"]
    assert report["coverage"]["providers"] == report["coverage"]["verified"] == 240
