"""Run the checker on each configuration and compare with the reviewed behavior."""

import json
import subprocess
import sys

from .build import ROOT, guest_db, native_db

CHECKER = ROOT / "test-tools/struct-layout-checker/main.py"
NAME = "demo_app_port_get_name"
PROVIDERS = 17


def _f(status, code, path=""):
    return (status, code, path)


def _field(name):
    return "demo_app_port_" + name


# Each configuration compiles the native library with one registration file.
# "app" selects check with that guest. Without it the configuration runs lint.
# "optional" configurations are skipped when their compiler is unavailable.
CONFIGS = {
    "direct": dict(app="app_port.c"),
    "control": dict(app="app_port.c", flags=["-DDEMO_CONTROL"]),
    "m32": dict(app="app_port.c", flags=["-m32"], optional=True),
    "entry": dict(reg="register_entry.c", app="app_name.c"),
    "entry-index": dict(reg="register_entry.c", app="app_name.c", flags=["-DDEMO_CONTROL"]),
    "count": dict(reg="register_count.c", app="app_name.c"),
    "count-plain": dict(reg="register_count.c", app="app_name.c", flags=["-DDEMO_CONTROL"]),
    "select": dict(reg="register_select.c", app="app_name.c"),
    "global": dict(reg="register_global.c", app="app_name.c"),
    "early": dict(reg="register_early.c", app="app_name.c"),
    "wrapped": dict(reg="register_wrapped.c", app="app_name.c"),
    "getter": dict(reg="register_getter.c", app="app_name.c"),
    "reuse": dict(reg="register_getter.c", app="app_name.c", flags=["-DDEMO_REUSE_POINTER"]),
    "lookup": dict(reg="register_lookup.c"),
    "loop-macro": dict(reg="register_loop.c"),
    "loop-short": dict(reg="register_loop.c", flags=["-DDEMO_LOG_SHORT"]),
    "loop-row": dict(reg="register_loop.c", flags=["-DDEMO_LOG_SHORT", "-DDEMO_LOOP_ROW"]),
    "loop-trace": dict(reg="register_loop.c", flags=["-DDEMO_LOG_SHORT", "-DDEMO_LOOP_TRACE"]),
    "helper": dict(reg="register_helper.c"),
    "guard-count": dict(reg="register_helper.c", flags=["-DDEMO_GUARD_COUNT"]),
    "guard-ternary": dict(reg="register_helper.c", flags=["-DDEMO_GUARD_TERNARY"]),
    "guard-macro": dict(reg="register_helper.c", flags=["-DDEMO_GUARD_MACRO"]),
    "user-deps": dict(flags=["--write-user-dependencies", "-MF", "deps.d"]),
    "as-option": dict(flags=["-Wa,--fatal-warnings"]),
}
CCAC_CONFIGS = {
    "ccac": dict(app="app_port.c", ccac=True),
    "ccac-umake": dict(flags=["-Humake"], ccac=True),
}

# Results that several scenarios share.
_PASS = dict(exit=0, providers=PROVIDERS, findings=[])
_VERIFIED = dict(status="verified", findings=[])
_NO_PROVIDER = dict(status="unverified", findings=[_f("unverified", "PROVIDER_UNRESOLVED")])
_NO_ROLE = dict(status="unverified", findings=[_f("unverified", "MEMORY_ROLE", "param[0]")])
_COPY = _f("warning", "PRIVATE_RECORD_COPY", "param[0]")
_DYNAMIC = [_f("unverified", "PROVIDER_DYNAMIC"), _f("unverified", "NO_COVERAGE")]
_NOT_MISMATCH = dict(status=("verified", "unverified"))
# Selects the files that a run added to the native build directory.
_NEW_FILES = "new files"

