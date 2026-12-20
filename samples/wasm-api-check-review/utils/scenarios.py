"""Run the checker on each configuration and compare with the reviewed behavior."""

import json
import shlex
import shutil
import subprocess
import sys

from .build import HERE, NATIVE_FILES, ROOT, guest_db, native_db

CHECKER = ROOT / "test-tools/struct-layout-checker/main.py"
NAME = "demo_app_port_get_name"
PROVIDERS = 17


def _f(status, code, path=""):
    return (status, code, path)


def _field(name):
    return "demo_app_port_" + name


def _more(name):
    return "demo_app_more_" + name


def _extra(name):
    return "demo_app_extra_" + name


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

# The follow-up review. "files" adds native sources to a configuration. A "ccac"
# configuration uses the licensed driver, or a stand-in when none is given.
_CCAC_TARGET = ["-HL", "-Hnosdata", "-Hoff=Stackcheck_alloca", "-Hnocrt", "-Hnoarcexlib",
                "-Hld_cycles=1"]
_PROJECT = ["-DDEMO_LOOKUP_ROWS", "-DDEMO_LOG_BREAK"]
FOLLOWUP_CONFIGS = {
    "project": dict(reg="register_project.c"),
    "lookup-rows": dict(reg="register_project.c", flags=["-DDEMO_LOOKUP_ROWS"]),
    "log-break": dict(reg="register_project.c", flags=["-DDEMO_LOG_BREAK"]),
    "init-check": dict(reg="register_project.c", flags=["-DDEMO_INIT_CHECK"]),
    "reader-row": dict(reg="register_project.c", flags=["-DDEMO_READER_ROW"]),
    "reader-walk": dict(reg="register_project.c", flags=["-DDEMO_READER_WALK"]),
    "loop-macro-trace": dict(reg="register_project.c", flags=["-DDEMO_LOOP_TRACE"]),
    "loop-skip": dict(reg="register_project.c", flags=["-DDEMO_LOOP_SKIP"]),
    "search": dict(files=["lookup_bsearch.c"]),
    "search-linear": dict(files=["lookup_bsearch.c"], flags=["-DDEMO_CONTROL"]),
    "combined": dict(reg="register_project.c", files=["lookup_bsearch.c"], flags=_PROJECT),
    "partial": dict(reg="register_partial.c", app="app_status.c"),
    "status": dict(app="app_status.c"),
    "more": dict(reg="register_more.c", files=["port_more.c"], app="app_more.c"),
    "more-control": dict(reg="register_more.c", files=["port_more.c"], app="app_more.c",
                         flags=["-DDEMO_CONTROL"]),
    "deferred-log": dict(app="app_port.c", flags=["-DDEMO_LOG_DEFERRED"]),
    "wp-deps": dict(flags=["-Wp,-MD,deps.d"]),
    "ccac-target": dict(flags=_CCAC_TARGET, ccac=True, optional=True),
    "ccac-combined": dict(reg="register_project.c", files=["lookup_bsearch.c"],
                          flags=[*_CCAC_TARGET, *_PROJECT], ccac=True, optional=True),
}

_UNRESOLVED = dict(exit=2, providers=PROVIDERS,
                   findings=[_f("unverified", "PROVIDER_UNRESOLVED")])
_CONDITIONAL = dict(exit=2, providers=0,
                    findings=[_f("unverified", "PROVIDER_DYNAMIC"), *_DYNAMIC])
_TABLES = dict(exit=2, providers=0,
               findings=[_f("unverified", "TABLE_DYNAMIC"), _f("unverified", "TABLE_DYNAMIC"),
                         _f("unverified", "NO_COVERAGE")])
