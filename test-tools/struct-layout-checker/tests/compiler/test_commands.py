"""Command replay preserves definitions and leaves existing outputs untouched."""

import json
import subprocess

import pytest

from utils.compiler.commands import commands, replay_scope
from utils.compiler.discovery import read_units
from utils.compiler.layouts import measure_records
from utils.compiler.path_mapping import source_position
from utils.compiler.probe import measure


def _database(tmp_path, arguments, source="api.c"):
    path = tmp_path / "compile_commands.json"
    entry = {"directory": str(tmp_path), "file": str(source), "arguments": arguments}
    path.write_text(json.dumps([entry]))
    return path


@pytest.mark.parametrize("compiler", ["gcc", "clang"])
@pytest.mark.parametrize(
    "option", ["--write-user-dependencies", "--write-dependencies", "--user-dependencies"]
)
def test_long_dependency_aliases_leave_build_outputs_untouched(tmp_path, compiler, option):
    (tmp_path / "api.c").write_text("struct Data { unsigned value; };")
    dependency = tmp_path / "deps.d"
    dependency.write_text("original dependencies")
    db = _database(tmp_path, [compiler, option, "-MF", "deps.d", "-c", "api.c", "-o", "api.o"])
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    (command,) = commands(db)
    assert command.flags == []
    assert measure(
        command.compiler, command.input_name, command.flags, command.cwd, ["sizeof(struct Data)"]
    )[1] == [4]
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before


@pytest.mark.parametrize(
    "flag", ["-Humake", "-Hmake", "-Hdepend=deps.d", "-Hmakeof=deps.d", "-Hnocopyr"]
)
def test_ccac_known_output_options_are_removed(tmp_path, flag):
    db = _database(tmp_path, ["ccac", flag, "-arcv2hs", "-c", "api.c"])
    assert commands(db)[0].flags == ([flag, "-arcv2hs"] if flag == "-Hnocopyr" else ["-arcv2hs"])


@pytest.mark.parametrize(
    "flag",
    [
        "-Hkeepasm=output.s",
        "-Hkeeptmp",
        "-Hbatch=commands",
    ],
)
def test_ccac_side_outputs_fail_before_launching_the_compiler(tmp_path, flag):
    db = _database(tmp_path, ["ccac", flag, "-c", "api.c"])
    with pytest.raises(ValueError, match="cannot replay"):
        commands(db)


def test_gcc_header_trace_option_is_preserved(tmp_path):
    db = _database(tmp_path, ["gcc", "-H", "-c", "api.c"])
    assert commands(db)[0].flags == ["-H"]


@pytest.mark.parametrize("flag", ["-flto", "-flto=thin"])
def test_ccac_lto_has_a_specific_input_diagnostic(tmp_path, flag):
    db = _database(tmp_path, ["ccac", flag, "-c", "api.c"])
    with pytest.raises(ValueError, match="ccac LTO preprocessing"):
        commands(db)


@pytest.mark.parametrize(
    "option",
    [
        "-Wa,--fatal-warnings",
        "-Wa,--noexecstack,--fatal-warnings",
        "-ftime-trace",
        "-ftime-trace=trace.json",
        "-fprofile-generate",
        "-fprofile-generate=profiles",
        "-fprofile-instr-generate=demo.profraw",
    ],
)
@pytest.mark.parametrize("compiler", ["clang", "gcc"])
def test_diagnostic_and_instrumentation_options_do_not_write_files(tmp_path, option, compiler):
    (tmp_path / "api.c").write_text("struct Data { unsigned value; };")
    db = _database(tmp_path, [compiler, option, "-c", "api.c", "-o", "api.o"])
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    (command,) = commands(db)
    assert command.flags == []
    assert measure(
        command.compiler, command.input_name, command.flags, command.cwd, ["sizeof(struct Data)"]
    )[1] == [4]
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before


