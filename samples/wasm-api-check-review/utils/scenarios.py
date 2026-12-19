"""Run the checker on each configuration and compare with the reviewed behavior."""

import json
import subprocess
import sys

from .build import HERE, NATIVE_FILES, ROOT, generated_guest_db, guest_db, native_db

CHECKER = ROOT / "test-tools/struct-layout-checker/main.py"


def _f(status, code, path=""):
    return (status, code, path)


# Each scenario selects the findings of one import, or of the whole report when
# "field" is None. "current" is the behavior at the reviewed commit. "fixed" is
# the behavior that the proposed change in the README should produce. When the
# exact finding code is a design choice, "fixed" only names the import status.
SCENARIOS = [
    dict(id="C1", title="registration loop with a logging macro", config="loop-macro",
         field=None,
         current=dict(exit=2, providers=0,
                      findings=[_f("unverified", "PROVIDER_DYNAMIC"),
                                _f("unverified", "NO_COVERAGE")]),
         fixed=dict(exit=0, providers=11, findings=[])),
    dict(id="C1 control", title="the same loop with a plain logging call", config="loop-call",
         field=None, current=dict(exit=0, providers=11, findings=[])),
    dict(id="V5", title="private copy with renamed enumerators", config="direct",
         field="demo_app_port_configure",
         current=dict(status="mismatch",
                      findings=[_f("mismatch", "LAYOUT_ENUM", "param[0].speed"),
                                _f("warning", "PRIVATE_RECORD_COPY", "param[0]")]),
         fixed=dict(status="verified", findings=[_f("warning", "PRIVATE_RECORD_COPY", "param[0]")])),
    dict(id="P1", title="plain char on a native target with unsigned char", config="uchar",
         field="demo_app_port_get_name",
         current=dict(status="mismatch",
                      findings=[_f("mismatch", "LAYOUT_SIGNEDNESS", "param[0].label[]")]),
         fixed=dict(findings=[_f("mismatch", "CHAR_SIGNEDNESS", "param[0].label[]")])),
    dict(id="P1 control", title="the same record with a signed-char native target",
         config="direct", field="demo_app_port_get_name",
         current=dict(status="verified", findings=[])),
]
for name in ("demo_app_port_open", "demo_app_port_read_info", "demo_app_port_apply_ops"):
    SCENARIOS += [
        dict(id="C2", title=f"implicit pointer conversion in {name}", config="direct",
             field=name,
             current=dict(status="unverified",
                          findings=[_f("unverified", "MEMORY_ROLE", "param[0]")]),
             fixed=dict(status="verified", findings=[])),
        dict(id="C2 control", title=f"explicit cast in {name}", config="explicit", field=name,
             current=dict(status="verified", findings=[])),
    ]
SCENARIOS += [
    dict(id="C3", title="conversion to a scalar pointer type", config="explicit",
         field="demo_app_port_map_points",
         current=dict(status="unverified",
                      findings=[_f("unverified", "MEMORY_ROLE", "param[0]"),
                                _f("unverified", "MEMORY_ROLE", "param[1]")]),
         fixed=dict(status="verified", findings=[])),
    dict(id="C4", title="pointer parameter unused in this configuration", config="direct",
         field="demo_app_port_set_rate",
         current=dict(status="unverified",
                      findings=[_f("unverified", "MEMORY_ROLE", "param[0]")]),
         fixed=dict(status="verified", findings=[])),
    dict(id="C5", title="anonymous union in a shared record", config="direct",
         field="demo_app_port_read_bus",
         current=dict(status="unverified",
                      findings=[_f("unverified", "LAYOUT_UNSUPPORTED", "param[0]")]),
         fixed=dict(status="verified", findings=[])),
    dict(id="C6", title="facade passing sizeof of a scalar pointee", config="direct",
         field="demo_app_port_set_gain",
         current=dict(status="unverified",
                      findings=[_f("unverified", "MEMORY_ROLE", "param[0]")]),
         fixed=dict(status="verified", findings=[])),
    dict(id="P2", title="same shared header reached through a path with ..",
         config="dotdot", field="demo_app_port_open",
         current=dict(status="verified",
                      findings=[_f("warning", "PRIVATE_RECORD_COPY", "param[0]")]),
         fixed=dict(status="verified", findings=[])),
    dict(id="C7", title="generated guest source without line markers", config="generated-p",
         field="demo_app_port_get_name",
         current=dict(status="unverified",
                      findings=[_f("unverified", "LAYOUT_EVIDENCE", "param[0]")]),
         fixed=dict(status="verified", findings=[])),
    dict(id="C7 control", title="generated guest source with line markers", config="generated",
         field="demo_app_port_get_name", current=dict(status="verified", findings=[])),
    dict(id="V1", title="getter table changed before registration", config="patch",
         field="demo_app_port_get_name",
         current=dict(status="verified", findings=[]),
         fixed=dict(status="unverified", findings=[_f("unverified", "PROVIDER_UNRESOLVED")])),
    dict(id="V2", title="cast result passed on as const void *", config="direct",
         field="demo_app_port_submit",
         current=dict(status="verified", findings=[]),
         fixed=dict(status="unverified", findings=[_f("unverified", "MEMORY_ROLE", "param[0]")])),
    dict(id="V3", title="registration through a function outside the database",
         config="extern", field="demo_app_port_get_name",
         current=dict(status="mismatch", findings=[_f("mismatch", "MISSING_PROVIDER")]),
         fixed=dict(status="unverified", findings=[_f("unverified", "PROVIDER_UNRESOLVED")])),
    dict(id="V4", title="native selection without any registration", config="no-registration",
         field="demo_app_port_get_name",
         current=dict(status="mismatch", findings=[_f("mismatch", "MISSING_PROVIDER")]),
         fixed=dict(status="unverified", findings=[_f("unverified", "PROVIDER_UNRESOLVED")])),
    dict(id="P3", title="probe files left in the build directory by --save-temps",
         config="save-temps", field="leaks", current=dict(leaked=True),
         fixed=dict(leaked=False, measured=True)),
]
CCAC_SCENARIOS = [
    dict(id="C8", title="ccac without -Hnocopyr", config="ccac-banner", field=None,
         current=dict(exit=2, findings=[_f("unverified", "INPUT")]),
         fixed=dict(exit=0, providers=11, findings=[])),
    dict(id="C8 control", title="ccac with -Hnocopyr", config="ccac-quiet", field=None,
         current=dict(exit=0, providers=11, findings=[])),
]