# The findings of these loops also depend on C21, so only the outcome is compared.
_LOOP = dict(exit=2, providers=0)
_INPUT = dict(exit=2, findings=[_f("unverified", "INPUT")])
FOLLOWUP_SCENARIOS = [
    dict(id="V19", title="variadic function that uses the pointee", config="more",
         field=_more("control"), current=_VERIFIED, fixed=dict(status="unverified")),
    dict(id="V19 control", title="the same wrapper with a log call only",
         config="more-control", field=_more("control"), current=_VERIFIED),
    dict(id="V19 control", title="pointer printed through a deferred logging macro",
         config="deferred-log", field=_field("enqueue"),
         current=dict(status="mismatch",
                      findings=[_f("mismatch", "LAYOUT_ALIGNMENT", "param[0].align"), _COPY])),
    dict(id="V19 control", title="the same macro before a record array",
         config="deferred-log", field=_field("apply_ops"), current=_VERIFIED),
    dict(id="V20", title="typed output filled from another layout", config="more",
         field=_more("pull"), current=_VERIFIED,
         fixed=dict(status=("mismatch", "unverified"))),
    dict(id="V20 control", title="the same output filled from its own type",
         config="more-control", field=_more("pull"), current=_VERIFIED),
    dict(id="V21", title="private copy with the field names in another order",
         config="more", field=_more("swap"),
         current=dict(status="unverified",
                      findings=[_f("unverified", "LAYOUT_PRIVATE_FIELD", "param[0].bytes"),
                                _f("unverified", "LAYOUT_PRIVATE_FIELD", "param[0].frame"),
                                _COPY]),
         fixed=dict(status="mismatch")),
    dict(id="V21 control", title="private copy with the same order", config="more-control",
         field=_more("swap"), current=dict(status="verified", findings=[_COPY])),
    dict(id="V22", title="private copy that stores the enum as a signed int",
         config="more", field=_more("level"),
         current=dict(status="mismatch",
                      findings=[_f("mismatch", "LAYOUT_TYPE", "param[0].speed"), _COPY]),
         fixed=_NOT_MISMATCH),
    dict(id="V22 control", title="the same field as an unsigned integer",
         config="more-control", field=_more("level"),
         current=dict(status="unverified",
                      findings=[_f("unverified", "LAYOUT_PRIVATE_TYPE", "param[0].speed"),
                                _COPY])),
    dict(id="V23", title="member array copied into another element layout",
         config="more", field=_more("sequence"), current=_VERIFIED,
         fixed=dict(status=("mismatch", "unverified"))),
    dict(id="V23 control", title="the same copy between equal element layouts",
         config="more-control", field=_more("sequence"), current=_VERIFIED),
    dict(id="C20", title="binary search over a registered table", config="search",
         field=None, current=_UNRESOLVED, fixed=_PASS),
    dict(id="C20 control", title="the same lookup as a linear search",
         config="search-linear", field=None, current=_PASS),
    dict(id="C21", title="getter called through the module table in a lookup",
         config="lookup-rows", field=None, current=_UNRESOLVED, fixed=_PASS),
    dict(id="C21 control", title="the same setup with direct getter calls",
         config="project", field=None, current=_PASS),
    dict(id="C22", title="statement macro with break before the loop", config="log-break",
         field=None, current=_CONDITIONAL, fixed=_PASS),
    dict(id="C22", title="C20, C21 and C22 in one build", config="combined", field=None,
         current=dict(exit=2, providers=0), fixed=_PASS),
    dict(id="C23", title="failed initialization check before the registrations",
         config="init-check", field=None, current=_CONDITIONAL, fixed=_PASS),
    dict(id="C24", title="bytes copied through a helper", config="more",
         field=_more("copy"),
         current=dict(status="unverified",
                      findings=[_f("unverified", "MEMORY_ROLE", "param[1]")]),
         fixed=_VERIFIED),
    dict(id="C24 control", title="the same bytes copied in the wrapper",
         config="more-control", field=_more("copy"), current=_VERIFIED),
    dict(id="C25", title="import of a module whose registration is complete",
         config="partial", field="demo_app_status_get", current=_NO_PROVIDER,
         fixed=_VERIFIED),
    dict(id="C25 control", title="the same import when every registration is complete",
         config="status", field="demo_app_status_get", current=_VERIFIED),
    dict(id="C26", title="input copied into a local record", config="more",
         field=_more("load"),
         current=dict(status="unverified",
                      findings=[_f("unverified", "MEMORY_ROLE", "param[0]"),
                                _f("unverified", "MEMORY_ROLE", "param[0]")]),
         fixed=_VERIFIED),
    dict(id="C26 control", title="the same input read through a typed pointer",
         config="more-control", field=_more("load"), current=_VERIFIED),
    dict(id="C26", title="output filled from a local record with another layout",
         config="more", field=_more("fill"), current=_NO_ROLE,
         fixed=dict(status="mismatch")),
    dict(id="C26 control", title="the same record assigned through a cast",
         config="more-control", field=_more("fill"), current=dict(status="mismatch")),
    dict(id="C27", title="lookup that names the row first", config="reader-row",
         field=None, current=_TABLES, fixed=_PASS),
    dict(id="C27", title="lookup that walks the table with its parameter",
         config="reader-walk", field=None, current=_TABLES, fixed=_PASS),
    dict(id="C27", title="loop with a trace line through a statement macro",
         config="loop-macro-trace", field=None, current=_LOOP, fixed=_PASS),
    dict(id="C27", title="loop that skips an empty table with continue",
         config="loop-skip", field=None, current=_LOOP, fixed=_PASS),
    dict(id="P7", title="ccac target options", config="ccac-target", field=None,
         current=_INPUT, fixed=_PASS),
    dict(id="P7", title="ccac target options with C20, C21 and C22",
         config="ccac-combined", field=None, current=_INPUT, fixed=_PASS),
    dict(id="P8", title="dependency file requested through the preprocessor",
         config="wp-deps", field=None, current=_INPUT, fixed=_PASS),
]

