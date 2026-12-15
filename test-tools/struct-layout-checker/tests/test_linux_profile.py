"""Acceptance coverage for real builtin, WASI, pthread and socket APIs."""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from bindings import providers
from extract import read_imports, read_native
from profile_io import load_profile
from signatures import check_wrapper
from fixtures import prepare_linux
from fixtures.build_guest import build_guest


TOOL = Path(__file__).resolve().parents[1]
PROFILE = TOOL / "profiles/linux.json"


@pytest.fixture(scope="module")
def linux():
    wasm = prepare_linux.prepare(cc=os.environ.get("WAMR_NATIVE_CC"))
    profile = load_profile(PROFILE)
    registrations, errors = providers(read_native(profile), profile)
    assert not errors
    return profile, wasm, registrations


def invoke(command, wasm):
    result = subprocess.run([sys.executable, str(TOOL / "main.py"), command, "--profile", str(PROFILE),
                             "--wasm", str(wasm), "--format", "json"], capture_output=True, text=True)
    assert result.stdout, result.stderr
    return json.loads(result.stdout)


def test_linux_exact_inventory_and_four_linked_imports(linux):
    profile, wasm, registrations = linux
    assert len(registrations) == 262
    assert sorted(r["module"] + "." + r["field"] for r in registrations) == profile["expected"]
    assert sorted(i["module"] + "." + i["field"] for i in read_imports(wasm)) == [
        "env.clock", "env.pthread_self", "wasi_snapshot_preview1.fd_read",
        "wasi_snapshot_preview1.sock_get_reuse_addr"]
    report = invoke("check", wasm)
    assert report["exit_code"] == 0, report["findings"]
    assert report["coverage"]["resolved"] == 4
    assert report["coverage"]["records_checked"] >= 1


def test_linux_lint_exposes_real_native_size_mismatches(linux):
    profile, _, registrations = linux
    findings = [(r, f) for r in registrations for f in check_wrapper(r, profile)]
    mismatches = [(r["module"], r["field"], f["path"], f["expected"], f["actual"])
                  for r, f in findings if f["status"] == "mismatch"]
    assert sorted(mismatches) == sorted(
        (module, name, "param[1]", "i32", "i64")
        for module in ("wasi_unstable", "wasi_snapshot_preview1")
        for name in ("sock_set_recv_buf_size", "sock_set_send_buf_size"))
    # Other narrow integer adapters remain visible until their target ABI has
    # a reviewed rule. The positive imported APIs need no such exception.
    assert any(f["code"] == "WRAPPER_NARROW" for _, f in findings)


def test_linux_socket_output_size_mismatch_is_visible(linux, tmp_path):
    profile, _, _ = linux
    profile = copy.deepcopy(profile)
    source = tmp_path / "guest.c"
    source.write_text((TOOL / "tests/fixtures/linux_guest.c").read_text() + """
__attribute__((export_name("check_buffer_size")))
int check_buffer_size(void) {
    __wasi_size_t size = 0;
    return __wasi_sock_get_recv_buf_size(0, &size);
}
""")
    command = json.loads((TOOL / "build/linux/guest_commands.json").read_text())[0]
    sdk = Path(command["arguments"][0]).parents[1]
    wasm = build_guest(source, tmp_path, sdk, "wasm32-wasi", flags=("-O1", "-g"),
                       includes=(TOOL.parents[1] / "core/iwasm/libraries/lib-socket/inc",),
                       exports=("run", "check_buffer_size"), name="guest")
    database = tmp_path / "guest_commands.json"
    profile["guest"].update(database=str(database), sources=[str(source)])
    profile["declarations"].append({"module": "wasi_snapshot_preview1", "field": "sock_get_recv_buf_size",
                                     "function": "__wasi_sock_get_recv_buf_size"})
    profile["contracts"].append({"module": "wasi_snapshot_preview1", "field": "sock_get_recv_buf_size",
                                  "param": 1, "kind": "scalar", "direction": "out"})
    profile_path = tmp_path / "profile.json"
    profile_path.write_text(json.dumps(profile))
    args = ["--profile", str(profile_path), "--wasm", str(wasm), "--format", "json"]
    capture = subprocess.run([sys.executable, str(TOOL / "main.py"), "capture", *args], capture_output=True, text=True)
    assert capture.returncode == 0, capture.stdout + capture.stderr
    result = subprocess.run([sys.executable, str(TOOL / "main.py"), "check", *args], capture_output=True, text=True)
    report = json.loads(result.stdout)
    assert report["exit_code"] == 1, report["findings"]
    assert any(f["field"] == "sock_get_recv_buf_size" and f["path"].startswith("param[1]")
               and f["code"].startswith("LAYOUT") for f in report["findings"])
