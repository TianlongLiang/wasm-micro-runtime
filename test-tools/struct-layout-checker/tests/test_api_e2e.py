"""Exercise the public CLI with real Wasm artifacts, C sources and flags."""
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

TOOL = Path(__file__).resolve().parents[1]
SAMPLE = TOOL.parents[1] / "samples/wasm-host-struct-consistent"


def invoke(cwd, command, *args):
    proc = subprocess.run([sys.executable, TOOL / "main.py", command,
                           "--profile", "profile.json", "--format", "json", *args],
                          cwd=cwd, capture_output=True, text=True)
    assert proc.stdout, proc.stderr
    data = json.loads(proc.stdout)
    assert data["exit_code"] == proc.returncode
    return data


def build_fixture(tmp, change=None):
    for header in (SAMPLE / "shared").glob("*.h"):
        shutil.copy(header, tmp)
    host = (SAMPLE / "src/native_impl.c").read_text()
    guest = (SAMPLE / "wasm-app/main.c").read_text()
    if change == "wrapper":
        host = host.replace("env, int value)", "env, long long value)")
    if change == "signature":
        host = host.replace('"(i)", NULL', '"(I)", NULL')
    if change == "guest":
        guest = guest.replace("print_int(int value)", "print_int(long long value)")
    (tmp / "native.c").write_text(host)
    (tmp / "guest.c").write_text(guest)
    flags = ["-I" + str(TOOL.parents[1] / "core/iwasm/include")]
    native_cc = shutil.which("clang-21") or shutil.which("clang")
    if change == "short":
        flags.append("-fshort-enums")
    targets = {"native": "x86_64-linux-gnu", "guest": "wasm32"}
    profile = {"version": 1, "id": "e2e",
               "expected": ["env." + n for n in ("print_int", "process_raw",
                                                "process_report", "configure_device")],
               "providers": [{"module": "env", "table": "native_symbols", "count": 4,
                              "mode": "normal", "source": "native.c"}]}
    for side, target in targets.items():
        src = side + ".c"
        compiler = native_cc if side == "native" else "/opt/wasi-sdk/bin/clang"
        args = [compiler, "--target=" + target, *flags, "-c", src, "-o", side + ".o"]
        flags = []
        subprocess.run(args, cwd=tmp, check=True)
        db = side + ".json"
        (tmp / db).write_text(json.dumps([{"directory": str(tmp), "file": src, "arguments": args}]))
        profile[side] = {"database": db, "sources": [src], "target": target}
    (tmp / "profile.json").write_text(json.dumps(profile))
    subprocess.run(["/opt/wasi-sdk/bin/wasm-ld", "--no-entry", "--allow-undefined",
                    "--export=run", "guest.o", "-o", "main.wasm"], cwd=tmp, check=True)
    assert invoke(tmp, "capture", "--wasm", "main.wasm")["exit_code"] == 0


def test_matched_build_and_stale_header(tmp_path):
    build_fixture(tmp_path)
    assert invoke(tmp_path, "lint")["exit_code"] == 0
    result = invoke(tmp_path, "check", "--wasm", "main.wasm", "--emit-guards", "guards")
    assert result["exit_code"] == 0, result["findings"]
    assert result["coverage"]["resolved"] == 3
    assert result["coverage"]["unused"] == 1
    assert result["coverage"]["records_checked"] == 2
    assert "--target=x86_64-linux-gnu" in result["build"]["native"][0]["command"]["flags"]
    assert result["build"]["native"][0]["target"] == "x86_64-unknown-linux-gnu"
    assert result["build"]["guest"][0]["inputs_sha256"]
    assert result["imports"][0]["records"][0]["fields"]
    assert list((tmp_path / "guards").rglob("*.h"))
    assert invoke(tmp_path, "check", "--wasm", "main.wasm", "--verify-guards", "guards")["exit_code"] == 0
    (tmp_path / "guards/stale.h").touch()
    assert invoke(tmp_path, "check", "--wasm", "main.wasm", "--verify-guards", "guards")["exit_code"] == 2
    # The header still compiles and has the same ABI. Its captured hash changed.
    with (tmp_path / "struct_consistent.h").open("a") as header:
        header.write("// edited\n")
    stale = invoke(tmp_path, "check", "--wasm", "main.wasm")
    assert stale["exit_code"] == 2 and "stale guest evidence" in stale["findings"][0]["message"]