@pytest.mark.parametrize(
    "option",
    [
        "-Wa,-al=listing.txt",
        "-Wa,--MD,deps.d",
        "-Wa,@options",
        "-Wp,@options",
        "-Wp,-I,@options",
        "-Wp,-D,@options",
        "-Wp,-include,other.h",
        "-Wa,--unknown",
    ],
)
def test_forwarded_options_with_side_outputs_or_unknown_meaning_are_rejected(tmp_path, option):
    db = _database(tmp_path, ["gcc", option, "-c", "api.c"])
    with pytest.raises(ValueError, match="cannot replay"):
        commands(db)


@pytest.mark.parametrize(
    "option", ["-Wp,-DWIDE=1,-UOLD,-Iincludes", "-Wp,-D,WIDE=1,-U,OLD,-I,includes"]
)
def test_forwarded_preprocessor_options_preserve_the_measured_layout(tmp_path, option):
    (tmp_path / "includes").mkdir()
    (tmp_path / "includes" / "api.h").write_text("struct Data { char bytes[WIDE + 7]; };\n")
    (tmp_path / "api.c").write_text('#include "api.h"\n#ifdef OLD\n#error old mode\n#endif\n')
    db = _database(tmp_path, ["gcc", "-DOLD", option, "-c", "api.c"])
    (command,) = commands(db)
    assert not any(f.startswith("-Wp,") for f in command.flags)
    assert measure(
        command.compiler, command.input_name, command.flags, command.cwd, ["sizeof(struct Data)"]
    )[1] == [8]


@pytest.mark.parametrize("option", ["-Wp,-D", "-Wp,-U", "-Wp,-I"])
def test_forwarded_preprocessor_option_needs_an_operand(tmp_path, option):
    db = _database(tmp_path, ["gcc", option, "-c", "api.c"])
    with pytest.raises(ValueError, match="missing argument"):
        commands(db)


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
def test_auxiliary_output_flags_are_filtered(tmp_path, name, suffix):
    db = _database(tmp_path, ["clang", name + suffix, "-c", "api.c", "-o", "api.o"])
    assert commands(db)[0].flags == []


def test_repeated_probes_leave_existing_outputs_untouched(tmp_path):
    (tmp_path / "api.c").write_text("struct Data { int x; };")
    database = _database(tmp_path, ["clang", "--save-temps", "-c", "api.c", "-o", "api.o"])
    (tmp_path / "wamr_probe_existing.i").write_bytes(b"existing build output")
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    (command,) = commands(database)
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
    option = f"-fdiagnostics-{action}-output=json:dest=report.json"
    database = _database(tmp_path, ["gcc", option, "-c", "api.c", "-o", "api.o"])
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
    args = ["gcc", "-I/SDK/include", "-I/sdk/include", "-c", "api.c", "-o", "api.o"]
    database = _database(tmp_path, args)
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
    db = _database(tmp_path, ["clang", *flags, "-c", "api.c", "-o", "api.o"])

    def outputs():
        return {p.name: p.read_bytes() for p in directory.iterdir()}

    before = outputs()
    (unit,) = read_units(db, "native")
    key = next(r["id"] for r in unit["records"] if r["name"] == "Data")
    assert measure_records(unit, {key}, unit["_command"])[key]["size"] == 4
    assert outputs() == before


@pytest.mark.parametrize("switch", [["-x", "c"], ["-xc"]])
def test_language_is_the_one_in_effect_at_the_source(tmp_path, switch):
    source = tmp_path / "generated.input"
    source.write_text("struct Data { unsigned x; };")
    args = ["clang", *switch, source.name, "-x", "none", "-c", "-o", "data.o"]
    subprocess.run(args, cwd=tmp_path, check=True)
    db = _database(tmp_path, args, source.name)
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
    db = _database(
        tmp_path, ["clang", "-fproc-stat-report", "-fproc-stat-reportstats.csv", "-c", "api.c"]
    )
    assert not commands(db)[0].flags


