"""Body evidence and helper probes require an explicit implementation scope."""

import copy

import pytest

from utils.checks.bindings import providers
from utils.compiler.batches import Measurements
from utils.compiler.commands import Command
from utils.compiler.layouts import roots

from ..ast_helpers import NATIVE_SYMBOLS, extract


def test_default_provider_keeps_the_registered_declaration(tmp_path):
    facts = extract(
        tmp_path,
        NATIVE_SYMBOLS + """
typedef struct {unsigned value;} Data;
static int consume(void *env, void *p, unsigned n) {
 return ((Data *)p)->value;
}
static int wrap(void *env,Data *p) {return consume(env,p,sizeof(*p));}
static NativeSymbol table[]={{"read",wrap,"(*)i",0}};
void install(void){wasm_runtime_register_natives("env",table,1);}
""",
    )
    original = next(f for f in facts["functions"] if f["name"] == "wrap")
    rows, errors = providers([facts])
    assert not errors
    assert rows[0]["function"]["params"] == original["params"]
    assert "memory_evidence" not in rows[0]["function"]
    assert "_helper_layout_checks" not in rows[0]["function"]
    full, errors = providers([facts], implementation=True)
    assert not errors
    assert full[0]["function"] is not original
    assert "_helper_layout_checks" in full[0]["function"]
    assert "_helper_layout_checks" not in original


def test_default_roots_ignore_even_preexisting_inferred_evidence():
    function = {
        "params": [{}, {"pointee": {"kind": "record", "record": "declared"}}],
        "memory_evidence": [
            {"kind": "record_cast", "native_type": {"kind": "record", "record": "inferred"}},
            {
                "kind": "member_copy",
                "source_type": {"kind": "record", "record": "source"},
                "native_type": {"kind": "record", "record": "destination"},
            },
        ],
    }
    assert roots(function, native=True) == {"declared"}
    assert roots(function, native=True, implementation=True) == {
        "declared",
        "inferred",
        "source",
        "destination",
    }


@pytest.mark.parametrize("implementation", [False, True])
def test_probe_roots_and_app_counts_follow_the_selected_scope(tmp_path, implementation):
    caller_dir, helper_dir = tmp_path / "caller", tmp_path / "helper"
    caller_dir.mkdir()
    helper_dir.mkdir()
    caller = extract(
        caller_dir,
        """
typedef struct {unsigned value;} Data;
typedef struct {unsigned tag,value;} Extra;
int wrap(void *env,Data *p){return p->value;}
""",
    )
    helper = extract(
        helper_dir,
        """
typedef struct {unsigned long long value;} Data;
int consume(Data *p){return p->value;}
""",
    )
    for scope, directory in [(caller, caller_dir), (helper, helper_dir)]:
        scope["_command"] = Command("gcc", directory / "fixture.c", [], directory)
    fn = copy.deepcopy(next(f for f in caller["functions"] if f["name"] == "wrap"))
    declared = fn["params"][1]["pointee"]
    extra = next(r for r in caller["records"] if r["name"] == "Extra")
    observed = next(f for f in helper["functions"] if f["name"] == "consume")["params"][0][
        "pointee"
    ]
    fn["memory_evidence"] = [
        {
            "kind": "record_cast",
            "param": 0,
            "native_type": {"kind": "record", "record": extra["id"]},
        }
    ]
    fn["_helper_layout_checks"] = [
        {
            "param": 0,
            "caller_type": declared,
            "helper_type": observed,
            "unit": helper,
        }
    ]
    before = copy.deepcopy(fn["memory_evidence"])
    measured = Measurements([(fn, caller)], native=True, implementation=implementation)
    expected = 3 if implementation else 1
    assert measured.count == expected
    assert measured.count_for([{"function": fn, "unit": caller, "mode": "normal"}]) == expected
    assert (
        {"kind": "typed_reinterpretation", "param": 0} in fn["memory_evidence"]
    ) == implementation
    if not implementation:
        assert fn["memory_evidence"] == before
        assert measured.unit(helper) is helper
