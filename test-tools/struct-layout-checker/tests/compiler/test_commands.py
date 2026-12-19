"""Command replay preserves definitions and leaves existing outputs untouched."""

import json
import subprocess

import pytest

from utils.compiler.commands import commands
from utils.compiler.path_mapping import source_position
from utils.compiler.probe import measure


@pytest.mark.parametrize(
    "change",
    [
        {"file": None},
        {"directory": False},
        {"arguments": "clang -c api.c"},
        {"arguments": ["clang", None, "api.c"]},
        {"arguments": [], "command": None},
    ],
)
def test_malformed_compilation_entry_is_an_input_error(tmp_path, change):
    path = tmp_path / "compile_commands.json"
    entry = {"file": "api.c", "directory": str(tmp_path), "arguments": ["clang", "-c", "api.c"]}
    path.write_text(json.dumps([entry, dict(entry, **change)]))
    with pytest.raises(ValueError, match=r"compile_commands.json.*entry 2"):
        commands(path)


@pytest.mark.parametrize("name", ["-save-stats", "--save-stats", "-save-temps", "--save-temps"])
@pytest.mark.parametrize("suffix", ["", "=cwd", "=obj"])
def test_auxiliary_files_are_suppressed_in_probes(tmp_path, name, suffix):
    option = name + suffix

    source = tmp_path / "api.c"
    source.write_text("struct Data { int x; };")
    database = tmp_path / "compile_commands.json"
    database.write_text(
        json.dumps(
            [
                {
                    "directory": str(tmp_path),
                    "file": str(source),
                    "arguments": ["clang", option, "-c", str(source), "-o", "api.o"],
                }
            ]
        )
    )
    (tmp_path / "wamr_probe_existing.i").write_bytes(b"existing build output")
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    (command,) = commands(database)
    assert option not in command.flags
    for _ in range(2):
        assert measure(
            command.compiler,
            command.input_name,
            command.flags,
            command.cwd,
            ["sizeof(struct Data)"],
        )[1] == [4]
        assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before


@pytest.mark.parametrize("action", ["add", "set"])
def test_explicit_diagnostic_file_output_is_rejected(tmp_path, action):
    source = tmp_path / "api.c"
    source.write_text("int x;")
    database = tmp_path / "compile_commands.json"
    database.write_text(
        json.dumps(
            [
                {
                    "directory": str(tmp_path),
                    "file": str(source),
                    "arguments": [
                        "gcc",
                        f"-fdiagnostics-{action}-output=json:dest=report.json",
                        "-c",
                        str(source),
                        "-o",
                        "api.o",
                    ],
                }
            ]
        )
    )
    with pytest.raises(ValueError, match="cannot replay"):
        commands(database)


def test_windows_paths_are_mapped_without_changing_define_values(tmp_path):
    source = tmp_path / "api.c"
    source.write_text("int x;")
    database = tmp_path / "compile_commands.json"
    arguments = [
        r"C:\tool\ccac.exe",
        "-D",
        r"SEP=a\b",
        "-I",
        r"c:\SRC\inc",
        r"-idirafterC:\src\after",
        "-isysroot",
        r"C:\src\sys",
        r"-BC:\src\bin",
        "-c",
        r"c:\src\api.c",
        "-o",
        "api.o",
    ]
    database.write_text(
        json.dumps([{"directory": r"c:\src", "file": r"c:\src\api.c", "arguments": arguments}])
    )
    (command,) = commands(database, path_maps=[f"C:/src={tmp_path}", "C:/tool=/local/tools"])
    assert command.compiler == "/local/tools/ccac.exe"
    assert command.source == source
    assert command.flags == [
        "-D",
        r"SEP=a\b",
        "-I",
        str(tmp_path / "inc"),
        "-idirafter" + str(tmp_path / "after"),
        "-isysroot",
        str(tmp_path / "sys"),
        "-B" + str(tmp_path / "bin"),
    ]


def test_windows_command_handles_quoted_paths_ending_with_separator(tmp_path):
    source = tmp_path / "api.c"
    source.write_text("int x;")
    args = [
        r"C:\tool\ccac.exe",
        "-I",
        "C:\\src\\SDK inc\\",
        "-D",
        r"SEP=a\b",
        "-c",
        r"C:\src\api.c",
        "-o",
        "api.o",
    ]
    database = tmp_path / "compile_commands.json"
    database.write_text(
        json.dumps(
            [
                {
                    "directory": r"C:\src",
                    "file": r"C:\src\api.c",
                    "command": subprocess.list2cmdline(args),
                }
            ]
        )
    )
    (command,) = commands(database, path_maps=[f"C:/src={tmp_path}", "C:/tool=/local/tools"])
    assert command.flags == ["-I", str(tmp_path / "SDK inc") + "/", "-D", r"SEP=a\b"]