@pytest.mark.parametrize("compiler", ["clang", "gcc"])
def test_analysis_preserves_source_locations_when_build_disables_line_markers(tmp_path, compiler):
    header = tmp_path / "payload.h"
    header.write_text("struct Payload { unsigned value; };\n")
    source = tmp_path / "api.c"
    source.write_text('#include "payload.h"\n')
    args = [compiler, "-P", "-c", source.name, "-o", "api.o"]
    subprocess.run(args, cwd=tmp_path, check=True)
    db = _database(tmp_path, args, source.name)
    (unit,) = read_units(db, "native")
    record = next(r for r in unit["records"] if r["name"] == "Payload")
    assert source_position(unit, record["location"]) == (header, "1", "8")


@pytest.mark.parametrize("mode", ["native", "guest"])
def test_clang_discovery_uses_the_recorded_drivers_preprocessor(tmp_path, mode):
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
    db = _database(tmp_path, args, source.name)
    (unit,) = read_units(db, mode)
    demo = next(f for f in unit["functions"] if f["name"] == "demo")
    assert demo["result"]["size"] == 8
    assert source_position(unit, demo["location"])[0] == source
    if mode == "native":
        assert unit["feature_macros"]["WASM_ENABLE_REF_TYPES"] == 1
    else:
        assert (demo["module"], demo["field"]) == ("svc", "demo")


def test_complete_vendor_command_preserves_target_options_and_existing_files(tmp_path):
    driver = tmp_path / "ccac"
    driver.write_text("""#!/usr/bin/env python3
import json, pathlib, subprocess, sys
args = sys.argv[1:]
target = ["-HL", "-Hnosdata", "-Hoff=Stackcheck_alloca", "-Hnocrt",
          "-Hnoarcexlib", "-Hno_default_include", "-Hld_cycles=1", "-Hnocopyr",
          "-Htarget_variant=demo"]
if not all(flag in args for flag in target):
    sys.exit(9)
if any(flag.startswith(("-Humake", "-Hmake", "-Hdepend=", "-Hmakeof=")) for flag in args):
    pathlib.Path("unexpected.d").write_text("replay output")
    sys.exit(10)
sys.exit(subprocess.call(["gcc", *[arg for arg in args if arg not in target]]))
""")
    driver.chmod(0o755)
    source = tmp_path / "api.c"
    source.write_text("struct Data { unsigned value; };")
    flags = [
        "-HL",
        "-Hnosdata",
        "-Hoff=Stackcheck_alloca",
        "-Hnocrt",
        "-Hnoarcexlib",
        "-Hno_default_include",
        "-Hld_cycles=1",
        "-Hnocopyr",
        "-Htarget_variant=demo",
        "-std=c17",
        "-Werror",
        "-DDEMO_ABI=1",
        "-O2",
        "-Humake",
        "-Hmake",
        "-Hdepend=deps.d",
        "-Hmakeof=existing.d",
    ]
    deps = tmp_path / "existing.d"
    deps.write_text("preserve existing dependencies")
    db = _database(tmp_path, [str(driver), *flags, "-c", "api.c", "-o", "api.o"])
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    (command,) = commands(db)
    assert command.flags == flags[:-4]
    assert measure(
        command.compiler, command.input_name, command.flags, command.cwd, ["sizeof(struct Data)"]
    )[1] == [4]
    assert before == {p.name: p.read_bytes() for p in tmp_path.iterdir()}


@pytest.mark.parametrize("flag", ["-Hkeepasm", "-Hkeepasm=out.s", "-Hkeeptmp=1", "-Hbatch"])
def test_vendor_output_option_near_variants_are_rejected(tmp_path, flag):
    db = _database(tmp_path, ["ccac", "-HL", flag, "-c", "api.c"])
    with pytest.raises(ValueError, match="cannot replay"):
        commands(db)