# The third review. Every configuration uses the host compiler.
_SETUP = "register_setup.c"
THIRD_CONFIGS = {
    "rows": dict(reg="register_rows.c", app="app_name.c"),
    "rows-search": dict(reg="register_rows.c", app="app_name.c",
                        flags=["-DDEMO_ROW_SEARCH"]),
    "rows-read": dict(reg="register_rows.c", app="app_name.c", flags=["-DDEMO_CONTROL"]),
    "owner": dict(reg="register_rows.c", app="app_name.c", flags=["-DDEMO_OWNER_HELPER"]),
    "owner-forward": dict(reg="register_rows.c", app="app_name.c",
                          flags=["-DDEMO_OWNER_HELPER", "-DDEMO_CONTROL"]),
    "extra": dict(reg="register_extra.c", files=["port_extra.c"], app="app_extra.c"),
    "extra-control": dict(reg="register_extra.c", files=["port_extra.c"], app="app_extra.c",
                          flags=["-DDEMO_CONTROL"]),
    "setup": dict(reg=_SETUP),
    "setup-once-int": dict(reg=_SETUP, flags=["-DDEMO_SETUP_ONCE_INT"]),
    "setup-out-var": dict(reg=_SETUP, flags=["-DDEMO_SETUP_OUT_VAR"]),
    "setup-single": dict(reg=_SETUP, flags=["-DDEMO_SETUP_SINGLE"]),
    "setup-null": dict(reg=_SETUP, flags=["-DDEMO_SETUP_NULL"]),
    "setup-void": dict(reg=_SETUP, flags=["-DDEMO_SETUP_VOID"]),
    "setup-result": dict(reg=_SETUP, flags=["-DDEMO_SETUP_RESULT"]),
    "setup-rows-mutable": dict(reg=_SETUP, flags=["-DDEMO_SETUP_ROWS_MUTABLE"]),
    "setup-rows-optional": dict(reg=_SETUP, flags=["-DDEMO_SETUP_ROWS_OPTIONAL"]),
}

_ALIGNED = dict(status="mismatch",
                findings=[_f("mismatch", "LAYOUT_ALIGNMENT", "param[0].align"), _COPY])
# The findings differ from shape to shape, so only the outcome is compared.
_NO_SETUP = dict(exit=2, providers=0)


def _setup(title, config):
    return dict(id="C32", title=title, config=config, field=None, current=_NO_SETUP,
                fixed=_PASS)


