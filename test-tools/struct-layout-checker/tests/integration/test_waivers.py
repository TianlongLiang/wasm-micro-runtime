"""Check exact waivers, coverage and non-waivable mismatches."""
import json

import pytest

from .cli_helpers import build_guest, build_native, build_sample, invoke


def _with_waivers(tmp, rules, command="check"):
    (tmp / "waivers.json").write_text(json.dumps(rules))
    return invoke(tmp, command, "--waivers", "waivers.json")


@pytest.mark.parametrize("command", ["check", "layout"])
def test_exact_waiver_preserves_evidence_and_reason(tmp_path, command):
    header = "typedef struct { unsigned id; void *data; } Message;\n"
    (tmp_path / "guest.c").write_text(header + """
__attribute__((import_module("msg"),import_name("demo_msg_post")))
extern int send(Message *);
int run(void) { Message msg = {0}; return send(&msg); }
""")
    (tmp_path / "native.c").write_text(header + """
typedef void *wasm_exec_env_t;
typedef struct NativeSymbol {const char *symbol; void *func_ptr;
    const char *signature; void *attachment;} NativeSymbol;
extern int wasm_runtime_register_natives(const char *, NativeSymbol *, unsigned);
static int post(wasm_exec_env_t env, Message *m) { return m->id; }
static NativeSymbol symbols[] = {{"demo_msg_post", post, "(*)i", 0}};
void install(void) {wasm_runtime_register_natives("msg", symbols, 1);}
""")
    build_native(tmp_path, "-m32")
    build_guest(tmp_path / "guest.c", tmp_path, "wasm32")
    rule = {"import": "msg.demo_msg_post", "code": "LAYOUT_POINTER",
            "path": "param[0].data", "reason": "Forwarded to the receiving app"}
    assert invoke(tmp_path, command)["exit_code"] == 2
    result = _with_waivers(tmp_path, [rule], command)
    assert result["exit_code"] == 0, result
    assert not result["findings"]
    assert result["imports"][0]["status"] == "waived"
    item, = result["waived"]
    assert item["reason"] == rule["reason"] and item["status"] == "unverified"
    stale = _with_waivers(tmp_path, [dict(rule, path="param[0].id")], command)
    assert stale["exit_code"] == 2
    assert {f["code"] for f in stale["findings"]} >= {"LAYOUT_POINTER", "WAIVER_UNUSED"}


def test_waivers_cannot_hide_mismatch_or_change_its_exit_code(tmp_path):
    build_sample(tmp_path, "short")
    rule = {"import": "env.configure_device", "code": "LAYOUT",
            "path": "param[0].status", "reason": "incorrect exception"}
    result = _with_waivers(tmp_path, [rule])
    assert result["exit_code"] == 1
    assert not result["waived"]
    assert any(f["code"] == "LAYOUT" and f["path"] == rule["path"] for f in result["findings"])
    assert any(f["code"] == "WAIVER_UNUSED" for f in result["findings"])


@pytest.mark.parametrize("rules", [{}, [{"reason": "test"}], [
    {"import": "env.f", "code": "LAYOUT_POINTER", "path": "p", "reason": "  "}],
    [{"import": "env.f", "code": "LAYOUT_POINTER", "path": "p", "reason": "ok"}] * 2])
def test_invalid_waivers_fail_even_for_matching_build(tmp_path, rules):
    build_sample(tmp_path)
    result = _with_waivers(tmp_path, rules)
    assert result["exit_code"] == 2
    assert result["findings"][0]["code"] == "WAIVER_INVALID"


def test_hidden_record_length_checks_the_private_copy_even_with_a_waiver(tmp_path):
    guest = tmp_path / "guest.c"
    guest.write_text("""
typedef struct { unsigned value; } demo_sensor_io_t;
__attribute__((import_module("sensor"), import_name("read_io")))
int raw(int, int);
static inline int read_io(demo_sensor_io_t *io) {
    return raw((int)io, (int)sizeof(*io));
}
int run(void) { demo_sensor_io_t msg = {0}; return read_io(&msg); }
""")
    build_guest(guest, tmp_path, "wasm32")
    (tmp_path / "native.c").write_text("""
typedef void *wasm_exec_env_t;
typedef struct NativeSymbol {const char *symbol; void *func_ptr;
    const char *signature; void *attachment;} NativeSymbol;
extern int wasm_runtime_register_natives(const char *, NativeSymbol *, unsigned);
typedef struct { VALUE_TYPE value; } native_sensor_io_t;
extern int consume(native_sensor_io_t *, unsigned);
int read_io(wasm_exec_env_t env, void *config, unsigned size) {
    if (!config || size != sizeof(native_sensor_io_t)) return -1;
    return consume((native_sensor_io_t *)config, size);
}
static NativeSymbol symbols[] = {{"read_io", read_io, "(*~)i", 0}};
void install(void) { wasm_runtime_register_natives("sensor", symbols, 1); }
""")
    rule = {"import": "sensor.read_io", "code": "PRIVATE_RECORD_COPY",
            "path": "param[0]", "reason": "Reviewed binary-compatible copy"}
    build_native(tmp_path, "-DVALUE_TYPE=unsigned")
    matching = invoke(tmp_path)
    assert matching["exit_code"] == 0, matching
    assert [f["code"] for f in matching["findings"]] == ["PRIVATE_RECORD_COPY"]
    assert matching["coverage"]["records_checked"] == 1
    build_native(tmp_path, "-DVALUE_TYPE=float")
    changed = _with_waivers(tmp_path, [rule])
    assert changed["exit_code"] == 1
    assert [f["code"] for f in changed["findings"]] == ["LAYOUT_TYPE"]
    assert changed["waived"][0]["code"] == "PRIVATE_RECORD_COPY"


