"""Copy evidence regressions from the fourth review."""

import pytest
from ..integration.cli_helpers import build_api, invoke


def run_copy(tmp_path, guest_type, local, extent, *, edit="", signature="(*~)i", extra=""):
    guest = f"""
typedef struct {{ unsigned tag, value; }} Packet;
__attribute__((import_module("env"),import_name("api"))) extern int raw(unsigned,unsigned);
int send({guest_type} *p,unsigned n) {{return raw((unsigned)p,n);}}
int run(void) {{ {guest_type} p[4]; return send(p,sizeof(p)); }}
"""
    native = f"""
typedef struct {{ unsigned tag, value; }} Packet;
int wrap(wasm_exec_env_t env,const void *p,unsigned n) {{
 {local}; {edit}
 __builtin_memcpy(&value,p,{extent}); {extra} return 0;
}}
"""
    build_api(tmp_path, guest, native, signature)
    return invoke(tmp_path, "check", "--implementation")


@pytest.mark.parametrize(
    "local,extent",
    [
        ("unsigned short value[8]", "n"),
        ("unsigned value[3]", "sizeof(value)"),
        ("unsigned value[3]", "3 * sizeof(value[0])"),
    ],
)
def test_scalar_storage_does_not_assign_schema_to_guest_bytes(tmp_path, local, extent):
    report = run_copy(tmp_path, "unsigned char", local, extent)
    assert report["imports"][0]["status"] == "verified", report


@pytest.mark.parametrize(
    "edit,signature,expected",
    [("", "(*~)i", "verified"), ("n /= 2;", "(*~)i", "unverified"), ("", "(*i)i", "unverified")],
)
def test_record_extent_is_only_the_unchanged_bound_length(tmp_path, edit, signature, expected):
    report = run_copy(tmp_path, "Packet", "Packet value", "n", edit=edit, signature=signature)
    assert report["imports"][0]["status"] == expected, report


@pytest.mark.parametrize("count,expected", [(3, "verified"), (4, "unverified")])
def test_scalar_array_extent_is_bounded_by_actual_array(tmp_path, count, expected):
    report = run_copy(tmp_path, "unsigned", "unsigned value[3]", f"{count} * sizeof(value[0])")
    assert report["imports"][0]["status"] == expected, report


@pytest.mark.parametrize("extent", ["(unsigned short)n", "other_n"])
def test_record_copy_cannot_borrow_a_different_or_truncated_length(tmp_path, extent):
    guest = """
typedef struct { unsigned tag, value; } Packet;
__attribute__((import_module("env"),import_name("api"))) extern int raw(unsigned,unsigned,unsigned,unsigned);
int send(Packet *p,unsigned n,void *other,unsigned other_n) {return raw((unsigned)p,n,(unsigned)other,other_n);}
int run(void) { Packet p={0}; char other[8]; return send(&p,sizeof(p),other,sizeof(other)); }
"""
    native = f"""
typedef struct {{ unsigned tag, value; }} Packet;
int wrap(wasm_exec_env_t e,const void *p,unsigned n,void *other,unsigned other_n) {{
 Packet value; __builtin_memcpy(&value,p,{extent}); return other != 0;
}}
"""
    build_api(tmp_path, guest, native, "(*~*~)i")
    assert invoke(tmp_path, "check", "--implementation")["imports"][0]["status"] == "unverified"


def test_byte_pair_copy_with_oversized_array_extent_stays_unverified(tmp_path):
    report = run_copy(tmp_path, "unsigned char", "unsigned value[3]", "4 * sizeof(value[0])")
    assert report["imports"][0]["status"] == "unverified", report


@pytest.mark.parametrize(
    "guard,expected",
    [
        ("", "unverified"),
        ("if (n != sizeof(value)) return -1;", "mismatch"),
        ("if (n < sizeof(value)) return -1;", "unverified"),
    ],
)
def test_dynamic_copy_cannot_prove_layout_difference_without_size_guard(tmp_path, guard, expected):
    guest = """
typedef struct {unsigned tag,value;} Packet;
__attribute__((import_module("env"),import_name("api"))) extern int raw(unsigned,unsigned);
int send(Packet *p,unsigned n){return raw((unsigned)p,n);}
int run(void){Packet p={0};return send(&p,sizeof(p));}
"""
    native = f"""
typedef struct {{unsigned tag,value,extra;}} Other;
int wrap(wasm_exec_env_t e,const void *p,unsigned n){{Other value;{guard}__builtin_memcpy(&value,p,n);return 0;}}
"""
    build_api(tmp_path, guest, native, "(*~)i")
    report = invoke(tmp_path, "check", "--implementation")
    assert report["imports"][0]["status"] == expected, report


def test_negative_array_count_remains_unverified(tmp_path):
    report = run_copy(tmp_path, "unsigned char", "unsigned value[3]", "-1 * sizeof(value[0])")
    assert report["imports"][0]["status"] == "unverified", report


def test_copy_within_rejected_guard_is_not_dominated_by_it(tmp_path):
    guest = """
typedef struct {unsigned tag,value;} Packet;
__attribute__((import_module("env"),import_name("api"))) extern int raw(unsigned,unsigned);
int send(Packet *p,unsigned n){return raw((unsigned)p,n);}
int run(void){Packet p={0};return send(&p,sizeof(p));}
"""
    native = """
typedef struct {unsigned tag,value,extra;} Other;
int wrap(wasm_exec_env_t e,const void *p,unsigned n){
 Other value;
 if(n != sizeof(value)) return __builtin_memcpy(&value,p,n) != 0;
 return 0;
}
"""
    build_api(tmp_path, guest, native, "(*~)i")
    report = invoke(tmp_path, "check", "--implementation")
    assert report["imports"][0]["status"] == "unverified", report


def test_goto_cannot_bypass_the_copy_extent_guard(tmp_path):
    guest = """
typedef struct {unsigned tag,value;} Packet;
__attribute__((import_module("env"),import_name("api"))) extern int raw(unsigned,unsigned);
int send(Packet *p,unsigned n){return raw((unsigned)p,n);}
int run(void){Packet p={0};return send(&p,sizeof(p));}
"""
    native = """
typedef struct {unsigned tag,value,extra;} Other;
int wrap(wasm_exec_env_t e,const void *p,unsigned n){
 Other value;
 goto copy;
 if(n != sizeof(value)) return -1;
copy:
 __builtin_memcpy(&value,p,n);
 return 0;
}
"""
    build_api(tmp_path, guest, native, "(*~)i")
    report = invoke(tmp_path, "check", "--implementation")
    assert report["imports"][0]["status"] == "unverified", report