THIRD_SCENARIOS = [
    dict(id="V24", title="table row returned by a lookup and replaced by the caller",
         config="rows", field=NAME, current=_VERIFIED, fixed=dict(status="unverified")),
    dict(id="V24", title="the same row returned from a binary search",
         config="rows-search", field=NAME, current=_VERIFIED,
         fixed=dict(status="unverified")),
    dict(id="V24 control", title="the same lookup when the caller only tests the row",
         config="rows-read", field=NAME, current=_VERIFIED),
    dict(id="V25", title="leading bytes of a byte buffer copied into a record",
         config="extra", field=_extra("head"),
         current=dict(status="mismatch",
                      findings=[_f("mismatch", "MEMORY_ROLE", "param[0]")]),
         fixed=_NOT_MISMATCH),
    dict(id="V25 control", title="the same bytes read one at a time",
         config="extra-control", field=_extra("head"), current=_VERIFIED),
    dict(id="V25", title="first member of the guest record copied on its own",
         config="extra", field=_extra("prefix"), current=dict(status="mismatch"),
         fixed=_NOT_MISMATCH),
    dict(id="V25 control", title="the whole guest record copied",
         config="extra-control", field=_extra("prefix"), current=_VERIFIED),
    dict(id="V26", title="member array of scalars copied into wider elements",
         config="extra", field=_extra("levels"), current=_VERIFIED,
         fixed=dict(status=("mismatch", "unverified"))),
    dict(id="V26 control", title="the same copy between equal element types",
         config="extra-control", field=_extra("levels"), current=_VERIFIED),
    dict(id="V27", title="argument list forwarded to a scanning function",
         config="extra", field=_extra("scan"), current=_VERIFIED,
         fixed=dict(status="unverified")),
    dict(id="V27 control", title="argument list forwarded to a printing function",
         config="extra-control", field=_extra("scan"), current=_VERIFIED),
    dict(id="V28", title="registration helper without a definition", config="owner",
         field=NAME, current=_VERIFIED, fixed=dict(status="unverified")),
    dict(id="V28 control", title="the same helper as a forwarding function",
         config="owner-forward", field=NAME, current=_VERIFIED),
    dict(id="C28", title="address of a typed parameter printed as an integer",
         config="extra", field=_extra("trace"), current=_NO_ROLE, fixed=_VERIFIED),
    dict(id="C28 control", title="the same address printed as a pointer",
         config="extra-control", field=_extra("trace"), current=_VERIFIED),
    dict(id="C28", title="address of an erased parameter printed as an integer",
         config="extra", field=_extra("note"), current=_NO_ROLE, fixed=_VERIFIED),
    dict(id="C28 control", title="the same address printed as a pointer",
         config="extra-control", field=_extra("note"), current=_VERIFIED),
    dict(id="C29", title="record read through a cast and copied from the same pointer",
         config="extra", field=_extra("both"), current=_NO_ROLE, fixed=_VERIFIED),
    dict(id="C29", title="record read through a cast and copied from the typed pointer",
         config="extra", field=_extra("keep"), current=_NO_ROLE, fixed=_VERIFIED),
    dict(id="C29 control", title="the same record copied by assignment",
         config="extra-control", field=_extra("both"), current=_VERIFIED),
    dict(id="C29", title="unpacked private copy read in place and also copied",
         config="extra", field=_extra("twice"), current=_NO_ROLE,
         fixed=dict(status="mismatch")),
    dict(id="C29 control", title="the same record read in place only",
         config="extra-control", field=_extra("twice"), current=_ALIGNED),
    dict(id="C30", title="scalar read with a byte copy", config="extra",
         field=_extra("word"), current=_NO_ROLE, fixed=_VERIFIED),
    dict(id="C30 control", title="the same scalar read through a typed pointer",
         config="extra-control", field=_extra("word"), current=_VERIFIED),
    dict(id="C31", title="input copied into a record reached through a pointer",
         config="extra", field=_extra("slot"), current=_NO_ROLE,
         fixed=dict(status="mismatch")),
    dict(id="C31 control", title="the same input copied into the record itself",
         config="extra-control", field=_extra("slot"), current=dict(status="mismatch")),
    _setup("repeat guard in a function that returns 0 for success", "setup-once-int"),
    _setup("one exit label with the result in a variable", "setup-out-var"),
    _setup("one return statement after guarded steps", "setup-single"),
    _setup("setup that returns a handle or NULL", "setup-null"),
    _setup("entry function without a result", "setup-void"),
    _setup("loop that stores the result before testing it", "setup-result"),
    _setup("module table that is not declared const", "setup-rows-mutable"),
    _setup("module table with a row that has no getter", "setup-rows-optional"),
    dict(id="C32 control", title="loop over a const module table", config="setup",
         field=None, current=_PASS),
]

# The fourth review. Every configuration uses the host compiler. "statements"
# lists reviewed registration statements for the registration file. "tree"
# builds the native library from a copy of the sources in the build directory,
# "shift" adds one comment line to a file of that copy first, and "baseline"
# compares the run with the stored report of an earlier configuration.
_NEXT = dict(reg="register_next.c", files=["port_next.c"], app="app_next.c")
_STATED = [dict(module="port", table="port_natives"),
           dict(module="status", table="status_natives")]
