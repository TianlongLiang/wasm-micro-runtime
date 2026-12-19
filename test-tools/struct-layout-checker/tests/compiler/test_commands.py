"""Command replay preserves definitions and leaves existing outputs untouched."""
import json
import subprocess

import pytest

from utils.compiler.commands import commands
from utils.compiler.probe import measure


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
    before = set(tmp_path.iterdir())
    (command,) = commands(database)
    assert option not in command.flags
    assert measure(
        command.compiler, command.source, command.flags, command.cwd, ["sizeof(struct Data)"]
    )[1] == [4]
    assert set(tmp_path.iterdir()) == before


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
    entry = {"directory": folder, "file": folder + "/app.c",
             "arguments": ["ccac", "-I" + folder + "/Inc", "-I" + folder + "2/Inc"]}
    result = map_paths(entry, parse_mappings([f"c:/{option}=/work/src"]))
    assert result["directory"] == "/work/src"
    assert result["file"] == "/work/src/app.c"
    assert result["arguments"] == ["ccac", "-I/work/src/Inc", "-I" + folder + "2/Inc"]