@pytest.mark.parametrize("mutation,code,path", [
    ("guest", "IMPORT_TYPE", "param[0]"),
    ("signature", "IMPORT_TYPE", "param[0]"),
    ("wrapper", "WRAPPER_TYPE", "param[0]"),
    ("short", "LAYOUT", "param[0].status"),
])
def test_independent_drift(tmp_path, mutation, code, path):
    build_fixture(tmp_path, mutation)
    result = invoke(tmp_path, "check", "--wasm", "main.wasm")
    assert result["exit_code"] == 1, result["findings"]
    assert any(item["code"].startswith(code) and item["path"] == path
               for item in result["findings"]), result["findings"]


def test_missing_inventory_is_incomplete(tmp_path):
    build_fixture(tmp_path)
    path = tmp_path / "profile.json"
    profile = json.loads(path.read_text())
    profile["expected"].append("env.lost")
    path.write_text(json.dumps(profile))
    result = invoke(tmp_path, "check", "--wasm", "main.wasm")
    assert result["exit_code"] == 2
    assert any(f["code"] == "INVENTORY" for f in result["findings"])

    profile["providers"][0]["count"] = 0
    path.write_text(json.dumps(profile))
    result = invoke(tmp_path, "check", "--wasm", "main.wasm")
    assert result["coverage"]["unverified"] == 3 and result["coverage"]["mismatch"] == 0


def test_guards_bound_to_guest_build(tmp_path):
    build_fixture(tmp_path)
    args = ["check", "--wasm", "main.wasm"]
    assert invoke(tmp_path, *args, "--emit-guards", "guards")["exit_code"] == 0
    path = tmp_path / "guest.json"
    commands = json.loads(path.read_text())
    commands[0]["arguments"].insert(1, "-DNEW_BUILD=1")
    path.write_text(json.dumps(commands))
    subprocess.run(commands[0]["arguments"], cwd=tmp_path, check=True)
    subprocess.run(["/opt/wasi-sdk/bin/wasm-ld", "--no-entry", "--allow-undefined",
                    "--export=run", "guest.o", "-o", "main.wasm"], cwd=tmp_path, check=True)
    assert invoke(tmp_path, "capture", "--wasm", "main.wasm")["exit_code"] == 0
    report = invoke(tmp_path, *args, "--verify-guards", "guards")
    assert any(f["code"] == "STALE_GUARDS" for f in report["findings"])


def test_conflicting_compiler_target(tmp_path):
    build_fixture(tmp_path)
    db = tmp_path / "native.json"
    commands = json.loads(db.read_text())
    commands[0]["arguments"].remove("--target=x86_64-linux-gnu")
    db.write_text(json.dumps(commands))
    path = tmp_path / "profile.json"
    profile = json.loads(path.read_text())
    profile["native"]["target"] = "i386-unknown-linux-gnu"
    path.write_text(json.dumps(profile))
    result = invoke(tmp_path, "lint")
    assert result["exit_code"] == 2 and "target" in result["findings"][0]["message"]


def test_stale_exception(tmp_path):
    build_fixture(tmp_path)
    path = tmp_path / "profile.json"
    profile = json.loads(path.read_text())
    profile["external"] = [{"module": "other", "field": "missing",
                            "provider": "external", "reason": "owned by another host"}]
    path.write_text(json.dumps(profile))
    result = invoke(tmp_path, "check", "--wasm", "main.wasm")
    assert result["exit_code"] == 2
    assert any(f["code"] == "STALE_MAPPING" for f in result["findings"])