_SHAPES = "register_shapes.c"
FOURTH_CONFIGS = {
    "next": dict(_NEXT),
    "next-control": dict(_NEXT, flags=["-DDEMO_CONTROL"]),
    "alt": dict(reg="register_alt.c", app="app_name.c",
                statements=[dict(module="port", table="port_natives_v2"),
                            dict(module="port", table="port_natives")]),
    "alt-one": dict(reg="register_alt.c", app="app_name.c", flags=["-DDEMO_CONTROL"],
                    statements=[dict(module="port", table="port_natives")]),
    "shape": dict(reg=_SHAPES),
    "shape-labels": dict(reg=_SHAPES, flags=["-DDEMO_SHAPE_LABELS"]),
    "shape-int": dict(reg=_SHAPES, flags=["-DDEMO_SHAPE_INT"]),
    "shape-chain": dict(reg=_SHAPES, flags=["-DDEMO_SHAPE_CHAIN"]),
    "shape-clear": dict(reg=_SHAPES, flags=["-DDEMO_SHAPE_CLEAR"]),
    "stated": dict(reg="register_stated.c", statements=_STATED),
    "stated-loop": dict(reg="register_stated.c", flags=["-DDEMO_STATED_LOOP"],
                        statements=_STATED),
    "stated-helper": dict(reg="register_stated.c", flags=["-DDEMO_STATED_HELPER"],
                          statements=_STATED),
    # The copy is changed by the last configuration, so the order matters.
    "tree-control": dict(app="app_port.c", tree=True, flags=["-DDEMO_CONTROL"]),
    "tree": dict(app="app_port.c", tree=True),
    "tree-again": dict(app="app_port.c", tree=True, baseline="tree"),
    "tree-new": dict(app="app_port.c", tree=True, baseline="tree-control"),
    "tree-moved": dict(app="app_port.c", tree=True, baseline="tree", shift="port.c"),
}


def _next(name):
    return "demo_app_next_" + name


def _extent(title, name):
    return dict(id="C33", title=title, config="next", field=_next(name), current=_NO_ROLE,
                fixed=_VERIFIED)


def _extent_control(title, name):
    return dict(id="C33 control", title=title, config="next-control", field=_next(name),
                current=_VERIFIED)


def _shape(title, config):
    return dict(id="C35", title=title, config=config, field=None, current=dict(exit=2),
                fixed=_PASS)


_STATED_NAME = dict(status="stated", findings=[])
FOURTH_SCENARIOS = [
    dict(id="V29", title="address passed as an integer to a function that reads its list",
         config="next", field=_next("ctl"), current=_VERIFIED,
         fixed=dict(status="unverified")),
    dict(id="V29 control", title="the same address passed as a pointer",
         config="next-control", field=_next("ctl"), current=dict(status="unverified")),
    dict(id="V29", title="address passed through an integer parameter of a helper",
         config="next", field=_next("post"), current=_VERIFIED,
         fixed=dict(status="unverified")),
    dict(id="V29 control", title="the same address through a pointer parameter",
         config="next-control", field=_next("post"), current=dict(status="unverified")),
    dict(id="V30", title="two alternative registrations, both stated", config="alt",
         field=NAME, current=_STATED_NAME, fixed=dict(status=("mismatch", "unverified"))),
    dict(id="V30 control", title="one conditional registration, stated",
         config="alt-one", field=NAME, current=_STATED_NAME),
    _extent("bytes copied into 64-bit storage with the checked size", "hist"),
    _extent_control("the same bytes copied into byte storage", "hist"),
    _extent("bytes copied into 16-bit storage with a bounded length", "samples"),
    _extent_control("the same bytes copied into byte storage", "samples"),
    _extent("record copied with the size that was compared with it", "checked"),
    _extent_control("the same record copied with sizeof", "checked"),
    _extent("result record copied out with the checked size", "fill"),
    _extent_control("the same result copied out with sizeof", "fill"),
    _extent("words copied into an array with the size of the array", "words"),
    _extent_control("the same words read through a typed pointer", "words"),
    dict(id="C34", title="typed parameter copied whole into an identical private record",
         config="next", field=_next("same"), current=_NO_ROLE, fixed=_VERIFIED),
    dict(id="C34 control", title="the same fields assigned one by one",
         config="next-control", field=_next("same"), current=_VERIFIED),
    _shape("cleanup label before the result label", "shape-labels"),
    _shape("one exit label with an integer result", "shape-int"),
    _shape("guarded steps with a step that is no registration", "shape-chain"),
    _shape("static initialization arguments cleared before use", "shape-clear"),
    dict(id="C35 control", title="failure returns before two plain registrations",
         config="shape", field=None, current=_PASS),
    dict(id="G1", title="statements for a loop that registers two modules",
         config="stated-loop", field=None, current=dict(exit=2), fixed=_PASS),
    dict(id="G1", title="statements for a helper that registers two modules",
         config="stated-helper", field=None, current=dict(exit=2), fixed=_PASS),
    dict(id="G1 control", title="statements for two separate calls", config="stated",
         field=None, current=_PASS),
    dict(id="G2", title="stored report after one comment line was added to a source",
         config="tree-moved", field=None, current=dict(exit=1), fixed=dict(exit=0)),
    dict(id="G2 control", title="stored report with unchanged sources",
         config="tree-again", field=None, current=dict(exit=0)),
    dict(id="G2 control", title="stored report and one new finding", config="tree-new",
         field=None, current=dict(exit=2)),
]

