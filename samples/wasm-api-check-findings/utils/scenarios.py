"""Check complete JSON reports against the dummy SDK's intended outcomes."""

import json
import subprocess
import sys

from .build import HERE, ROOT, guest_db, native_db

CHECKER = ROOT / "test-tools/struct-layout-checker/main.py"
MIRROR = ("warning", "PRIVATE_RECORD_COPY", "vision", "demo_app_vision_submit", "param[0]")
ALIGNMENT = ("mismatch", "LAYOUT_ALIGNMENT", "vision", "demo_app_vision_submit", "param[0].align")
NARROW = ("unverified", "WRAPPER_NARROW", "sensor", "demo_app_sensor_set_gain", "param[0]")


def evaluate(name, arguments, exit_code, issues=(), **coverage):
    result = subprocess.run(
        [sys.executable, str(CHECKER), *map(str, arguments), "--format", "json"],
        capture_output=True,
        text=True,
    )
    report = json.loads(result.stdout)
    actual = sorted(
        tuple(f.get(k, "") for k in ("status", "code", "module", "field", "path"))
        for f in report["findings"]
    )
    errors = []
    if result.returncode != report["exit_code"] or result.returncode != exit_code:
        errors.append(
            f"expected exit {exit_code}, process {result.returncode}, report {report['exit_code']}"
        )
    if actual != sorted(issues):
        errors.append(f"expected findings {sorted(issues)!r}, received {actual!r}")
    for key, expected in coverage.items():
        if report["coverage"].get(key) != expected:
            errors.append(f"expected {key}={expected}, received {report['coverage'].get(key)}")
    return dict(name=name, ok=not errors, errors=errors, report=report)


def run_scenarios(build, guest_compiler, native_compiler, ccac=None):
    """Compile all inputs and validate both corrected and intentionally unsafe APIs."""
    main_guest, main_wasm = guest_db(build / "guest-main", guest_compiler, ["app_main.c"])
    direct = native_db(build / "native-direct", native_compiler, "register_direct.c")
    table = native_db(build / "native-table", native_compiler, "register_table.c")
    reports = []

    def check(name, guest, wasm, native=direct, code=1, issues=(MIRROR, ALIGNMENT), **coverage):
        reports.append(
            evaluate(
                name,
                ["check", "--native-db", native, "--guest-db", guest, "--wasm", wasm],
                code,
                issues,
                **coverage,
            )
        )

    check("main app", main_guest, main_wasm, verified=6, mismatch=1, unverified=0)
    for name, database in [("table registration", table), ("direct registration", direct)]:
        reports.append(evaluate(name, ["lint", "--native-db", database], 0, providers=8))
    m32 = native_db(build / "native-m32", native_compiler, "register_direct.c", ["-m32"])
    reports.append(
        evaluate("32-bit native", ["lint", "--native-db", m32], 2, [NARROW], providers=8)
    )
    message_ids = native_db(
        build / "native-log-dict", native_compiler, "register_direct.c", ["-DDEMO_LOG_DICT"]
    )
    missing = ("mismatch", "MISSING_PROVIDER", "log", "demo_log", "")
    check(
        "guest and native configured differently",
        main_guest,
        main_wasm,
        message_ids,
        issues=(MIRROR, ALIGNMENT, missing),
        verified=5,
        mismatch=2,
        unverified=0,
    )
    guest, wasm = guest_db(build / "guest-bitfield", guest_compiler, ["app_bitfield.c"])
    check("bitfield record", guest, wasm, code=0, issues=(), verified=2, records_checked=2)
    guest, wasm = guest_db(build / "guest-dup", guest_compiler, ["app_dup.c", "dup_other.c"])
    erased = ("unverified", "MEMORY_ROLE", "sensor", "demo_app_sensor_read", "param[0]")
    check("duplicate raw import", guest, wasm, code=2, issues=(erased,), unverified=1)
    guest, wasm = guest_db(build / "guest-libc", guest_compiler, ["app_libc.c"])
    reports.append(
        evaluate(
            "libc import",
            [
                "layout",
                "--native-db",
                direct,
                "--native-source",
                HERE / "native/vision.c",
                "--guest-db",
                guest,
                "--wasm",
                wasm,
            ],
            0,
            records_checked=1,
            imports=2,
        )
    )
    for name, flags in [("-fstack-usage guest", ["-fstack-usage"]), ("-flto guest", ["-flto"])]:
        guest, wasm = guest_db(
            build / name.replace(" ", "-"), guest_compiler, ["app_main.c"], flags
        )
        check(name, guest, wasm, verified=6, mismatch=1, unverified=0)
    native_lto = native_db(build / "native-lto", native_compiler, "register_direct.c", ["-flto"])
    check("-flto native", main_guest, main_wasm, native_lto, verified=6, mismatch=1, unverified=0)
    if ccac:
        arc = native_db(build / "native-ccac", ccac, "register_table.c")
        guest, wasm = guest_db(build / "guest-ccac", guest_compiler, ["app_libc.c"])
        reports.append(
            evaluate(
                "ccac layout",
                [
                    "layout",
                    "--native-db",
                    arc,
                    "--native-source",
                    HERE / "native/vision.c",
                    "--guest-db",
                    guest,
                    "--wasm",
                    wasm,
                ],
                0,
                records_checked=1,
                imports=2,
            )
        )
        reports.append(
            evaluate(
                "ccac table registration", ["lint", "--native-db", arc], 2, [NARROW], providers=8
            )
        )
        check(
            "ccac main app",
            main_guest,
            main_wasm,
            arc,
            code=1,
            issues=(MIRROR, ALIGNMENT, NARROW),
            verified=5,
            mismatch=1,
            unverified=1,
            providers=8,
        )
    return reports