@pytest.mark.parametrize(
    "flag",
    [
        "-Wp,-MD,deps.d",
        "-Wp,-MMD,deps.d",
        "-Wp,-MD,deps.d,-DCOUNT=8",
        "-Wp,-MMD,deps.d,-MT,obj,-MP,-DCOUNT=8",
    ],
)
def test_forwarded_dependency_output_is_removed_without_losing_macros(tmp_path, flag):
    (tmp_path / "api.c").write_text("struct Data { char data[COUNT]; };")
    deps = tmp_path / "deps.d"
    deps.write_text("existing dependencies")
    db = _database(tmp_path, ["gcc", "-DCOUNT=4", flag, "-c", "api.c"])
    (command,) = commands(db)
    assert command.flags == ["-DCOUNT=4"] + (["-DCOUNT=8"] if "COUNT=8" in flag else [])
    assert measure(
        command.compiler, command.input_name, command.flags, command.cwd, ["sizeof(struct Data)"]
    )[1] == ([8] if "COUNT=8" in flag else [4])
    assert deps.read_text() == "existing dependencies"
    assert {p.name for p in tmp_path.iterdir()} == {"api.c", "deps.d", "compile_commands.json"}


@pytest.mark.parametrize("flag", ["-Wp,-MD", "-Wp,-MMD", "-Wp,-MT"])
def test_forwarded_dependency_destination_is_required(tmp_path, flag):
    db = _database(tmp_path, ["gcc", flag, "-c", "api.c"])
    with pytest.raises(ValueError, match="missing argument"):
        commands(db)


def test_replay_overrides_precede_builtins_and_are_scoped(tmp_path):
    db = _database(tmp_path, ["ccac", "-Hkeepasm=out.s", "-Wa,--custom", "-HL", "-c", "api.c"])
    with pytest.raises(ValueError, match="--replay-drop=.*--replay-keep="):
        commands(db)
    with replay_scope(keep=["-Hkeepasm=out.s"], drop=["-Wa,--custom", "-HL"]):
        assert commands(db)[0].flags == ["-Hkeepasm=out.s"]
    with pytest.raises(ValueError, match="--replay-"):
        commands(db)


def test_replay_keep_preserves_assembler_option_for_real_probe(tmp_path):
    (tmp_path / "api.c").write_text("struct Data { unsigned value; };")
    db = _database(tmp_path, ["gcc", "-Wa,--gdwarf-5", "-c", "api.c"])
    with replay_scope(keep=["-Wa,--gdwarf-5"]):
        (command,) = commands(db)
        assert command.flags == ["-Wa,--gdwarf-5"]
        assert measure(
            command.compiler,
            command.input_name,
            command.flags,
            command.cwd,
            ["sizeof(struct Data)"],
        )[1] == [4]


@pytest.mark.parametrize("keep,drop", [(["-Wa,--x"], ["-Wa,--x"]), (["api.c"], []), ([], [""])])
def test_replay_override_errors_are_explicit(keep, drop):
    with pytest.raises(ValueError, match="replay-"):
        with replay_scope(keep, drop):
            pass


def test_dropping_a_paired_option_removes_its_operand(tmp_path):
    db = _database(tmp_path, ["gcc", "-include", "missing.h", "-D", "VALUE=1", "-c", "api.c"])
    with replay_scope(drop=["-include"]):
        assert commands(db)[0].flags == ["-D", "VALUE=1"]


@pytest.mark.parametrize("compiler", ["clang", "gcc"])
@pytest.mark.parametrize("option", ["-Wp,-IC:/demo/include", "-Wp,-I,C:/demo/include"])
def test_forwarded_includes_and_definitions_keep_path_mapping_semantics(tmp_path, compiler, option):
    (tmp_path / "include").mkdir()
    (tmp_path / "include/config.h").write_text("#define COUNT 7\n")
    (tmp_path / "api.c").write_text('#include "config.h"\nstruct Data { char bytes[COUNT]; };\n')
    definition = r'-Wp,-DROOT="C:\\demo"'
    db = _database(
        tmp_path, [compiler, "-Werror", definition, option, "-c", "C:/demo/api.c"], "C:/demo/api.c"
    )
    entries = json.loads(db.read_text())
    entries[0]["directory"] = "C:/demo"
    db.write_text(json.dumps(entries))
    mappings = ["C:/demo=" + str(tmp_path)]
    (command,) = commands(db, path_maps=mappings)
    assert command.flags[1] == definition[4:]
    assert not any("C:/demo/include" in flag for flag in command.flags)
    (unit,) = read_units(db, "native", path_maps=mappings)
    assert any(record["name"] == "Data" for record in unit["records"])
    assert measure(
        command.compiler,
        command.input_name,
        command.flags,
        command.cwd,
        ["sizeof(struct Data)", "sizeof(ROOT)"],
    )[1] == [7, 8]