# Takes the ccac -H options and compiles for a 32-bit host, so that the replay
# of ccac commands can be exercised without the licensed compiler.
_STAND_IN = """#!/bin/sh
for arg do
    shift
    case $arg in -H*) ;; *) set -- "$@" "$arg" ;; esac
done
exec {compiler} -m32 -fshort-enums -D__CCAC__=1 -D__LITTLE_ENDIAN__=1 "$@"
"""


def _stand_in(build, compiler):
    driver = build / "stand-in/ccac"
    driver.parent.mkdir(parents=True, exist_ok=True)
    driver.write_text(_STAND_IN.format(compiler=shlex.quote(str(compiler))))
    driver.chmod(0o755)
    return str(driver)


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


def _statements(build, name, config):
    """Write the reviewed statements of one configuration and return the option."""
    rules = [dict(rule, source=str(HERE / "native" / config["reg"]),
                  reason="Reviewed for the review sample")
             for rule in config.get("statements", [])]
    if not rules:
        return []
    path = build / ("statements-" + name + ".json")
    path.write_text(json.dumps(rules, indent=1))
    return ["--registration-statements", path]


def _tree(build):
    """Copy the native sources into the build directory, replacing earlier copies."""
    tree = build / "tree"
    for directory in ("native", "shared"):
        shutil.copytree(HERE / directory, tree / directory, dirs_exist_ok=True)
    return tree


def run_scenarios(build, guest_compiler, native_compiler, ccac=None, followup=False,
                  third=False, fourth=False):
    if fourth:
        configs, scenarios = dict(FOURTH_CONFIGS), list(FOURTH_SCENARIOS)
    elif third:
        configs, scenarios = dict(THIRD_CONFIGS), list(THIRD_SCENARIOS)
    elif followup:
        configs, scenarios = dict(FOLLOWUP_CONFIGS), list(FOLLOWUP_SCENARIOS)
        ccac = ccac or _stand_in(build, native_compiler)
    else:
        configs, scenarios = dict(CONFIGS), list(SCENARIOS)
        if ccac:
            configs.update(CCAC_CONFIGS)
            scenarios += CCAC_SCENARIOS
    guests, reports, written = {}, {}, {}
    tree = _tree(build) if any(c.get("tree") for c in configs.values()) else None
    for name, config in configs.items():
        compiler = ccac if config.get("ccac") else native_compiler
        if config.get("shift"):
            source = tree / "native" / config["shift"]
            source.write_text("/* One more comment line. */\n" + source.read_text())
        try:
            database = native_db(build / ("native-" + name), compiler,
                                 config.get("reg", "register_direct.c"),
                                 config.get("flags", []),
                                 [*NATIVE_FILES, *config.get("files", [])],
                                 tree if config.get("tree") else HERE)
        except subprocess.CalledProcessError:
            if not config.get("optional"):
                raise
            continue
        # The build directory can hold unrelated artifacts. Count new files only.
        existing = set(database.iterdir())
        options = _statements(build, name, config)
        if config.get("baseline"):
            stored = build / ("report-" + config["baseline"] + ".json")
            stored.write_text(json.dumps(reports[config["baseline"]]))
            options += ["--baseline", stored]
        app = config.get("app")
        if app is None:
            reports[name] = _checker(["lint", "--native-db", database, *options])
        else:
            if app not in guests:
                guests[app] = guest_db(build / ("guest-" + app), guest_compiler, app)
            guest, wasm = guests[app]
            reports[name] = _checker(["check", "--implementation", "--native-db", database,
                                      "--guest-db", guest, "--wasm", wasm, *options])
        written[name] = sorted(p.name for p in set(database.iterdir()) - existing)
    results = []
    # Wrong verdicts first, then coverage, replay and the gate options. Controls keep
    # their place.
    scenarios.sort(key=lambda s: ("VCPG".index(s["id"][0]), int(s["id"].split()[0][1:])))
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