def _checker(arguments):
    result = subprocess.run(
        [sys.executable, str(CHECKER), *map(str, arguments), "--format", "json"],
        capture_output=True, text=True)
    report = json.loads(result.stdout)
    if result.returncode != report["exit_code"]:
        raise ValueError(f"process exit {result.returncode} differs from report "
                         f"{report['exit_code']}")
    return report


def _observe(report, field):
    findings = sorted(
        (f["status"], f["code"], f.get("path", ""))
        for f in report["findings"] if field is None or f.get("field") == field)
    if field is None:
        return dict(exit=report["exit_code"], findings=findings,
                    providers=report["coverage"].get("providers"))
    imports = [i for i in report.get("imports", []) if i["field"] == field]
    status = imports[0]["status"] if imports else "absent"
    return dict(status=status, findings=findings)


def _matches(observed, expected):
    return all(sorted(v) == observed[k] if k == "findings" else observed.get(k) == v
               for k, v in expected.items())


def run_scenarios(build, guest_compiler, native_compiler, ccac=None):
    guests = {
        "plain": guest_db(build / "guest", guest_compiler, ["app_port.c"]),
        "markers": generated_guest_db(build / "guest-gen", guest_compiler, "app_port.c", []),
        "no-markers": generated_guest_db(build / "guest-gen-p", guest_compiler, "app_port.c",
                                         ["-P"]),
    }
    # The first -I wins, so the native compiler finds port_types.h through "..".
    dotdot = "-I" + str(HERE / "native" / ".." / "shared")
    explicit = ["-DDEMO_EXPLICIT_CASTS"]
    # Each configuration: registration file, compiler, flags and the guest for check.
    configs = {
        "direct": ("register_direct.c", native_compiler, [], "plain"),
        "uchar": ("register_direct.c", native_compiler, ["-funsigned-char"], "plain"),
        "explicit": ("register_direct.c", native_compiler, explicit, "plain"),
        "dotdot": ("register_direct.c", native_compiler, [*explicit, dotdot], "plain"),
        "generated": ("register_direct.c", native_compiler, explicit, "markers"),
        "generated-p": ("register_direct.c", native_compiler, explicit, "no-markers"),
        "save-temps": ("register_direct.c", native_compiler, [*explicit, "--save-temps"],
                       "plain"),
        "no-registration": ("port.c", native_compiler, [], "plain"),
        "patch": ("register_patch.c", native_compiler, [], "plain"),
        "extern": ("register_extern.c", native_compiler, [], "plain"),
        "loop-macro": ("register_loop.c", native_compiler, [], None),
        "loop-call": ("register_loop.c", native_compiler, ["-DDEMO_LOG_PLAIN_CALL"], None),
    }
    scenarios = list(SCENARIOS)
    if ccac:
        configs["ccac-banner"] = ("register_direct.c", ccac, [], None)
        configs["ccac-quiet"] = ("register_direct.c", ccac, ["-Hnocopyr"], None)
        scenarios += CCAC_SCENARIOS
    reports, databases, existing_probes = {}, {}, {}
    for config, (registration, compiler, flags, guest) in configs.items():
        key = (registration, compiler, tuple(flags))
        if key not in databases:
            files = ["helper.c"] if registration == "port.c" else NATIVE_FILES
            databases[key] = native_db(build / ("native-" + config), compiler, registration,
                                       flags, files)
        # The user can reuse a build directory containing unrelated artifacts.
        existing_probes[config] = set(databases[key].glob("wamr_probe_*"))
        if guest is None:
            reports[config] = _checker(["lint", "--native-db", databases[key]])
        else:
            database, wasm = guests[guest]
            reports[config] = _checker(["check", "--native-db", databases[key], "--guest-db",
                                        database, "--wasm", wasm])
    results = []
    # Wrong verdicts first, then precision, then coverage. Controls keep their place.
    scenarios.sort(key=lambda s: ("VPC".index(s["id"][0]), int(s["id"].split()[0][1:])))
    for scenario in scenarios:
        if scenario["field"] == "leaks":
            config = scenario["config"]
            directory = build / ("native-" + config)
            new_files = set(directory.glob("wamr_probe_*")) - existing_probes[config]
            measured = reports[config]["coverage"].get("native_records_probed", 0)
            observed = dict(leaked=bool(new_files), measured=measured > 0)
        else:
            observed = _observe(reports[scenario["config"]], scenario["field"])
        if _matches(observed, scenario["current"]):
            state = "REPRODUCED" if "fixed" in scenario else "OK"
        elif "fixed" in scenario and _matches(observed, scenario["fixed"]):
            state = "FIXED"
        else:
            state = "CHANGED"
        results.append(dict(scenario, state=state, observed=observed))
    return results, reports
