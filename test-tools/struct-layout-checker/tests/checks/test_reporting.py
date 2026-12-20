"""Exercise audit diagnostics, status precedence and exception matching."""

import json
from argparse import Namespace

import pytest

from utils import audit
from utils.checks.implementation import check_memory
from utils.compiler.process import timeout
from utils.reporting.findings import finding, summarize
from utils.reporting.render import render
from utils.reporting.waivers import apply_waivers


def test_cli_timeout_override_is_scoped(monkeypatch):
    monkeypatch.setenv("WAMR_API_TIMEOUT", "42")
    seen = []

    def fake(args):
        seen.append(timeout())
        return {"findings": [], "exit_code": 0}

    monkeypatch.setattr(audit, "_audit", fake)
    audit.run(Namespace(command="lint", waivers=None, timeout=8.5))
    assert seen == [8.5]
    assert timeout() == 42


def test_unused_pointer_note_survives_json_and_text_report(monkeypatch, capsys):
    monkeypatch.setattr(audit, "check_lowering", lambda *args: [])
    monkeypatch.setattr(audit, "check_wrapper", lambda *args: [])
    row = {
        "function": {
            "name": "wrapper",
            "params": [{}, {"kind": "pointer", "pointee": {"kind": "void"}}],
            "memory_evidence": [{"kind": "unused_pointer", "param": 0}],
        },
        "unit": {},
        "signature": "(*)i",
        "mode": "normal",
    }
    guest = {"params": [{"kind": "pointer", "pointee": {"kind": "record", "record": "missing"}}]}
    imp = {"module": "port", "field": "read", "status": "verified"}
    assert audit._check_import(imp, row, (guest, {}), True, memory_check=check_memory) == []
    assert "does not access" in imp["notes"][0]["message"]
    report = summarize([], {}, imports=[imp])
    render(report, "json")
    assert json.loads(capsys.readouterr().out)["imports"][0]["notes"] == imp["notes"]
    render(report, "text")
    assert "does not access" in capsys.readouterr().out


def test_plain_char_repeated_imports_retain_mismatch_status():
    findings = [
        finding(
            "mismatch",
            "CHAR_SIGNEDNESS",
            "plain char",
            path="param[0].name",
            guest_location="types.h:1:1",
            native_location=location,
            module="port",
            field=field,
        )
        for field, location in (
            ("read", "one.h:2:1"),
            ("write", "one.h:2:1"),
            ("status", "two.h:2:1"),
        )
    ]
    report = summarize(findings, {})
    assert report["exit_code"] == 1
    assert [item["field"] for item in report["findings"]] == ["read", "status"]
    assert report["findings"][0]["also_affects"] == ["port.write"]


def test_mismatch_beats_incomplete_in_either_order():
    findings = [finding("mismatch", "WRAPPER_TYPE", "wrong width")]
    assert summarize(findings, {})["exit_code"] == 1
    findings.append(finding("unverified", "MISSING", "unknown role"))
    assert summarize(findings, {})["exit_code"] == 1
    assert summarize(findings[::-1], {})["exit_code"] == 1
    assert summarize(findings[1:], {})["exit_code"] == 2
    assert summarize([], {})["exit_code"] == 0


def _dotted_report(module, field):
    imp = {"module": module, "field": field}
    issue = finding("unverified", "MEMORY_ROLE", "unknown", "param[0]", **imp)
    return summarize([issue], {"unverified": 1}, imports=[dict(imp, status="unverified")])


def test_waivers_keep_module_and_field_boundaries_across_apps(tmp_path):
    path = tmp_path / "waivers.json"
    rule = {
        "import": "demo.port.read",
        "code": "MEMORY_ROLE",
        "path": "param[0]",
        "reason": "reviewed in one module",
    }
    path.write_text(json.dumps([rule]))
    modules = [_dotted_report("demo.port", "read"), _dotted_report("demo", "port.read")]
    result = summarize([], {}, modules=modules)
    apply_waivers(result, path)
    assert result["exit_code"] == 2
    assert result["findings"][0]["code"] == "WAIVER_INVALID"
    assert all(not m["waived"] for m in modules)

    path.write_text(
        json.dumps([dict(rule, **{"import": {"module": "demo.port", "field": "read"}})])
    )
    result = summarize([], {}, modules=modules)
    apply_waivers(result, path)
    assert [m["exit_code"] for m in modules] == [0, 2]
    assert [m["imports"][0]["status"] for m in modules] == ["waived", "unverified"]


@pytest.mark.parametrize(
    "invalid",
    [
        '[{"import":"a.x","import":"b.x","code":"MEMORY_ROLE","path":"param[0]","reason":"x"}]',
        "[" * 10000 + "]" * 10000,
    ],
    ids=["duplicate-key", "too-deep"],
)
def test_ambiguous_or_deep_waiver_input_is_rejected(tmp_path, invalid):
    path = tmp_path / "waivers.json"
    path.write_text(invalid)
    report = _dotted_report("b", "x")
    apply_waivers(report, path)
    assert report["exit_code"] == 2
    assert not report["waived"]
    assert any(f["code"] == "WAIVER_INVALID" for f in report["findings"])


@pytest.mark.parametrize("error", [RuntimeError, KeyError, IndexError, TypeError, StopIteration])
def test_unexpected_checker_exception_is_incomplete(monkeypatch, error):
    def broken(args):
        raise error("demo failure")

    monkeypatch.setattr(audit, "_audit", broken)
    result = audit.run(Namespace(command="lint", waivers=None))
    assert result["exit_code"] == 2
    assert result["findings"][0]["code"] == "INTERNAL_ERROR"
    assert "demo failure" in result["findings"][0]["message"]


@pytest.mark.parametrize("reverse", [False, True])
def test_candidate_char_findings_cannot_hide_confirmed_mismatches(tmp_path, reverse):
    base = dict(path="param[0].name", guest_location="shared.h:1:1", native_location="shared.h:1:1")
    candidate = dict(
        module="port", field="read", table="symbols", wrapper="read_value", location="native.c:7:1"
    )
    findings = [
        finding(
            "unverified",
            "CHAR_SIGNEDNESS",
            "candidate read",
            module="port",
            field="read",
            candidate_provider=candidate,
            candidate_status="mismatch",
            **base
        ),
        finding(
            "unverified",
            "CHAR_SIGNEDNESS",
            "candidate write",
            module="port",
            field="write",
            candidate_provider=dict(candidate, field="write"),
            candidate_status="mismatch",
            **base
        ),
        finding("mismatch", "CHAR_SIGNEDNESS", "confirmed", module="status", field="get", **base),
    ]
    report = summarize(
        findings[::-1] if reverse else findings,
        {},
        imports=[
            dict(module="port", field=name, status="unverified") for name in ("read", "write")
        ],
    )
    assert report["exit_code"] == 1
    assert len(report["findings"]) == 3
    waiver = tmp_path / "waivers.json"
    waiver.write_text(
        json.dumps(
            [
                dict(
                    import_="port.read",
                    code="CHAR_SIGNEDNESS",
                    path="param[0].name",
                    reason="reviewed",
                )
            ]
        ).replace("import_", "import")
    )
    apply_waivers(report, waiver)
    assert report["exit_code"] == 1
    assert len(report["waived"]) == 1
    assert report["waived"][0]["candidate_provider"] == candidate
    assert {(f["module"], f["field"], f["status"]) for f in report["findings"]} == {
        ("port", "write", "unverified"),
        ("status", "get", "mismatch"),
    }
    assert [i["status"] for i in report["imports"]] == ["waived", "unverified"]
