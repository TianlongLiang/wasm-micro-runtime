"""Declaration discovery omits optional native implementation observations."""

import json
import shutil

import pytest

from utils.compiler.discovery import read_units
from utils.compiler.llvm import extract

from ..ast_helpers import NATIVE_SYMBOLS

CODE = NATIVE_SYMBOLS + """
typedef struct { unsigned tag, value; } Packet;
typedef struct { unsigned short tag, flag; unsigned value; } Legacy;
int wrap(void *env, const Packet *p) { return ((const Legacy *)p)->flag; }
static NativeSymbol table[]={{"api",wrap,"(*)i",0}};
void install(void) { wasm_runtime_register_natives("env",table,1); }
"""


@pytest.mark.parametrize("compiler", ["clang", "gcc"])
@pytest.mark.parametrize("implementation", [False, True])
def test_selected_driver_controls_implementation_observations(tmp_path, compiler, implementation):
    source = tmp_path / "native.c"
    source.write_text(CODE)
    database = tmp_path / "compile_commands.json"
    database.write_text(
        json.dumps(
            [
                dict(
                    file=str(source),
                    directory=str(tmp_path),
                    arguments=[shutil.which(compiler), "-c", str(source), "-o", "native.o"],
                )
            ]
        )
    )
    (unit,) = read_units(database, "native", implementation=implementation)
    assert unit["implementation_analysis"] == implementation
    function = next(f for f in unit["functions"] if f["name"] == "wrap")
    assert ("memory_evidence" in function) == implementation
    if implementation:
        assert any(e["kind"] == "typed_reinterpretation" for e in function["memory_evidence"])
    assert unit["registration_calls"][0]["table"] == "table"
    assert {r["name"] for r in unit["records"]} >= {"Packet", "Legacy"}
    assert all(
        ("referenced" in field) == implementation
        for record in unit["records"]
        for field in record["fields"]
    )


def test_default_discovery_uses_declared_contract_only(tmp_path):
    source = tmp_path / "native.c"
    source.write_text(CODE)
    database = tmp_path / "compile_commands.json"
    database.write_text(
        json.dumps(
            [
                dict(
                    file=str(source),
                    directory=str(tmp_path),
                    arguments=[shutil.which("clang"), "-c", str(source), "-o", "native.o"],
                )
            ]
        )
    )
    (unit,) = read_units(database, "native")
    assert not unit["implementation_analysis"]
    assert all("memory_evidence" not in f for f in unit["functions"])


def test_guest_declarations_retain_inline_facade(tmp_path):
    source = tmp_path / "guest.c"
    source.write_text("""
typedef struct {unsigned value;} Packet;
__attribute__((import_module("port"),import_name("read"))) extern int raw(unsigned);
static int typed(Packet *p) {return raw((unsigned)p);}
int run(void) {Packet p={0};return typed(&p);}
""")
    unit = extract("guest-declarations", source, ["--target=wasm32", "-std=c11"])
    assert not unit["implementation_analysis"]
    facade = next(f for f in unit["functions"] if f["name"] == "typed")
    assert facade["forwarding_import"]["field"] == "read"
    assert all("memory_evidence" not in f for f in unit["functions"])


@pytest.mark.parametrize("implementation", [False, True])
def test_old_extractor_requires_rebuild_for_explicit_scope(tmp_path, monkeypatch, implementation):
    tool = tmp_path / "old-extractor"
    tool.write_text('#!/bin/sh\necho \'{"version":1,"functions":[],"records":[]}\'\n')
    tool.chmod(0o755)
    source = tmp_path / "native.c"
    source.write_text(CODE)
    from utils.compiler import llvm

    monkeypatch.setenv("WAMR_API_EXTRACTOR", str(tool))
    with pytest.raises(ValueError, match="[Rr]ebuild"):
        llvm.extract("native", source, implementation=implementation)


@pytest.mark.parametrize("implementation", [False, True])
def test_preprocessed_clang_input_preserves_requested_scope(tmp_path, implementation):
    source = tmp_path / "native.i"
    source.write_text(CODE)
    database = tmp_path / "compile_commands.json"
    database.write_text(
        json.dumps(
            [
                dict(
                    file=str(source),
                    directory=str(tmp_path),
                    arguments=[shutil.which("clang"), "-c", str(source), "-o", "native.o"],
                )
            ]
        )
    )
    (unit,) = read_units(database, "native", implementation=implementation)
    assert unit["implementation_analysis"] == implementation
    assert unit["registration_calls"][0]["table"] == "table"
    assert all(("memory_evidence" in f) == implementation for f in unit["functions"])


def test_direct_extraction_defaults_to_declarations(tmp_path):
    source = tmp_path / "test.c"
    source.write_text(CODE)
    unit = extract("native", source, ["-std=c11"])
    assert unit["implementation_analysis"] is False
    assert all("memory_evidence" not in f for f in unit["functions"])
