"""The declared interface is independent of how the wrapper uses it."""

import json
import subprocess
import sys

import pytest

from ..paths import TOOL_DIR
from .cli_helpers import build_api, invoke, run_cli

PACKET = "typedef struct { unsigned id, count; } Packet;"
GUEST = PACKET + """
__attribute__((import_module("env"),import_name("api"))) extern int read(const Packet *);
int run(void) { Packet p={1,2}; return read(&p); }
"""
LEGACY = "typedef struct { unsigned short id, flags; unsigned count; } Legacy;"


def build_wrapper(tmp_path, body, param="const Packet *p", packet=PACKET):
    wrapper = f"""
{packet}
{LEGACY}
static int service(const Packet *p) {{ return ((const Legacy *)p)->flags; }}
int wrap(wasm_exec_env_t env, {param}) {{ {body} }}
"""
    build_api(tmp_path, GUEST, wrapper, "(*)i")


@pytest.mark.parametrize(
    "body,implementation_exit",
    [
        ("return p->id;", 0),
        ("return ((const Legacy *)p)->flags;", 2),
        ("return service(p);", 2),
        ("Legacy tmp; __builtin_memcpy(&tmp,p,sizeof(tmp)); return tmp.flags;", 1),
        ("return 0;", 0),
    ],
)
def test_declared_record_does_not_depend_on_body(tmp_path, body, implementation_exit):
    build_wrapper(tmp_path, body)
    interface = invoke(tmp_path)
    assert interface["exit_code"] == 0, interface
    assert interface["coverage"]["native_records_probed"] == 1
    assert interface["coverage"]["records_checked"] == 1
    assert interface["findings"] == []
    assert "notes" not in interface["imports"][0]
    assert interface["scope"] == "interface"
    implementation = invoke(tmp_path, "check", "--implementation")
    assert implementation["scope"] == "implementation"
    assert implementation["exit_code"] == implementation_exit, implementation
    assert invoke(tmp_path) == interface


def test_unused_parameter_still_requires_the_declared_layout(tmp_path):
    build_wrapper(
        tmp_path, "return 0;", packet="typedef struct {unsigned long long id, count;} Packet;"
    )
    interface = invoke(tmp_path)
    assert interface["exit_code"] == 1
    assert "LAYOUT" in {f["code"] for f in interface["findings"]}
    body = invoke(tmp_path, "check", "--implementation")
    assert body["exit_code"] == 0 and body["imports"][0]["notes"]


@pytest.mark.parametrize("param", ["const void *p", "const unsigned char *p"])
@pytest.mark.parametrize("different", [True, False])
def test_inferred_type_never_fills_a_missing_declared_type(tmp_path, param, different):
    packet = "typedef struct {unsigned long long id, count;} Packet;" if different else PACKET
    build_wrapper(tmp_path, "return ((const Packet *)p)->id;", param, packet)
    interface = invoke(tmp_path)
    assert interface["exit_code"] == 2, interface
    assert interface["coverage"]["native_records_probed"] == 0
    assert interface["coverage"]["records_checked"] == 0
    assert [(f["status"], f["code"]) for f in interface["findings"]] == [
        ("unverified", "MEMORY_ROLE")
    ]
    body = invoke(tmp_path, "check", "--implementation")
    assert body["exit_code"] == (1 if different else 0), body
    assert body["coverage"]["native_records_probed"] == 1


@pytest.mark.parametrize("signature,code", [("(*~)i", 0), ("(*i)i", 2)])
def test_only_an_explicit_byte_length_establishes_a_void_buffer(tmp_path, signature, code):
    guest = """
extern int api(const void *, unsigned);
int run(void) { unsigned data[4]={0}; return api(data, sizeof(data)); }
"""
    wrapper = """
int wrap(wasm_exec_env_t env, const void *p, unsigned size) {
    unsigned long long values[2];
    if (size != sizeof(values)) return -1;
    __builtin_memcpy(values,p,size);
    return values[0] != 0;
}
"""
    build_api(tmp_path, guest, wrapper, signature)
    report = invoke(tmp_path)
    assert report["exit_code"] == code, report
    assert report["coverage"]["records_checked"] == 0


@pytest.mark.parametrize("convert", [True, False])
def test_embedded_offsets_remain_unverified_without_a_declared_contract(tmp_path, convert):
    guest = """
typedef struct { char *buf; unsigned n; } Message;
extern int api(Message *);
int run(void) { Message msg={0}; return api(&msg); }
"""
    body = (
        "return !!wasm_runtime_addr_app_to_native(env, msg->buf);" if convert else "return msg->n;"
    )
    wrapper = f"""
typedef struct {{ unsigned buf, n; }} Message;
extern void *wasm_runtime_addr_app_to_native(void *, unsigned);
int wrap(wasm_exec_env_t env, Message *msg) {{ {body} }}
"""
    build_api(tmp_path, guest, wrapper, "(*)i")
    interface = invoke(tmp_path)
    assert interface["exit_code"] == 2
    assert [f["code"] for f in interface["findings"]] == ["LAYOUT_POINTER"]
    body = invoke(tmp_path, "check", "--implementation")
    assert body["exit_code"] == (0 if convert else 2), body