def _dotted_report(module, field):
    from utils.report import finding, summarize

    imp = {"module": module, "field": field}
    issue = finding("unverified", "MEMORY_ROLE", "unknown", "param[0]", **imp)
    return summarize([issue], {"unverified": 1}, imports=[dict(imp, status="unverified")])


def test_waivers_keep_module_and_field_boundaries_across_apps(tmp_path):
    from utils.report import summarize
    from utils.waivers import apply_waivers

    path = tmp_path / "waivers.json"
    rule = {"import": "demo.port.read", "code": "MEMORY_ROLE",
            "path": "param[0]", "reason": "reviewed in one module"}
    path.write_text(json.dumps([rule]))
    modules = [_dotted_report("demo.port", "read"), _dotted_report("demo", "port.read")]
    result = summarize([], {}, modules=modules)
    apply_waivers(result, path)
    assert result["exit_code"] == 2
    assert result["findings"][0]["code"] == "WAIVER_INVALID"
    assert all(not m["waived"] for m in modules)

    path.write_text(json.dumps([dict(rule, **{"import": {"module": "demo.port", "field": "read"}})]))
    result = summarize([], {}, modules=modules)
    apply_waivers(result, path)
    assert [m["exit_code"] for m in modules] == [0, 2]
    assert [m["imports"][0]["status"] for m in modules] == ["waived", "unverified"]


@pytest.mark.parametrize("invalid", [
    '[{"import":"a.x","import":"b.x","code":"MEMORY_ROLE","path":"param[0]","reason":"x"}]',
    "[" * 10000 + "]" * 10000,
], ids=["duplicate-key", "too-deep"])
def test_ambiguous_or_deep_waiver_input_is_rejected(tmp_path, invalid):
    from utils.waivers import apply_waivers

    path = tmp_path / "waivers.json"
    path.write_text(invalid)
    report = _dotted_report("b", "x")
    apply_waivers(report, path)
    assert report["exit_code"] == 2
    assert not report["waived"]
    assert any(f["code"] == "WAIVER_INVALID" for f in report["findings"])


@pytest.mark.parametrize("parameter,result,expected", [
    ("int", "int", 0),
    ("long long", "int", 1),
    ("int", "double", 1),
])
def test_unknown_signature_waiver_keeps_linked_numeric_checks(tmp_path, parameter, result, expected):
    guest = tmp_path / "guest.c"
    guest.write_text("extern int api(int); int run(void) { return api(1); }")
    (tmp_path / "native.c").write_text(f"""
typedef void *wasm_exec_env_t;
typedef struct NativeSymbol {{const char *symbol; void *func_ptr;
    const char *signature; void *attachment;}} NativeSymbol;
extern int wasm_runtime_register_natives(const char *, NativeSymbol *, unsigned);
extern const char signature[];
static {result} wrap(wasm_exec_env_t env, {parameter} x) {{ return x; }}
static NativeSymbol table[] = {{{{"api", wrap, signature, 0}}}};
void install(void) {{ wasm_runtime_register_natives("env", table, 1); }}
""")
    build_guest(guest, tmp_path, "wasm32")
    build_native(tmp_path)
    original = invoke(tmp_path)
    rule = {"import": "env.api", "code": "SIGNATURE_UNRESOLVED",
            "path": "", "reason": "Reviewed signature in another build unit"}
    report = _with_waivers(tmp_path, [rule])
    assert report["exit_code"] == expected
    assert original["exit_code"] == (expected or 2)
    assert [f["code"] for f in report["waived"]] == ["SIGNATURE_UNRESOLVED"]
    assert [f["code"] for f in report["findings"]] == (["WRAPPER_TYPE"] if expected else [])
