"""Run the checker on each configuration and compare with the reviewed behavior."""

import json
import shlex
import subprocess
import sys

from .build import NATIVE_FILES, ROOT, guest_db, native_db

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


def run_scenarios(build, guest_compiler, native_compiler, ccac=None, followup=False,
                  third=False):
    if third:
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
    for name, config in configs.items():
        compiler = ccac if config.get("ccac") else native_compiler
        try:
            database = native_db(build / ("native-" + name), compiler,
                                 config.get("reg", "register_direct.c"),
                                 config.get("flags", []),
                                 [*NATIVE_FILES, *config.get("files", [])])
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