@pytest.mark.parametrize("decision", ["keep", "drop"])
@pytest.mark.parametrize(
    "driver,option",
    [
        ("gcc", "-foptimization-record-file=C:/demo/result.yaml"),
        ("ccac", "-Hkeepasm=C:/demo/result.s"),
    ],
)
def test_replay_overrides_match_the_original_spelling_before_mapping(
    tmp_path, decision, driver, option
):
    from utils.compiler.commands import ccac_flags

    db = _database(tmp_path, [driver, option, "-c", "C:/demo/api.c"], "C:/demo/api.c")
    entry = json.loads(db.read_text())[0]
    entry["directory"] = "C:/demo"
    db.write_text(json.dumps([entry]))
    mappings = ["C:/demo=" + str(tmp_path)]
    with pytest.raises(ValueError, match="cannot replay"):
        commands(db, path_maps=mappings)
    with replay_scope(**{decision: [option]}):
        (command,) = commands(db, path_maps=mappings)
        expected = [option.replace("C:/demo", str(tmp_path))] if decision == "keep" else []
        assert command.flags == expected
        if driver == "ccac":
            # Version-based vendor discovery filters the flags a second time.
            assert ccac_flags(command.flags, command.replay_keep) == expected


@pytest.mark.parametrize(
    "option", ["-isystem", "-iquote", "-idirafter", "-B", "-isysroot", "--sysroot"]
)
def test_dropping_a_path_option_consumes_its_directory(tmp_path, option):
    db = _database(tmp_path, ["clang", option, "discarded/include", "-DKEEP=1", "-c", "api.c"])
    with replay_scope(drop=[option]):
        assert commands(db)[0].flags == ["-DKEEP=1"]


def test_path_mapping_cannot_broaden_an_exact_override(tmp_path):
    original = "-Hkeepasm=C:/demo/result.s"
    local = "-Hkeepasm=" + str(tmp_path / "result.s")
    db = _database(tmp_path, ["ccac", original, local, "-c", "C:/demo/api.c"], "C:/demo/api.c")
    entry = json.loads(db.read_text())[0]
    entry["directory"] = "C:/demo"
    db.write_text(json.dumps([entry]))
    with replay_scope(keep=[original]):
        with pytest.raises(ValueError, match="overrides ambiguous"):
            commands(db, path_maps=["C:/demo=" + str(tmp_path)])


@pytest.mark.parametrize(
    "option",
    ["-Wa,-I.", "-Wa,--defsym,DEMO=1", "-Wa,-mrelax-relocations=no", "-Wa,--gdwarf-5"],
)
def test_additional_assembler_options_have_no_layout_effect(tmp_path, option):
    db = _database(tmp_path, ["gcc", option, "-c", "api.c"])
    assert commands(db)[0].flags == []
    with replay_scope(keep=[option]):
        assert commands(db)[0].flags == [option]
    unsafe = _database(tmp_path, ["gcc", option + ",-al=listing", "-c", "api.c"])
    with pytest.raises(ValueError, match="cannot replay"):
        commands(unsafe)


