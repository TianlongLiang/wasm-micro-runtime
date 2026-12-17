"""Resolve only registrations and definitions visible in the C build."""
from utils.bindings import providers, resolve


def call(**changes):
    return dict({"caller": "init", "function": "wasm_runtime_register_natives",
                 "module": "env", "table": "api", "count": 1, "mode": "normal",
                 "conditional": False, "unresolved": False, "getter": None,
                 "location": "api.c:1"}, **changes)


def table(name="api", *fields):
    return {"name": name, "internal": False, "rows": [
        {"name": f, "function": "impl", "signature": "(i)i"} for f in fields or ("foo",)]}


def unit(*calls, source="api.c"):
    return {"source": source, "target": "x86_64-pc-linux-gnu", "tables": [table()],
            "functions": [{"name": "impl", "defined": True}], "registration_calls": calls,
            "getters": [], "dynamic_tables": [], "feature_macros": {}}


def test_exact_name_then_underscore_alias_in_newest_table_first():
    u = unit(call(), call(table="later"))
    u["tables"] = [table("api", "_foo"), table("later", "foo", "_foo")]
    imp = {"module": "env", "field": "_foo"}
    rows, errors = providers([u])
    assert not errors and len(rows) == 2
    assert resolve(imp, rows)["table"] == "later"
    assert resolve(dict(imp, module="other"), rows) is None
    u["registration_calls"][1]["count"] = 2
    assert resolve(imp, providers([u])[0])["field"] == "_foo"


def test_cross_file_getter_and_wrapper_definitions_respect_internal_linkage():
    caller = unit(*(call(module=m, getter="get_api", table=None, count=None)
                    for m in ("wasi_unstable", "wasi_snapshot_preview1")), source="init.c")
    caller["tables"] = []
    api = unit()
    api["getters"] = [{"function": "get_api", "table": "api", "count": 1, "unresolved": False}]
    api["functions"][0]["defined"] = False
    rows, errors = providers([api, caller])
    assert not errors and len(rows) == 2
    assert all(r["unit"] is caller for r in rows)
    caller["functions"][0]["internal"] = True
    assert providers([api, caller])[0][0]["function"] is None
    api["getters"][0]["internal"] = True
    assert providers([api, caller])[1][0]["code"] == "GETTER_UNRESOLVED"


def test_incomplete_registration_and_mutable_table():
    for registration in (call(table="missing"), call(count=2), call(module=None),
                         call(conditional=True, count_guard=False), call(unresolved=True)):
        assert providers([unit(registration)])[1]
    u = unit(call(conditional=True, count_guard=True))
    assert not providers([u])[1]
    other = unit(source="other.c")
    other.update(tables=[], dynamic_tables=["api"])
    assert providers([u, other])[1][0]["code"] == "TABLE_DYNAMIC"
    u["tables"][0]["internal"] = True
    assert not providers([u, other])[1]
    u["tables"][0]["dynamic"] = True
    assert providers([u])[1][0]["code"] == "TABLE_DYNAMIC"


def test_ambiguous_order_and_duplicates():
    u = unit(call(), call(caller="other", table="later"))
    u["tables"].append(table("later", "bar"))
    assert not providers([u])[1]
    u["tables"][1] = table("later", "_foo")
    assert providers([u])[1][0]["code"] == "PROVIDER_ORDER"
    u["tables"][1] = table("later", "bar", "bar")
    u["registration_calls"][1]["count"] = 2
    assert providers([u])[1][0]["code"] == "DUPLICATE_PROVIDER"


def test_inconsistent_feature_macros():
    u = unit(call())
    u["feature_macros"] = {"WAMR_BUILD_REF_TYPES": 1}
    assert providers([u])[0][0]["features"]["reference_types"]
    for value in (0, None):
        u["feature_macros"]["WASM_ENABLE_REF_TYPES"] = value
        assert providers([u])[1][0]["code"] == "FEATURE_CONFIG"
