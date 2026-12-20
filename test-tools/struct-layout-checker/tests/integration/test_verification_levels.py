"""Verify separate call and memory evidence on real linked imports."""

import json
import subprocess
import sys

import pytest

from ..paths import TOOL_DIR
from .cli_helpers import build_api, build_sample, invoke


def levels(item):
    assert "shared_memory" not in item
    return item["call_abi"], item["data_layout"]


def test_scalar_and_record_checks_expose_only_applicable_evidence(tmp_path):
    build_sample(tmp_path)
    report = invoke(tmp_path)
    assert {i["field"]: levels(i) for i in report["imports"]} == {
        "print_int": ("verified", "not_applicable"),
        "process_report": ("verified", "verified"),
        "configure_device": ("verified", "verified"),
    }
    assert report["exit_code"] == 0


def test_layout_mismatch_does_not_invalidate_compatible_call(tmp_path):
    build_sample(tmp_path, "short")
    report = invoke(tmp_path)
    item = next(i for i in report["imports"] if i["field"] == "configure_device")
    assert levels(item) == ("verified", "mismatch")
    assert all(i["level"] == "data_layout" for i in report["findings"])
    assert report["exit_code"] == 1


@pytest.mark.parametrize("implementation", [False, True])
def test_raw_wasm_slots_cannot_establish_the_pointee(tmp_path, implementation):
    build_api(
        tmp_path,
        """
__attribute__((import_module("env"),import_name("api")))
extern int raw(unsigned addr, unsigned len, int flags);
int run(void) { return raw(16, 4, 0); }
""",
        "int wrap(wasm_exec_env_t env, char *p, unsigned n, unsigned short f) { return f; }",
        "(*~i)i",
    )
    flags = ("--implementation",) if implementation else ()
    report = invoke(tmp_path, "check", *flags)
    assert report["exit_code"] == 2, report["findings"]
    assert levels(report["imports"][0]) == ("verified", "unverified")
    assert [(i["level"], i["code"], i["path"]) for i in report["findings"]] == [
        ("data_layout", "MEMORY_ROLE", "param[0]")
    ]


@pytest.mark.parametrize("implementation", [True, False])
@pytest.mark.parametrize("signed", [True, False])
def test_explicit_offset_has_separate_width_and_pointee_checks(tmp_path, implementation, signed):
    build_api(
        tmp_path,
        "extern int api(int *p); int run(void) { int x=0; return api(&x); }",
        f"int wrap(wasm_exec_env_t env, {'int' if signed else 'unsigned'} x) {{return x != 0;}}",
        "(i)i",
    )
    flags = ("--implementation",) if implementation else ()
    report = invoke(tmp_path, "check", *flags)
    assert levels(report["imports"][0]) == ("mismatch" if signed else "verified", "unverified")
    assert report["exit_code"] == (1 if signed else 2)
    assert {(f["level"], f["code"]) for f in report["findings"]} == (
        {("data_layout", "MEMORY_ROLE")} | ({("call_abi", "ADDRESS_ABI")} if signed else set())
    )


def test_result_representation_has_no_implicit_pointee_proof(tmp_path):
    build_api(
        tmp_path,
        "extern void *api(unsigned); int run(void) { return api(5) != 0; }",
        "unsigned wrap(wasm_exec_env_t env, unsigned n) { return n; }",
        "(i)i",
    )
    report = invoke(tmp_path)
    assert report["exit_code"] == 0
    assert levels(report["imports"][0]) == ("verified", "not_applicable")
    body = invoke(tmp_path, "check", "--implementation")
    assert levels(body["imports"][0]) == ("verified", "unverified")
    assert body["exit_code"] == 2


@pytest.mark.parametrize("old_level", [None, "shared_memory"])
def test_waived_evidence_stays_visible_and_older_baselines_compare(tmp_path, old_level):
    build_sample(tmp_path, "opaque")
    report = invoke(tmp_path)
    imp = next(i for i in report["imports"] if i["field"] == "process_report")
    assert levels(imp) == ("verified", "unverified")
    assert report["exit_code"] == 2
    for issue in report["findings"]:
        if old_level is None:
            issue.pop("level")
        elif issue["level"] == "data_layout":
            issue["level"] = old_level
    for item in report["imports"]:
        old_memory = item.pop("data_layout")
        if old_level:
            item["shared_memory"] = old_memory
        item.pop("call_abi")
    (tmp_path / "baseline.json").write_text(json.dumps(report))
    baseline = invoke(tmp_path, "check", "--baseline", "baseline.json")
    assert baseline["exit_code"] == 0
    assert baseline["baseline"]["unchanged"] == 1
    rule = dict(code="MEMORY_ROLE", path="param[0]", reason="Reviewed erased parameter")
    rule["import"] = "env.process_report"
    (tmp_path / "waiver.json").write_text(json.dumps([rule]))
    waived = invoke(tmp_path, "check", "--waivers", "waiver.json")
    item = next(i for i in waived["imports"] if i["field"] == "process_report")
    assert waived["exit_code"] == 0 and item["status"] == "waived"
    assert levels(item) == ("verified", "unverified")
    assert waived["waived"][0]["level"] == "data_layout"
    output = subprocess.run(
        [sys.executable, TOOL_DIR / "main.py", "check", "--wasm", "main.wasm"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert output.returncode == 2
    assert "call_abi=verified data_layout=unverified" in output.stdout
    assert "[data_layout] MEMORY_ROLE" in output.stdout
    assert "shared_memory" not in output.stdout


def test_missing_provider_cannot_verify_memory(tmp_path):
    build_sample(tmp_path, "missing")
    report = invoke(tmp_path)
    missing = next(i for i in report["imports"] if i["field"] == "print_int")
    assert levels(missing) == ("mismatch", "unverified")
    assert report["findings"][0]["level"] == "call_abi"