@pytest.mark.parametrize("param", ["Packet **", "Packet (*)[2]"])
def test_indirect_objects_have_no_implicit_translation_proof(tmp_path, param):
    declarator = param.replace("(*)", "(*p)") if "(*)" in param else param + "p"
    guest = PACKET + f"extern int api({declarator}); int run(void) {{return api(0);}}"
    wrapper = PACKET + f"int wrap(wasm_exec_env_t env,{declarator}) {{return 0;}}"
    build_api(tmp_path, guest, wrapper, "(*)i")
    report = invoke(tmp_path)
    assert report["exit_code"] == 2, report
    assert [f["code"] for f in report["findings"]] == ["MEMORY_ROLE"]


@pytest.mark.parametrize("implementation", [False, True])
def test_scopes_are_labeled_and_cannot_share_baselines(tmp_path, implementation):
    build_wrapper(tmp_path, "return p->id;")
    flags = ("--implementation",) if implementation else ()
    other = () if implementation else ("--implementation",)
    result = invoke(tmp_path, "check", *flags)
    path = tmp_path / "base.json"
    path.write_text(json.dumps(result))
    assert invoke(tmp_path, "check", *flags, "--baseline", path)["exit_code"] == 0
    wrong = invoke(tmp_path, "check", *other, "--baseline", path)
    assert wrong["exit_code"] == 2
    assert wrong["findings"][0]["code"] == "BASELINE_INVALID"
    output = subprocess.check_output(
        [sys.executable, TOOL_DIR / "main.py", "check", "--wasm", "main.wasm", *flags],
        cwd=tmp_path,
        text=True,
    )
    assert (
        "implementation-aware" if implementation else "wrapper bodies unchecked"
    ) in output.lower()


def test_old_unscoped_check_reports_belong_to_the_implementation_check(tmp_path):
    build_wrapper(tmp_path, "return service(p);")
    previous = invoke(tmp_path, "check", "--implementation")
    previous.pop("scope")
    path = tmp_path / "old.json"
    path.write_text(json.dumps(previous))
    assert invoke(tmp_path, "check", "--baseline", path)["baseline"]["invalid"]
    old = invoke(tmp_path, "check", "--implementation", "--baseline", path)
    assert old["exit_code"] == 0 and old["baseline"]["unchanged"] == 1


@pytest.mark.parametrize("implementation", [True, False])
def test_every_app_identifies_the_requested_scope_on_input_failure(tmp_path, implementation):
    flags = ("--implementation",) if implementation else ()
    r = run_cli(tmp_path, "check", "--wasm", "a.wasm", "--wasm", "b.wasm", *flags)
    assert r["exit_code"] == 2
    assert r["scope"] == ("implementation" if implementation else "interface")
    assert [m["scope"] for m in r["modules"]] == [r["scope"], r["scope"]]


def test_erased_alignment_diagnostic_is_available_as_a_separate_step(tmp_path):
    # C14. Same member sizes and offsets, different root alignment.
    guest = GUEST.replace("struct {", "struct __attribute__((packed)) {")
    wrapper = PACKET + """
int wrap(wasm_exec_env_t env, unsigned char *data) {
    const Packet *p = (const Packet *)data;
    return p->count;
}
"""
    build_api(tmp_path, guest, wrapper, "(*)i")
    interface = invoke(tmp_path)
    assert interface["exit_code"] == 2
    assert [f["code"] for f in interface["findings"]] == ["MEMORY_ROLE"]
    optional = invoke(tmp_path, "check", "--implementation")
    assert optional["exit_code"] == 1
    assert any(
        f["code"] == "LAYOUT_ALIGNMENT" and f["expected"] == 1 and f["actual"] == 4
        for f in optional["findings"]
    )


def test_byte_length_must_be_an_actual_32_bit_parameter(tmp_path):
    guest = """
extern int api(void *, unsigned short);
int run(void) { unsigned v = 0; return api(&v, sizeof(v)); }
"""
    wrapper = "int wrap(wasm_exec_env_t env,void *p,unsigned short n){ return n; }"
    build_api(tmp_path, guest, wrapper, "(*~)i")
    report = invoke(tmp_path)
    assert report["exit_code"] == 1
    assert any(f["code"] == "MEMORY_LENGTH" for f in report["findings"])


def test_waiver_for_body_finding_is_unused_in_a_clean_interface(tmp_path):
    build_wrapper(tmp_path, "return service(p);")
    path = tmp_path / "review.json"
    rule = {
        "import": "env.api",
        "path": "param[0]",
        "code": "MEMORY_ROLE",
        "reason": "Reviewed service use",
    }
    path.write_text(json.dumps([rule]))
    optional = invoke(tmp_path, "check", "--implementation", "--waivers", path)
    assert optional["exit_code"] == 0 and optional["imports"][0]["status"] == "waived"
    default = invoke(tmp_path, "check", "--waivers", path)
    assert default["exit_code"] == 2 and default["imports"][0]["status"] == "verified"
    assert [f["code"] for f in default["findings"]] == ["WAIVER_UNUSED"]