# Each scenario selects the findings of one import, or of the whole report when
# "field" is None. "current" is the behavior at the reviewed commit. "fixed" is
# the result that the proposed change should produce. A tuple lists acceptable
# values where the exact outcome is a design choice.
SCENARIOS = [
    dict(id="V7", title="table entry replaced through an entry pointer", config="entry",
         field=NAME, current=_VERIFIED, fixed=dict(status="unverified")),
    dict(id="V7 control", title="the same entry replaced with an indexed write",
         config="entry-index", field=NAME, current=_NO_PROVIDER),
    dict(id="V8", title="count adjusted with a compound assignment", config="count",
         field=NAME, current=_VERIFIED, fixed=dict(status=("mismatch", "unverified"))),
    dict(id="V8 control", title="the same count as one expression", config="count-plain",
         field=NAME, current=dict(status="mismatch")),
    dict(id="V9", title="conditional getter call with two outputs", config="select",
         field=NAME, current=_VERIFIED, fixed=dict(status="unverified")),
    dict(id="V10", title="table and count in file-scope variables", config="global",
         field=NAME, current=_VERIFIED, fixed=dict(status="unverified")),
    dict(id="V11", title="early return between two registrations", config="early",
         field=NAME, current=_VERIFIED, fixed=dict(status="unverified")),
    dict(id="V12", title="typed parameter copied into another layout", config="direct",
         field=_field("push"), current=_VERIFIED,
         fixed=dict(status=("mismatch", "unverified"))),
    dict(id="V13", title="typed helper built with another definition", config="direct",
         field=_field("report"), current=_VERIFIED, fixed=dict(status="unverified")),
    dict(id="V14", title="nested record from a header included twice", config="direct",
         field=_field("read_total"), current=_VERIFIED, fixed=dict(status="mismatch")),
    dict(id="V15", title="registration through a wrapped external function",
         config="wrapped", field=NAME,
         current=dict(status="mismatch", findings=[_f("mismatch", "MISSING_PROVIDER")]),
         fixed=_NO_PROVIDER),
    dict(id="V16", title="packed private copy with the same offsets", config="direct",
         field=_field("read_frame"),
         current=dict(status="mismatch",
                      findings=[_f("mismatch", "LAYOUT_ALIGNMENT", "param[0].align"), _COPY]),
         fixed=dict(status="verified", findings=[_COPY])),
    dict(id="V16", title="64-bit pointee on a 32-bit native target (-m32)", config="m32",
         field=_field("get_time"),
         current=dict(status="mismatch",
                      findings=[_f("mismatch", "LAYOUT_ALIGNMENT", "param[0].align")]),
         fixed=_VERIFIED),
    dict(id="V16 control", title="the same pointee on a 64-bit native target",
         config="direct", field=_field("get_time"), current=_VERIFIED),
    dict(id="V17", title="private copy whose enum has a count sentinel", config="direct",
         field=_field("configure"),
         current=dict(status="mismatch",
                      findings=[_f("mismatch", "LAYOUT_ENUM", "param[0].speed"), _COPY]),
         fixed=_NOT_MISMATCH),
    dict(id="V17", title="private copy that stores the enum as an integer",
         config="direct", field=_field("set_mode"),
         current=dict(status="mismatch",
                      findings=[_f("mismatch", "LAYOUT_TYPE", "param[0].speed"), _COPY]),
         fixed=_NOT_MISMATCH),
    dict(id="V17", title="private copy with other field names", config="direct",
         field=_field("set_window"),
         current=dict(status="mismatch",
                      findings=[_f("mismatch", "LAYOUT_FIELD", "param[0].bytes"),
                                _f("mismatch", "LAYOUT_FIELD", "param[0].frame"), _COPY]),
         fixed=_NOT_MISMATCH),
    dict(id="V18", title="embedded offset translated by a helper", config="direct",
         field=_field("send"),
         current=dict(status="mismatch",
                      findings=[_f("mismatch", "LAYOUT_TYPE", "param[0].data")]),
         fixed=_NOT_MISMATCH),
    dict(id="V18 control", title="the same offset translated in the wrapper",
         config="control", field=_field("send"), current=_VERIFIED),
    dict(id="C12", title="tables read by a lookup function", config="lookup", field=None,
         current=dict(exit=2, providers=0,
                      findings=[_f("unverified", "TABLE_DYNAMIC"),
                                _f("unverified", "TABLE_DYNAMIC"),
                                _f("unverified", "NO_COVERAGE")]),
         fixed=_PASS),
    dict(id="C13", title="loop with a format-checking log macro", config="loop-macro",
         field=None, current=dict(exit=2, providers=0, findings=_DYNAMIC), fixed=_PASS),
    dict(id="C13 control", title="the same loop with a short log macro",
         config="loop-short", field=None, current=_PASS),
    dict(id="C14", title="helper that prints its pointer argument, private record",
         config="direct", field=_field("enqueue"), current=_NO_ROLE,
         fixed=dict(status="mismatch")),
    dict(id="C14 control", title="the same wrapper with a helper that prints no pointer",
         config="control", field=_field("enqueue"),
         current=dict(status="mismatch",
                      findings=[_f("mismatch", "LAYOUT_ALIGNMENT", "param[0].align"), _COPY])),
    dict(id="C14", title="helper that prints its pointer argument, record array",
         config="direct", field=_field("apply_ops"), current=_NO_ROLE, fixed=_VERIFIED),
    dict(id="C14 control", title="the same array with a helper that prints no pointer",
         config="control", field=_field("apply_ops"), current=_VERIFIED),
    dict(id="C15", title="fields read in a braced initializer", config="direct",
         field=_field("setup"), current=_NO_ROLE, fixed=_VERIFIED),
    dict(id="C15 control", title="the same fields read in assignments", config="control",
         field=_field("setup"), current=_VERIFIED),
    dict(id="C16", title="typed pointer assigned after its declaration", config="direct",
         field=_field("get_stats"), current=_NO_ROLE, fixed=_VERIFIED),
    dict(id="C16 control", title="the same pointer initialized", config="control",
         field=_field("get_stats"), current=_VERIFIED),
    dict(id="C16", title="output record cleared through the typed pointer",
         config="direct", field=_field("read_stats"), current=_NO_ROLE, fixed=_VERIFIED),
    dict(id="C16 control", title="the same record without the clear", config="control",
         field=_field("read_stats"), current=_VERIFIED),
    dict(id="C17", title="registration helper that reports the failure", config="helper",
         field=None,
         current=dict(exit=2, providers=0,
                      findings=[_f("unverified", "PROVIDER_UNRESOLVED"),
                                _f("unverified", "NO_COVERAGE")]),
         fixed=_PASS),
    dict(id="C17", title="count tested for truth before registering",
         config="guard-count", field=None,
         current=dict(exit=2, providers=0,
                      findings=[_f("unverified", "PROVIDER_DYNAMIC"), *_DYNAMIC]),
         fixed=_PASS),
    dict(id="C17", title="result converted with a conditional expression",
         config="guard-ternary", field=None,
         current=dict(exit=2, providers=PROVIDERS - 1,
                      findings=[_f("unverified", "PROVIDER_DYNAMIC")]),
         fixed=_PASS),
    dict(id="C17", title="registration inside a statement macro", config="guard-macro",
         field=None,
         current=dict(exit=2, providers=0,
                      findings=[_f("unverified", "PROVIDER_DYNAMIC"), *_DYNAMIC]),
         fixed=_PASS),
    dict(id="C18", title="loop that names the row first", config="loop-row", field=None,
         current=dict(exit=2, providers=0, findings=_DYNAMIC), fixed=_PASS),
    dict(id="C18", title="loop with a trace line before the call", config="loop-trace",
         field=None, current=dict(exit=2, providers=0, findings=_DYNAMIC), fixed=_PASS),
    dict(id="C19", title="getter that returns a status code", config="getter",
         field=NAME, current=_NO_PROVIDER, fixed=_VERIFIED),
    dict(id="C19", title="local pointer that names two tables in turn", config="reuse",
         field=NAME, current=_NO_PROVIDER, fixed=_VERIFIED),
    dict(id="P5", title="dependency file written during replay", config="user-deps",
         field=_NEW_FILES, current=dict(new_files=True),
         fixed=dict(new_files=False, exit=0)),
    dict(id="P6", title="assembler option that stops the run", config="as-option",
         field=None, current=dict(exit=2, findings=[_f("unverified", "INPUT")]),
         fixed=_PASS),
]
CCAC_SCENARIOS = [
    dict(id="V16", title="64-bit pointee with ccac", config="ccac", field=_field("get_time"),
         current=dict(status="mismatch",
                      findings=[_f("mismatch", "LAYOUT_ALIGNMENT", "param[0].align")]),
         fixed=_VERIFIED),
    dict(id="P5", title="ccac -Humake files written during replay", config="ccac-umake",
         field=_NEW_FILES, current=dict(new_files=True),
         fixed=dict(new_files=False, exit=0)),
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
    for key, value in expected.items():
        actual = observed.get(key)
        if key == "findings":
            if sorted(value) != actual:
                return False
        elif isinstance(value, tuple):
            if actual not in value:
                return False
        elif actual != value:
            return False
    return True


def run_scenarios(build, guest_compiler, native_compiler, ccac=None):
    configs, scenarios = dict(CONFIGS), list(SCENARIOS)
    if ccac:
        configs.update(CCAC_CONFIGS)
        scenarios += CCAC_SCENARIOS
    guests, reports, written = {}, {}, {}
    for name, config in configs.items():
        compiler = ccac if config.get("ccac") else native_compiler
        try:
            database = native_db(build / ("native-" + name), compiler,
                                 config.get("reg", "register_direct.c"),
                                 config.get("flags", []))
        except subprocess.CalledProcessError:
            if not config.get("optional"):
                raise
            continue
        # The build directory can hold unrelated artifacts. Count new files only.
        existing = set(database.iterdir())
        app = config.get("app")
        if app is None:
            reports[name] = _checker(["lint", "--native-db", database])
        else:
            if app not in guests:
                guests[app] = guest_db(build / ("guest-" + app), guest_compiler, app)
            guest, wasm = guests[app]
            reports[name] = _checker(["check", "--native-db", database, "--guest-db", guest,
                                      "--wasm", wasm])
        written[name] = sorted(p.name for p in set(database.iterdir()) - existing)
    results = []
    # Wrong verdicts first, then coverage, then replay. Controls keep their place.
    scenarios.sort(key=lambda s: ("VCP".index(s["id"][0]), int(s["id"].split()[0][1:])))
    for scenario in scenarios:
        report = reports.get(scenario["config"])
        if report is None:
            results.append(dict(scenario, state="SKIPPED", observed=None))
            continue
        if scenario["field"] == _NEW_FILES:
            files = written[scenario["config"]]
            observed = dict(new_files=bool(files), exit=report["exit_code"], files=files)
        else:
            observed = _observe(report, scenario["field"])
        if _matches(observed, scenario["current"]):
            state = "REPRODUCED" if "fixed" in scenario else "OK"
        elif "fixed" in scenario and _matches(observed, scenario["fixed"]):
            state = "FIXED"
        else:
            state = "CHANGED"
        results.append(dict(scenario, state=state, observed=observed))
    return results, reports
