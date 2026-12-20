"""Exercise the complete review sample and combine the critical registration cases."""

import importlib.util
import json
import shutil
import subprocess
import sys

import pytest

from ..paths import ROOT
from .cli_helpers import SDK, run_cli

REVIEW = ROOT / "samples/wasm-api-check-review"


def review_builder():
    spec = importlib.util.spec_from_file_location("review_build", REVIEW / "utils/build.py")
    build = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build)
    return build


@pytest.mark.parametrize("compiler", ["clang", "gcc"])
@pytest.mark.parametrize(
    "option,fixed,controls,optional",
    [
        ("", 32, 10, "(-m32)"),
        ("--followup", 21, 13, "P7"),
        ("--third", 22, 13, None),
        ("--fourth", 16, 13, None),
    ],
    ids=["original", "followup", "third", "fourth"],
)
def test_every_review_scenario_is_fixed(
    tmp_path, monkeypatch, compiler, option, fixed, controls, optional
):
    monkeypatch.delenv("CCAC", raising=False)
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    result = subprocess.run(
        [
            sys.executable,
            REVIEW / "run.py",
            *([option] if option else []),
            "--native-cc",
            shutil.which(compiler),
            "--wasi-cc",
            SDK / "bin/clang",
            "--build",
            tmp_path / "build",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    lines = result.stdout.splitlines()
    states = [line.split()[0] for line in lines]
    assert len(lines) == fixed + controls, result.stdout
    assert states.count("OK") == controls, result.stdout
    assert states.count("FIXED") + states.count("SKIPPED") == fixed, result.stdout
    for line in lines:
        if line.startswith("SKIPPED"):
            assert optional and optional in line, line

    # The combined vendor replay must also preserve linked guest findings.
    if option == "--followup" and "SKIPPED" not in states:
        build = tmp_path / "build"
        guest = build / "guest-app_port.c"
        monkeypatch.setattr(sys, "dont_write_bytecode", True)
        check_combined(tmp_path, guest, build / "native-ccac-combined")
        check_mapped_build(tmp_path, guest, build / "stand-in/ccac")


def check_combined(tmp_path, guest, native, *maps):
    report = run_cli(
        tmp_path,
        "check",
        "--implementation",
        "--native-db",
        native,
        *maps,
        "--guest-db",
        guest,
        "--wasm",
        guest / "app.wasm",
    )
    assert report["coverage"].get("providers") == 17, report
    assert all(item["provider_complete"] for item in report["imports"])
    assert any(
        f["code"] == "LAYOUT_ALIGNMENT"
        and f["status"] == "mismatch"
        and f.get("field") == "demo_app_port_enqueue"
        for f in report["findings"]
    )
    statuses = {item["field"]: item["status"] for item in report["imports"]}
    assert statuses["demo_app_port_apply_ops"] == "verified"


def check_mapped_build(tmp_path, guest, driver):
    # Exercise the same sources with the options and lookup forms combined.
    # Keep both source and output directories in the recorded Windows paths.
    builder = review_builder()
    flags = [
        "-HL",
        "-Hnosdata",
        "-Hoff=Stackcheck_alloca",
        "-Hnocrt",
        "-Hnoarcexlib",
        "-Hno_default_include",
        "-Hld_cycles=1",
        "-Hnocopyr",
        "-std=c17",
        "-Werror",
        "-O0",
        "-DDEMO_LOOKUP_ROWS",
        "-DDEMO_LOG_BREAK",
        "-DDEMO_LOOP_TRACE",
        "-DDEMO_LOOP_SKIP",
        "-DDEMO_READER_ROW",
        "-DDEMO_INIT_CHECK",
        "-DDEMO_LOG_DEFERRED",
        "-Wp,-MMD,headers.d",
    ]
    native = builder.native_db(
        tmp_path / "combined",
        str(driver),
        "register_project.c",
        extra=flags,
        files=[*builder.NATIVE_FILES, "lookup_bsearch.c"],
    )
    entries = json.loads((native / "compile_commands.json").read_text())

    def recorded(value):
        return value.replace(str(tmp_path), "C:/build").replace(str(ROOT), "D:/src")

    for entry in entries:
        entry["arguments"] = [recorded(arg) for arg in entry["arguments"]]
        for key in ("directory", "file"):
            entry[key] = recorded(entry[key])
    db = tmp_path / "mapped.json"
    db.write_text(json.dumps(entries))
    maps = ("--native-path-map", f"C:/build={tmp_path}", "--native-path-map", f"D:/src={ROOT}")
    before = {p: p.read_bytes() for p in native.iterdir() if p.is_file()}
    lint = run_cli(tmp_path, "lint", "--native-db", db, *maps)
    assert lint["exit_code"] == 0 and lint["coverage"]["verified"] == 17, lint
    check_combined(tmp_path, guest, db, *maps)
    assert before == {p: p.read_bytes() for p in native.iterdir() if p.is_file()}


@pytest.mark.parametrize("compiler", ["clang", "gcc", "ccac"])
def test_lookup_and_long_registration_loop_keep_alignment_evidence(tmp_path, monkeypatch, compiler):
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    # Keep the sample headers intact and compile every unit independently.
    sources = tmp_path / "sdk"
    for directory in ("guest", "native", "shared"):
        shutil.copytree(REVIEW / directory, sources / directory)
    loop = (sources / "native/register_loop.c").read_text()
    start = loop.index("#define DEMO_P_COUNT(fmt)")
    end = loop.index("\n\n#ifdef DEMO_LOG_SHORT", start)
    terms = " + ".join(f"DEMO_P_32(fmt, {i})" for i in range(0, 256, 32))
    loop = loop[:start] + "#define DEMO_P_COUNT(fmt) (" + terms + ")" + loop[end:]
    (sources / "native/register_combined.c").write_text(loop)
    reader = (sources / "native/register_lookup.c").read_text()
    reader = reader[: reader.index("bool demo_register_natives(void)")]
    (sources / "native/lookup_reader.c").write_text(reader)

    build = review_builder()
    build.HERE, build.ROOT = sources, ROOT
    flags = ["-std=c17", "-Werror"]
    driver = shutil.which(compiler)
    if compiler == "ccac":
        # Exercise the vendor replay path with actual ILP32 objects. The
        # licensed driver is only used by the standalone sample on request.
        tool = tmp_path / "ccac"
        target = [
            "-HL",
            "-Hnosdata",
            "-Hoff=Stackcheck_alloca",
            "-Hnocrt",
            "-Hnoarcexlib",
            "-Hno_default_include",
            "-Hld_cycles=1",
            "-Hnocopyr",
        ]
        tool.write_text(f"""#!/bin/sh
for option in {" ".join(target)}; do
    [ "$1" = "$option" ] || exit 7
    shift
done
if [ "$1" = "-Humake" ]; then
    case " $* " in *" -E "*) exit 8 ;; esac
    shift
fi
exec clang -m32 -fshort-enums -D__CCAC__=1 -D__LITTLE_ENDIAN__=1 "$@"
""")
        tool.chmod(0o755)
        driver = str(tool)
        flags[:0] = [*target, "-Humake"]
    native = build.native_db(
        tmp_path / "native",
        driver,
        "register_combined.c",
        extra=flags,
        files=[*build.NATIVE_FILES, "lookup_reader.c"],
        sources=sources,
    )
    guest, wasm = build.guest_db(tmp_path / "guest", str(SDK / "bin/clang"), "app_port.c")
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    lint = run_cli(tmp_path, "lint", "--native-db", native)
    assert lint["exit_code"] == 0, lint
    assert lint["coverage"]["providers"] == 17, lint
    report = run_cli(
        tmp_path,
        "check",
        "--implementation",
        "--native-db",
        native,
        "--guest-db",
        guest,
        "--wasm",
        wasm,
    )
    assert report["exit_code"] == 1, report
    assert report["coverage"]["providers"] == 17, report
    imports = {item["field"]: item for item in report["imports"]}
    assert imports["demo_app_port_enqueue"]["status"] == "mismatch", report
    assert imports["demo_app_port_apply_ops"]["status"] == "verified", report
    assert all(item["provider_complete"] for item in imports.values())
    if compiler == "ccac":
        assert imports["demo_app_port_get_time"]["status"] == "verified", report
    assert any(
        f["code"] == "LAYOUT_ALIGNMENT"
        and f["status"] == "mismatch"
        and f.get("field") == "demo_app_port_enqueue"
        for f in report["findings"]
    )
    assert not any(
        f["code"] in {"TABLE_DYNAMIC", "PROVIDER_DYNAMIC", "PROVIDER_UNRESOLVED"}
        for f in report["findings"]
    ), report
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
