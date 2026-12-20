"""Compiler provenance follows actual selection and records unavailable versions."""

import json
from argparse import Namespace
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from pathlib import Path

from utils.compiler.batches import native_sources
from utils.compiler.commands import Command, commands
from utils.compiler.discovery import read_units
from utils.compiler.identity import compiler_identities, identity_scope, record_compiler


def driver(tmp_path, version="Compiler release 4", code=0):
    tool = tmp_path / "ccac"
    tool.write_text(
        f"#!/bin/sh\necho query >> version_queries\necho '{version}' >&2\nexit {code}\n"
    )
    tool.chmod(0o755)
    return tool


def test_version_queries_are_shared_across_files_sides_and_workers(tmp_path):
    tool = driver(tmp_path)
    cmd = Command(str(tool), tmp_path / "api.c", [], tmp_path, recorded_compiler="D:/sdk/ccac.exe")
    with identity_scope():
        with ThreadPoolExecutor(max_workers=4) as pool:
            jobs = [
                pool.submit(copy_context().run, record_compiler, cmd, side, target)
                for side in ("native", "guest")
                for target in ("arc-ccac", "wasm32")
            ]
            for job in jobs:
                job.result()
        report = compiler_identities()
        assert len(report["native"]) == len(report["guest"]) == 1
        identity = report["native"][0]
        assert identity["executable"] == str(tool)
        assert identity["recorded_executable"] == "D:/sdk/ccac.exe"
        assert identity["mapped"] is True
        assert identity["version"] == "Compiler release 4"
        assert identity["targets"] == ["arc-ccac", "wasm32"]
        assert (tmp_path / "version_queries").read_text().splitlines() == ["query"]
    assert compiler_identities() == {"native": [], "guest": []}
    with identity_scope():
        record_compiler(cmd, "native")
    assert (tmp_path / "version_queries").read_text().splitlines() == ["query", "query"]


def test_unavailable_vendor_version_does_not_invent_a_release(tmp_path):
    tool = driver(tmp_path, "", 7)
    cmd = Command(str(tool), tmp_path / "api.c", [], tmp_path)
    with identity_scope():
        identity = record_compiler(cmd, "native")
        assert identity["version"] is None
        assert identity["mapped"] is False
        assert identity["version_error"] == "version query exited 7"


def test_path_mapping_records_both_executables_and_unmapped_control(tmp_path):
    tool = driver(tmp_path)
    source = tmp_path / "api.c"
    source.write_text("int api(void);\n")
    db = tmp_path / "commands.json"
    db.write_text(
        json.dumps(
            [
                {
                    "directory": "D:/src",
                    "file": "D:/src/api.c",
                    "arguments": ["C:/sdk/ccac.exe", "-HL", "-c", "D:/src/api.c"],
                }
            ]
        )
    )
    (cmd,) = commands(db, path_maps=["D:/src=" + str(tmp_path), "C:/sdk/ccac.exe=" + str(tool)])
    with identity_scope():
        identity = record_compiler(cmd, "native")
        assert identity["recorded_executable"] == "C:/sdk/ccac.exe"
        assert identity["executable"] == str(tool)
        assert identity["mapped"]


def test_discovery_reports_the_measured_compiler_target(tmp_path):
    source = tmp_path / "api.c"
    source.write_text("struct Payload { unsigned value; };\n")
    db = tmp_path / "commands.json"
    db.write_text(
        json.dumps(
            [
                {
                    "directory": str(tmp_path),
                    "file": str(source),
                    "arguments": ["gcc", "-c", str(source)],
                }
            ]
        )
    )
    with identity_scope():
        units = read_units(db, "native")
        (identity,) = compiler_identities()["native"]
        assert identity["recorded_executable"] == "gcc"
        assert Path(identity["executable"]).is_absolute()
        assert "Free Software Foundation" in identity["version"]
        assert identity["targets"] == [units[0]["target"]]
        assert identity["mapped"] is False


def test_portable_native_source_records_its_compiler(tmp_path):
    tool = driver(tmp_path)
    db = tmp_path / "commands.json"
    db.write_text(
        json.dumps(
            [
                {
                    "directory": str(tmp_path),
                    "file": "api.c",
                    "arguments": [str(tool), "-c", "api.c"],
                }
            ]
        )
    )
    args = Namespace(native_db=db, native_source=None, native_target=None, native_path_map=[])
    with identity_scope():
        native_sources(args)
        (identity,) = compiler_identities()["native"]
        assert identity["executable"] == str(tool)
        assert identity["version"] == "Compiler release 4"


def test_version_query_preserves_driver_symlink_spelling(tmp_path):
    tool = tmp_path / "compiler"
    tool.write_text('#!/bin/sh\nprintf "%s\\n" "$0"\n')
    tool.chmod(0o755)
    alias = tmp_path / "ccac"
    alias.symlink_to(tool)
    cmd = Command(str(alias), tmp_path / "api.c", [], tmp_path)
    with identity_scope():
        identity = record_compiler(cmd, "native")
        assert identity["executable"] == str(alias)
        assert identity["version"] == str(alias)


def test_empty_vendor_version_still_allows_selected_discovery(tmp_path, monkeypatch):
    from utils.compiler import discovery

    tool = driver(tmp_path, "", 0)
    source = tmp_path / "api.c"
    source.write_text("int api(void);\n")
    db = tmp_path / "commands.json"
    db.write_text(
        json.dumps(
            [
                {
                    "directory": str(tmp_path),
                    "file": str(source),
                    "arguments": [str(tool), "-c", str(source)],
                }
            ]
        )
    )
    monkeypatch.setattr(discovery.ccac, "discover", lambda cmd, **kwargs: {"target": "arc-ccac"})
    with identity_scope():
        (unit,) = read_units(db, "native")
        assert unit["target"] == "arc-ccac"
        (identity,) = compiler_identities()["native"]
        assert identity["version"] is None
        assert "no output" in identity["version_error"]
