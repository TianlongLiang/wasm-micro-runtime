"""Real Linux C declarations exercise WASI, pthread and builtin providers."""
from utils.paths import ROOT, TOOL_DIR

from .cli_helpers import build_guest, invoke

GUEST = TOOL_DIR / "tests/fixtures/linux_guest.c"
INCLUDE = "-I" + str(ROOT / "core/iwasm/libraries/lib-socket/inc")


def test_linux_four_linked_c_imports(linux_build):
    build_guest(GUEST, linux_build, "wasm32-wasi", "-O1", INCLUDE)
    result = invoke(linux_build)
    assert result["exit_code"] == 0, result["findings"]
    assert result["coverage"]["providers"] == 262
    assert result["coverage"]["imports"] == result["coverage"]["verified"] == 4
    assert result["coverage"]["records_checked"] == 1
    assert sorted(i["module"] + "." + i["field"] for i in result["imports"]) == [
        "env.clock", "env.pthread_self", "wasi_snapshot_preview1.fd_read",
        "wasi_snapshot_preview1.sock_get_reuse_addr"]


def test_linux_lint_retains_four_socket_width_mismatches(linux_build):
    report = invoke(linux_build, "lint")
    assert report["exit_code"] == 1, report["findings"]
    assert sorted((f["module"], f["field"], f["path"], f["code"], f["status"])
                  for f in report["findings"]) == sorted(
        (module, field, "param[1]", "WRAPPER_TYPE", "mismatch")
        for module in ("wasi_unstable", "wasi_snapshot_preview1")
        for field in ("sock_set_recv_buf_size", "sock_set_send_buf_size"))


def test_linux_socket_output_size_mismatch(linux_build, tmp_path):
    build_guest(GUEST, tmp_path, "wasm32-wasi", "-O1", INCLUDE, "-DTEST_SOCKET_BUFFER_SIZE")
    report = invoke(tmp_path, native_db=linux_build, guest_db=tmp_path / "guest_commands.json")
    assert report["exit_code"] == 1, report["findings"]
    assert any(f["field"] == "sock_get_recv_buf_size" and f["path"].startswith("param[1]")
               and f["code"].startswith("LAYOUT") for f in report["findings"])
