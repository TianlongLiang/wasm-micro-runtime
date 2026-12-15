"""Prepare optional native table inventories from real Linux compile commands.

Run with --all for four independent configurations. Reports explicitly
leave linked guest calls and memory representations unverified. Optional
inference backends and lib-rats need separately provisioned external packages.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

TOOL = Path(__file__).resolve().parents[2]
ROOT = TOOL.parents[1]
sys.path.insert(0, str(TOOL))

from bindings import providers
from extract import read_native
from signatures import check_wrapper
from profile_io import read_json


FEATURES = {
    "shared-heap": ("WAMR_BUILD_SHARED_HEAP", "shared-heap/shared_heap_wrapper.c"),
    "libc-emcc": ("WAMR_BUILD_LIBC_EMCC", "libc-emcc/libc_emcc_wrapper.c"),
    "wasi-threads": ("WAMR_BUILD_LIB_WASI_THREADS", "lib-wasi-threads/lib_wasi_threads_wrapper.c"),
    "wasi-nn": ("WAMR_BUILD_WASI_NN", "wasi-nn/src/wasi_nn.c"),
}


def prepare(name, cc=None, output=None, refresh_inventory=False):
    """Configure the selected feature, extract tables, and write a coverage report."""
    build = (Path(output) if output else TOOL / "build/optional") / name
    build.mkdir(parents=True, exist_ok=True)
    sdk = Path(os.environ["ONNXRUNTIME_ROOT"]).resolve() if os.environ.get("ONNXRUNTIME_ROOT") else None
    if name == "wasi-nn" and (sdk is None or not (sdk / "include/onnxruntime_c_api.h").is_file()
                              or not (sdk / "lib/libonnxruntime.so").exists()):
        report = {"version": 1, "profile": "linux-optional-wasi-nn", "mode": "native_reporting",
                  "availability": "unavailable", "discovered_rows": 0, "resolved_rows": 0,
                  "inventory": [], "inventory_agrees": False, "guest_checks": "unverified",
                  "wrapper_status": "unverified", "build_evidence": [],
                  "findings": [{"status": "unverified", "code": "DEPENDENCY_UNAVAILABLE", "path": "",
                                "message": "WASI-NN requires ONNXRUNTIME_ROOT with ONNX Runtime headers and library"}],
                  "limits": ["No native extraction or guest checks performed"]}
        (build / "report.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
        return report
    compiler = cc or shutil.which("clang-21") or shutil.which("clang")
    if not compiler:
        raise ValueError("Clang is required for optional profile extraction")
    option, wrapper = FEATURES[name]
    args = ["cmake", "-S", str(ROOT / "product-mini/platforms/linux"), "-B", str(build),
            "-DCMAKE_C_COMPILER=" + str(Path(compiler).resolve()),
            "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON", "-DWAMR_BUILD_SIMD=0",
            "-DWAMR_BUILD_LIBC_BUILTIN=0", "-DWAMR_BUILD_LIBC_WASI=0",
            "-DWAMR_BUILD_LIB_PTHREAD=0", "-DWAMR_CHECK_STRUCT_LAYOUT=OFF", "-D" + option + "=1"]
    if name == "wasi-nn":
        args += ["-DWAMR_BUILD_WASI_NN_ONNX=1",
                 "-Donnxruntime_INCLUDE_DIR=" + str(sdk / "include"),
                 "-Donnxruntime_LIBRARY=" + str(sdk / "lib/libonnxruntime.so")]
    result = subprocess.run(args, text=True, capture_output=True)
    (build / "configure.log").write_text(result.stdout + result.stderr)
    if result.returncode:
        raise ValueError(f"Optional {name} configuration failed; see {build / 'configure.log'}")
    template = read_json(TOOL / "profiles" / ("linux-optional-" + name + ".json"))
    profile = {**template, "native": {**template["native"],
               "database": str(build / "compile_commands.json"),
               "sources": [str(ROOT / "core/iwasm/common/wasm_native.c"),
                           str(ROOT / "core/iwasm/libraries" / wrapper)]}}
    facts = read_native(profile)
    rows, findings = providers(facts, profile)
    inventory = sorted({row["module"] + "." + row["field"] for row in rows})
    expected_path = TOOL / "profiles" / template["expected"]
    if refresh_inventory:
        expected_path.write_text(json.dumps(inventory, indent=2) + "\n")
    expected = read_json(expected_path)
    if inventory != expected:
        findings.append({"status": "unverified", "code": "INVENTORY", "path": "",
                         "message": "Optional inventory differs from the reviewed manifest"})
    for row in rows:
        findings.extend(dict(f, module=row["module"], field=row["field"])
                        for f in check_wrapper(row, profile))
    discovered = sum(len(table["rows"]) for unit in facts for table in unit["tables"])
    report = {"version": 1, "profile": template["id"], "mode": "native_reporting", "availability": "available",
              "discovered_rows": discovered, "resolved_rows": len(rows),
              "inventory": inventory, "inventory_agrees": inventory == expected,
              "guest_checks": "unverified", "findings": findings,
              "wrapper_status": "mismatch" if any(f["status"] == "mismatch" for f in findings)
              else "unverified" if findings else "verified",
              "build_evidence": [{"source": f["source"], "target": f["target"],
                                  "command": f["command"]} for f in facts],
              "limits": ["No linked guest or memory contracts supplied",
                         "Lib-rats and additional inference backends need separate profiles",
                         "Native compiler guard checks require a linked guest contract"]}
    if name == "wasi-nn":
        version_file = sdk / "VERSION_NUMBER"
        report["backend"] = {"name": "onnxruntime", "root": str(sdk),
                             "version": version_file.read_text().strip() if version_file.is_file() else "unknown"}
    (build / "report.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", nargs="?", choices=FEATURES)
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--cc")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--refresh-inventory", action="store_true",
                        help="Explicitly rewrite reviewed manifests from extracted facts")
    args = parser.parse_args()
    if not args.all and not args.profile:
        parser.error("choose a profile or --all")
    reports = [prepare(name, args.cc, args.output, args.refresh_inventory)
               for name in (FEATURES if args.all else [args.profile])]
    print(json.dumps(reports, indent=2))