def test_linked_scalar_only_and_no_provider(tmp_path):
    build_fixture(tmp_path)
    path = tmp_path / "profile.json"
    profile = json.loads(path.read_text())
    del profile["guest"]
    path.write_text(json.dumps(profile))
    wat = tmp_path / "single.wat"
    for field, status in (("print_int", 0), ("missing", 1), ("process_report", 2)):
        params = "(param i32 i32) (result i32)" if field == "process_report" else "(param i32)"
        wat.write_text(f'(module (import "env" "{field}" (func {params})))')
        subprocess.run(["wat2wasm", wat, "-o", tmp_path / "single.wasm"], check=True)
        result = invoke(tmp_path, "check", "--wasm", "single.wasm")
        assert result["exit_code"] == status, result
        assert result["coverage"]["required"] == 1
        assert result["coverage"]["records_checked"] == 0
    wat.write_text("(module)")
    subprocess.run(["wat2wasm", wat, "-o", tmp_path / "single.wasm"], check=True)
    assert invoke(tmp_path, "check", "--wasm", "single.wasm")["exit_code"] == 2


def test_schema_and_stale_artifact(tmp_path):
    from extract import digest, read_guest
    from profile_io import load_profile
    build_fixture(tmp_path)
    path = tmp_path / "profile.json"
    profile = json.loads(path.read_text())
    wasm = tmp_path / "main.wasm"
    unit = read_guest(load_profile(path), wasm)[0]
    schema = {k: unit[k] for k in ("version", "records", "functions", "guest_declarations", "endian")}
    schema["sha256"] = digest(wasm)
    profile["guest"] = {"schema": "schema.json"}
    path.write_text(json.dumps(profile))
    (tmp_path / "schema.json").write_text(json.dumps(schema))
    result = invoke(tmp_path, "check", "--wasm", "main.wasm")
    assert result["exit_code"] == 0 and result["evidence"] == "declared"
    schema["sha256"] = "0" * 64
    (tmp_path / "schema.json").write_text(json.dumps(schema))
    assert invoke(tmp_path, "check", "--wasm", "main.wasm")["exit_code"] == 2


def test_x86_32_alignment_drift(tmp_path):
    build_fixture(tmp_path)
    db = tmp_path / "native.json"
    commands = json.loads(db.read_text())
    commands[0]["arguments"].insert(2, "-m32")
    db.write_text(json.dumps(commands))
    result = invoke(tmp_path, "check", "--wasm", "main.wasm")
    assert result["exit_code"] == 1, result["findings"]
    assert any(f["path"] == "param[0].info.serial" and f["expected"] == 8 and f["actual"] == 4
               for f in result["findings"])


def test_incomplete_beats_mismatch():
    from report import finding, summarize
    findings = [finding("mismatch", "WRAPPER_TYPE", "wrong width")]
    assert summarize(findings, {})["exit_code"] == 1
    findings.append(finding("unverified", "MISSING", "unknown role"))
    assert summarize(findings, {})["exit_code"] == 2
    assert summarize([], {})["exit_code"] == 0


def test_conflicting_guest_header_views(tmp_path):
    from audit import _guest_function
    imp = {"module": "env", "field": "update"}

    def unit(source, kind):
        return {"source": source, "guest_declarations": [dict(imp, function="update")],
                "functions": [{"name": "update", "params": [{"kind": "pointer",
                                "pointee": {"kind": "record", "record": "shared.h:3"}}]}],
                "records": [{"id": "shared.h:3", "fields": [
                    {"name": "value", "type": {"kind": kind, "size": 4}}]}]}
    a, b = unit("a.c", "int"), unit("b.c", "float")
    assert _guest_function(imp, [a, unit("b.c", "int")], {}) is a["functions"][0]
    with pytest.raises(ValueError, match="uniquely"):
        _guest_function(imp, [a, b], {})
    profile = {"declarations": [dict(imp, function="update", source="b.c")]}
    assert _guest_function(imp, [a, b], profile) is b["functions"][0]