@pytest.mark.parametrize("option", ["-Hbatchnotmp", "-Hbatchnotmp=cmds.sh", "-Hnoobj", "-Hnoobj=1"])
def test_vendor_noncompiling_options_stop_before_replay(tmp_path, option):
    driver = tmp_path / "ccac"
    driver.write_text("#!/bin/sh\necho invoked > unexpected\n")
    driver.chmod(0o755)
    db = _database(
        tmp_path, [str(driver), "-HL", "-Hnosdata", option, "-c", "api.c", "-o", "api.o"]
    )
    with pytest.raises(ValueError, match="cannot replay.*replay-drop"):
        commands(db)
    assert not (tmp_path / "unexpected").exists()


@pytest.mark.parametrize("option", ["-Hbatchnotmp_other", "-Hnoobj_variant", "-Hlto", "-Hmerge"])
def test_vendor_output_rule_keeps_distinct_target_options(tmp_path, option):
    db = _database(tmp_path, ["ccac", "-HL", option, "-c", "api.c"])
    assert commands(db)[0].flags == ["-HL", option]


def test_empty_vendor_macro_output_names_the_replay_problem(tmp_path, monkeypatch):
    from utils.compiler import ccac

    source = tmp_path / "api.c"
    source.write_text("int api(void);\n")
    db = _database(tmp_path, ["ccac", "-HL", "-c", "api.c"])
    (command,) = commands(db)
    monkeypatch.setattr(ccac, "preprocess", lambda *args: ("", ""))
    with pytest.raises(ValueError, match="produced no output.*replay-drop"):
        ccac.discover(command)


@pytest.mark.parametrize(
    "option",
    ["-o", "-oapi.o", "-o=api.o", "--output", "--output=api.o", "-c", "-S", "-E", "-fsyntax-only"],
)
def test_keep_cannot_override_checker_owned_output_or_compilation(tmp_path, option):
    source = tmp_path / "api.c"
    source.write_text("int api(void);\n")
    obj = tmp_path / "api.o"
    obj.write_bytes(b"existing object")
    with pytest.raises(ValueError, match="checker-owned output or compilation"):
        with replay_scope(keep=[option]):
            pass
    assert obj.read_bytes() == b"existing object"


def test_drop_can_remove_a_build_output_option(tmp_path):
    db = _database(tmp_path, ["gcc", "-o", "api.o", "-c", "api.c"])
    with replay_scope(drop=["-o"]):
        assert commands(db)[0].flags == []


def test_keep_still_accepts_a_reviewed_nonoutput_switch(tmp_path):
    db = _database(tmp_path, ["gcc", "-Wa,-I.", "-c", "api.c"])
    with replay_scope(keep=["-Wa,-I."]):
        assert commands(db)[0].flags == ["-Wa,-I."]


@pytest.mark.parametrize("mode", ["lint", "check", "layout"])
@pytest.mark.parametrize(
    "option", ["-o", "-oapi.o", "--output=api.o", "-c", "-S", "-E", "-fsyntax-only"]
)
def test_cli_keep_rejects_output_before_any_driver_runs(tmp_path, mode, option):
    import sys
    from ..paths import TOOL_DIR

    driver = tmp_path / "compiler"
    driver.write_text("#!/bin/sh\necho invoked > invoked\necho corrupted > api.o\n")
    driver.chmod(0o755)
    source = tmp_path / "api.c"
    source.write_text("int api(void);\n")
    obj = tmp_path / "api.o"
    obj.write_bytes(b"original object bytes")
    db = _database(tmp_path, [str(driver), "-c", "api.c", "-o", "api.o"])
    command = [
        sys.executable,
        str(TOOL_DIR / "main.py"),
        mode,
        "--native-db",
        str(db),
        "--format",
        "json",
        "--replay-keep=" + option,
    ]
    if mode != "lint":
        command += ["--wasm", str(tmp_path / "api.wasm")]
    result = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 2
    report = json.loads(result.stdout)
    assert report["findings"][0]["code"] == "INPUT"
    assert "checker-owned output or compilation" in report["findings"][0]["message"]
    assert obj.read_bytes() == b"original object bytes"
    assert not (tmp_path / "invoked").exists()
