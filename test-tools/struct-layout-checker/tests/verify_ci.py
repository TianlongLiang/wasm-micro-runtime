"""Run the compatibility gates and retain JSON reports, including known findings."""
import json
import os
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET

from fixtures.optional_profiles import FEATURES

TOOL = Path(__file__).resolve().parents[1]
REPORTS = TOOL / "build/reports"
PY = sys.executable


def run(*args):
    subprocess.run(args, cwd=TOOL, check=True)


def check(name, expected_exit, *args):
    path = REPORTS / (name + ".json")
    with path.open("w") as out:
        status = subprocess.run([PY, "main.py", *args, "--format", "json"],
                                cwd=TOOL, stdout=out).returncode
    report = json.loads(path.read_text())
    print(name, status, report["coverage"], flush=True)
    if status != expected_exit or status != report["exit_code"]:
        raise SystemExit(f"{name}: unexpected outcome {report['findings']}")
    return report


def main():
    REPORTS.mkdir(parents=True, exist_ok=True)
    xml = REPORTS / "suite.xml"
    subprocess.run([PY, "-m", "pytest", "-q", "tests", "--junitxml", xml],
                   cwd=TOOL, check=True, env={**os.environ, "WAMR_API_REPORTS": str(REPORTS)})
    if ET.parse(xml).findall(".//skipped"):
        raise SystemExit("Required checker tests were skipped")

    # test_linux_profile builds and captures the real guest and host.
    check("linux", 0, "check", "--profile", "profiles/linux.json",
          "--wasm", "build/linux/guest.wasm")
    lint = check("linux-lint", 2, "lint", "--profile", "profiles/linux.json")
    baseline = json.loads((TOOL / "profiles/linux-lint-baseline.json").read_text())
    actual = sorted([item["module"], item["field"], item["path"], item["code"], item["status"]]
                    for item in lint["findings"])
    if actual != baseline:
        raise SystemExit("Linux wrapper findings changed. Review linux-lint.json")
    optional = [json.loads((REPORTS / "optional" / name / "report.json").read_text()) for name in FEATURES]
    (REPORTS / "optional.json").write_text(json.dumps(optional, indent=2) + "\n")

    run(PY, "tests/fixtures/prepare_sample.py")
    run("cmake", "--build", "build/sample", "--target", "check_wamr_api")
    sample = subprocess.run(["build/sample/struct_check", "-f", "build/sample/main.wasm"],
                            cwd=TOOL, capture_output=True, text=True, check=True)
    print(sample.stdout)
    if "run() returned: 0 (PASS)" not in sample.stdout:
        raise SystemExit("The sample guest reported a runtime mismatch")
    check("sample-lint", 0, "lint", "--profile", "profiles/sample.json")
    args = ["check", "--profile", "profiles/sample.json", "--wasm", "build/sample/main.wasm"]
    check("sample", 0, *args, "--emit-guards", "build/sample/guards")
    check("guards", 0, *args, "--verify-guards", "build/sample/guards")
    run(PY, "tests/fixtures/prepare_sample.py", "--short-enums")
    broken = check("short-enums", 1, *args)
    if not any(f["code"] == "LAYOUT" and f["field"] == "configure_device"
               and f["path"] == "param[0].status" and f["expected"] == 4 and f["actual"] == 1
               for f in broken["findings"]):
        raise SystemExit("Missing the expected one-byte enum mismatch")
    run(PY, "tests/fixtures/prepare_sample.py")


if __name__ == "__main__":
    main()