def test_posix_mapping_remains_case_sensitive(tmp_path):
    source = tmp_path / "api.c"
    source.write_text("int x;")
    database = tmp_path / "compile_commands.json"
    database.write_text(
        json.dumps(
            [
                {
                    "directory": str(tmp_path),
                    "file": str(source),
                    "arguments": [
                        "gcc",
                        "-I/SDK/include",
                        "-I/sdk/include",
                        "-c",
                        str(source),
                        "-o",
                        "api.o",
                    ],
                }
            ]
        )
    )
    (command,) = commands(database, path_maps=["/SDK=/mapped"])
    assert command.flags == ["-I/mapped/include", "-I/sdk/include"]


def test_windows_unclosed_quote_is_rejected(tmp_path):
    database = tmp_path / "compile_commands.json"
    database.write_text(
        json.dumps(
            [
                {
                    "directory": r"C:\src",
                    "file": r"C:\src\api.c",
                    "command": 'clang -I "C:\\src\\include -c api.c',
                }
            ]
        )
    )
    with pytest.raises(ValueError, match="unterminated quote"):
        commands(database, path_maps=[f"C:/src={tmp_path}"])


def test_windows_drive_root_matches_case_insensitively(tmp_path):
    source = tmp_path / "demo.c"
    source.write_text("int demo;")
    db = tmp_path / "compile_commands.json"
    db.write_text(
        json.dumps(
            [{"directory": "c:/", "file": "c:/demo.c", "arguments": ["ccac", "-c", "c:/demo.c"]}]
        )
    )
    (command,) = commands(db, path_maps=[f"C:/={tmp_path}"])
    assert command.source == source


@pytest.mark.parametrize("recorded,option", [("Straße", "STRASSE"), ("STRASSE", "Straße")])
def test_windows_path_map_preserves_suffix_when_casefold_expands(recorded, option):
    from utils.compiler.path_mapping import map_paths, parse_mappings

    folder = f"C:/{recorded}"
    entry = {
        "directory": folder,
        "file": folder + "/app.c",
        "arguments": ["ccac", "-I" + folder + "/Inc", "-I" + folder + "2/Inc"],
    }
    result = map_paths(entry, parse_mappings([f"c:/{option}=/work/src"]))
    assert result["directory"] == "/work/src"
    assert result["file"] == "/work/src/app.c"
    assert result["arguments"] == ["ccac", "-I/work/src/Inc", "-I" + folder + "2/Inc"]


@pytest.mark.parametrize("populated", [False, True])
@pytest.mark.parametrize("mode", ["statistics", "compilation-database"])
def test_replay_does_not_write_driver_side_reports(tmp_path, mode, populated):
    from utils.compiler.discovery import read_units
    from utils.compiler.layouts import measure_records

    source = tmp_path / "api.c"
    source.write_text("struct Data { int x; };")
    directory = tmp_path / "reports"
    directory.mkdir()
    report = directory / "stats.csv"
    if populated:
        report.write_text("original build report")
    flags = (
        ["-fproc-stat-report=" + str(report)]
        if mode == "statistics"
        else ["-gen-cdb-fragment-path", str(directory)]
    )
    db = tmp_path / "compile_commands.json"
    db.write_text(
        json.dumps(
            [
                {
                    "directory": str(tmp_path),
                    "file": "api.c",
                    "arguments": ["clang", *flags, "-c", "api.c", "-o", "api.o"],
                }
            ]
        )
    )

    def outputs():
        return {p.name: p.read_bytes() for p in directory.iterdir()}

    before = outputs()
    (unit,) = read_units(db, "native")
    key = next(r["id"] for r in unit["records"] if r["name"] == "Data")
    assert measure_records(unit, {key}, unit["_command"])[key]["size"] == 4
    assert outputs() == before


