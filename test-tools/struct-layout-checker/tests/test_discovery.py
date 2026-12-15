"""Compatibility source mode uses real NativeSymbol declarations."""
from discovery import discover_structs


def test_macro_typedef_and_transitive_header(tmp_path):
    (tmp_path / "record.h").write_text("typedef struct Record { int field; } Payload;")
    (tmp_path / "types.h").write_text('#include "record.h"')
    src = tmp_path / "src.c"
    src.write_text("""
#include "types.h"
#include "lib_export.h"
static int wrapper(void *env, const Payload *p, void *data) { return 0; }
#define ENTRY(name) { #name, (void *)&wrapper, "(**)i", NULL }
NativeSymbol symbols[] = { ENTRY(real) };
#if 0
NativeSymbol fake[] = {{"fake", wrapper, "(**)i", NULL}};
#endif
""")
    records, unknown = discover_structs(src, [])
    assert [r["struct_name"] for r in records] == ["Record"]
    assert records[0]["header_path"] == str(tmp_path / "record.h")
    assert records[0]["from_export"] == "real"
    assert [u["param_idx"] for u in unknown] == [1]
