"""Copy evidence regressions from the fourth review."""

import pytest
from ..integration.cli_helpers import build_api, invoke


@pytest.mark.parametrize(
    "field,expected", [("unsigned", "verified"), ("unsigned long long", "mismatch")]
)
def test_whole_typed_copy_compares_the_private_destination(tmp_path, field, expected):
    guest = """
typedef struct { unsigned tag, value; } Packet;
__attribute__((import_module("env"),import_name("api"))) extern int raw(unsigned);
int send(Packet *p) { return raw((unsigned)p); }
int run(void) { Packet p={0}; return send(&p); }
"""
    native = f"""
typedef struct {{ unsigned tag, value; }} Packet;
typedef struct __attribute__((packed)) {{ unsigned tag; {field} value; }} Private;
int wrap(wasm_exec_env_t env,const Packet *p) {{
 Private local; __builtin_memcpy(&local,p,sizeof(local)); return (int)local.value;
}}
"""
    build_api(tmp_path, guest, native, "(*)i")
    report = invoke(tmp_path, "check", "--implementation")
    assert report["imports"][0]["status"] == expected, report
    assert not any(f["code"] == "PRIVATE_RECORD_COPY" for f in report["findings"])


@pytest.mark.parametrize("length", ["sizeof(local)", "1"])
def test_typed_record_copy_needs_complete_extent(tmp_path, length):
    guest = """
typedef struct { unsigned tag, value; } Packet;
__attribute__((import_module("env"),import_name("api"))) extern int raw(unsigned);
int send(Packet *p){return raw((unsigned)p);}
int run(void){Packet p={0};return send(&p);}
"""
    native = f"""
typedef struct {{unsigned tag,value;}} Packet;
typedef struct {{unsigned tag,value;}} Other;
int wrap(wasm_exec_env_t e,const Packet *p){{Other local;__builtin_memcpy(&local,p,{length});return 0;}}
"""
    build_api(tmp_path, guest, native, "(*)i")
    assert invoke(tmp_path, "check", "--implementation")["imports"][0]["status"] == (
        "verified" if length == "sizeof(local)" else "unverified"
    )


@pytest.mark.parametrize("offset", [False, True])
def test_scalar_copy_descends_only_through_unique_leading_records(tmp_path, offset):
    guest = f"""
typedef struct {{unsigned short tag; unsigned short count;}} Header;
typedef struct {{ {"unsigned padding;" if offset else ""} Header head; unsigned data; }} Packet;
__attribute__((import_module("env"),import_name("api"))) extern int raw(unsigned);
int send(Packet *p){{return raw((unsigned)p);}}
int run(void){{Packet p={{0}};return send(&p);}}
"""
    native = """
int wrap(wasm_exec_env_t e,const void *p){unsigned short tag;__builtin_memcpy(&tag,p,sizeof(tag));return tag;}
"""
    build_api(tmp_path, guest, native, "(*)i")
    assert invoke(tmp_path, "check", "--implementation")["imports"][0]["status"] == (
        "unverified" if offset else "verified"
    )


@pytest.mark.parametrize(
    "source,alias,expected",
    [
        ("(const void *)p", "", "verified"),
        ("bytes", "const void *bytes=p;", "verified"),
        ("(const Different *)p", "", "unverified"),
    ],
)
def test_typed_copy_casts_and_aliases_retain_conflicting_uses(tmp_path, source, alias, expected):
    guest = """
typedef struct {unsigned tag,value;} Packet;
__attribute__((import_module("env"),import_name("api"))) extern int raw(unsigned);
int send(Packet *p){return raw((unsigned)p);}
int run(void){Packet p={0};return send(&p);}
"""
    native = f"""
typedef struct {{unsigned tag,value;}} Packet;
typedef struct {{unsigned tag,value;}} Private;
typedef struct {{unsigned short tag,value;}} Different;
int wrap(wasm_exec_env_t e,const Packet *p){{Private local;{alias}__builtin_memcpy(&local,{source},sizeof(local));return 0;}}
"""
    build_api(tmp_path, guest, native, "(*)i")
    report = invoke(tmp_path, "check", "--implementation")
    assert report["imports"][0]["status"] == expected, report


def test_single_member_nested_prefix_with_equal_record_sizes(tmp_path):
    guest = """
typedef struct {unsigned tag;} Header;
typedef struct {Header head;} Packet;
__attribute__((import_module("env"),import_name("api"))) extern int raw(unsigned);
int send(Packet *p){return raw((unsigned)p);}
int run(void){Packet p={0};return send(&p);}
"""
    native = """
int wrap(wasm_exec_env_t e,const void *p){unsigned tag;__builtin_memcpy(&tag,p,sizeof(tag));return tag;}
"""
    build_api(tmp_path, guest, native, "(*)i")
    report = invoke(tmp_path, "check", "--implementation")
    assert report["imports"][0]["status"] == "verified", report