@pytest.mark.parametrize("switch", [["-x", "c"], ["-xc"]])
def test_language_is_the_one_in_effect_at_the_source(tmp_path, switch):
    from utils.compiler.discovery import read_units
    from utils.compiler.layouts import measure_records

    source = tmp_path / "generated.input"
    source.write_text("struct Data { unsigned x; };")
    args = ["clang", *switch, source.name, "-x", "none", "-c", "-o", "data.o"]
    subprocess.run(args, cwd=tmp_path, check=True)
    db = tmp_path / "compile_commands.json"
    db.write_text(
        json.dumps([{"directory": str(tmp_path), "file": source.name, "arguments": args}])
    )
    (unit,) = read_units(db, "native")
    key = next(r["id"] for r in unit["records"] if r["name"] == "Data")
    assert measure_records(unit, {key}, unit["_command"])[key]["size"] == 4


def test_replay_rejects_multiple_inputs_without_mistaking_forced_includes(tmp_path):
    db = tmp_path / "compile_commands.json"
    for name in ("forced.c", "first.c", "other.c"):
        (tmp_path / name).write_text("int x;")
    entry = {
        "directory": str(tmp_path),
        "file": "first.c",
        "arguments": ["clang", "-include", "forced.c", "-c", "first.c"],
    }
    db.write_text(json.dumps([entry]))
    assert commands(db)[0].flags == ["-include", "forced.c"]
    entry["arguments"].extend(["-x", "c", "other.c"])
    db.write_text(json.dumps([entry]))
    with pytest.raises(ValueError, match="multiple inputs"):
        commands(db)


def test_process_statistics_switches_are_never_replayed(tmp_path):
    db = tmp_path / "compile_commands.json"
    db.write_text(
        json.dumps(
            [
                {
                    "directory": str(tmp_path),
                    "file": "api.c",
                    "arguments": [
                        "clang",
                        "-fproc-stat-report",
                        "-fproc-stat-reportstats.csv",
                        "-c",
                        "api.c",
                    ],
                }
            ]
        )
    )
    assert not commands(db)[0].flags


@pytest.mark.parametrize("compiler", ["clang", "gcc"])
def test_analysis_preserves_source_locations_when_build_disables_line_markers(tmp_path, compiler):
    from utils.compiler.discovery import read_units

    header = tmp_path / "payload.h"
    header.write_text("struct Payload { unsigned value; };\n")
    source = tmp_path / "api.c"
    source.write_text('#include "payload.h"\n')
    args = [compiler, "-P", "-c", source.name, "-o", "api.o"]
    subprocess.run(args, cwd=tmp_path, check=True)
    db = tmp_path / "compile_commands.json"
    db.write_text(
        json.dumps([{"directory": str(tmp_path), "file": source.name, "arguments": args}])
    )
    (unit,) = read_units(db, "native")
    record = next(r for r in unit["records"] if r["name"] == "Payload")
    assert source_position(unit, record["location"]) == (header, "1", "8")


@pytest.mark.parametrize("mode", ["native", "guest"])
def test_clang_discovery_uses_the_recorded_drivers_preprocessor(tmp_path, mode):
    from utils.compiler.discovery import read_units

    # Simulate a distribution-specific builtin, without requiring a second LLVM.
    driver = tmp_path / "driver"
    driver.write_text('#!/bin/sh\nexec clang -DDEMO_DRIVER=1 "$@"\n')
    driver.chmod(0o755)
    (tmp_path / "config.h").write_text("struct Header { int x; };\n")
    source = tmp_path / "api.c"
    source.write_text("""
#if DEMO_DRIVER
#define WASM_ENABLE_REF_TYPES 1
typedef long long Value;
#else
#define WASM_ENABLE_REF_TYPES 0
typedef int Value;
#endif
#ifdef __wasm__
__attribute__((import_module("svc"), import_name("demo")))
#endif
extern Value demo(struct Header *p);
""")
    flags = ["--target=wasm32"] if mode == "guest" else []
    args = [
        str(driver),
        *flags,
        "-Werror",
        "-I.",
        "-include",
        "config.h",
        "-c",
        source.name,
        "-o",
        "api.o",
    ]
    subprocess.run(args, cwd=tmp_path, check=True)
    db = tmp_path / "compile_commands.json"
    db.write_text(
        json.dumps([{"directory": str(tmp_path), "file": source.name, "arguments": args}])
    )
    (unit,) = read_units(db, mode)
    demo = next(f for f in unit["functions"] if f["name"] == "demo")
    assert demo["result"]["size"] == 8
    assert source_position(unit, demo["location"])[0] == source
    if mode == "native":
        assert unit["feature_macros"]["WASM_ENABLE_REF_TYPES"] == 1
    else:
        assert (demo["module"], demo["field"]) == ("svc", "demo")
