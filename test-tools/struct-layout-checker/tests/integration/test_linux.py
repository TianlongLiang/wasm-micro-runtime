"""Real Linux C declarations exercise WASI, pthread and builtin providers."""

import json
import shlex
import shutil
from pathlib import Path

from ..paths import FIXTURES, ROOT
from .cli_helpers import build_guest, invoke

GUEST = FIXTURES / "linux_guest.c"
INCLUDE = "-I" + str(ROOT / "core/iwasm/libraries/lib-socket/inc")


def test_linux_linked_c_imports(linux_build):
    build_guest(GUEST, linux_build, "wasm32-wasi", "-O1", INCLUDE)
    result = invoke(linux_build)
    assert result["exit_code"] == 0, result["findings"]
    assert result["coverage"]["providers"] == 262
    assert result["coverage"]["imports"] == result["coverage"]["verified"] == 6
    assert result["coverage"]["records_checked"] == 1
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


def test_linux_socket_output_size_mismatch(linux_build, tmp_path):
    build_guest(GUEST, tmp_path, "wasm32-wasi", "-O1", INCLUDE, "-DTEST_SOCKET_BUFFER_SIZE")
    report = invoke(tmp_path, native_db=linux_build, guest_db=tmp_path / "guest_commands.json")
    assert report["exit_code"] == 1, report["findings"]
    assert any(
        f["field"] == "sock_get_recv_buf_size"
        and f["path"].startswith("param[1]")
        and f["code"].startswith("LAYOUT")
        for f in report["findings"]
    )
