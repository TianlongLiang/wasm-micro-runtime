from bindings import providers, resolve


def facts(name="table", rows=None, calls=None):
    return [{"source": "/project/api.c", "tables": [{"name": name, "rows": rows or [
        {"index": 0, "name": "foo", "function": "foo_impl", "signature": "(i)i"}]}],
        "functions": [{"name": "foo_impl", "params": [], "defined": True}],
        "registration_calls": calls or []}]


def mapping(table="table", module="env", count=1):
    return {"source": "/project/api.c", "table": table, "module": module, "count": count, "mode": "normal"}


def test_explicit_provider_mapping_and_function_link():
    registrations, findings = providers(facts(), {"providers": [mapping()]})
    assert not findings
    assert registrations[0]["function"]["name"] == "foo_impl"
    assert resolve({"module": "env", "field": "foo", "kind": "function"}, registrations) == registrations[0]
    assert resolve({"module": "other", "field": "foo", "kind": "function"}, registrations) is None


def test_per_table_underscore_order_and_last_registration_wins():
    fs = facts() + facts("later", [{"index": 0, "name": "_foo", "function": "foo_impl", "signature": "(i)i"}])
    regs, errors = providers(fs, {"providers": [mapping(), mapping("later")]})
    assert not errors
    assert resolve({"module": "env", "field": "_foo"}, regs)["table"] == "later"
    # Earlier table has exact _foo, newest table has foo. WAMR tries the alias
    # in the newest table before proceeding to the earlier exact match.
    regs, errors = providers(fs, {"providers": [mapping("later"), mapping()]})
    assert not errors
    assert resolve({"module": "env", "field": "_foo"}, regs)["table"] == "table"


def test_aliases_and_active_count():
    regs, errors = providers(facts(), {"providers": [mapping(module="wasi_unstable"), mapping(module="wasi_snapshot_preview1")]})
    assert not errors
    assert len(regs) == 2
    regs, errors = providers(facts(), {"providers": [mapping(count=0)]})
    assert not regs and not errors


def test_stale_mapping_duplicate_and_no_silent_env_default():
    regs, errors = providers(facts(), {"providers": [mapping("missing")]})
    assert not regs and errors
    regs, errors = providers(facts(), {"providers": [mapping(count=2)]})
    assert not regs and errors
    fs = facts(rows=[{"index": i, "name": "foo", "function": "foo_impl", "signature": "()"} for i in range(2)])
    regs, errors = providers(fs, {"providers": [mapping(count=2)]})
    assert errors and any(x["code"] == "DUPLICATE_PROVIDER" for x in errors)
    regs, errors = providers(facts(), {})
    assert not regs and errors


def test_cross_file_external_definition_linking_and_internal_scope():
    fs = facts()
    fs[0]["functions"][0]["defined"] = False
    fs.append({"source": "/project/impl.c", "functions": [{"name": "foo_impl", "defined": True, "internal": False, "params": []}], "tables": []})
    regs, errors = providers(fs, {"providers": [mapping()]})
    assert not errors
    assert regs[0]["function"]["defined"]
    fs[1]["functions"][0]["internal"] = True
    regs, errors = providers(fs, {"providers": [mapping()]})
    assert not errors
    assert not regs[0]["function"]["defined"]


def test_core_getter_cross_file_root_and_both_wasi_aliases():
    fs = facts()
    fs[0]["getters"] = [{"function": "get_apis", "table": "table", "count": 1, "internal": False}]
    fs.append({"source": "/project/core.c", "call_edges": [{"caller": "start", "function": "wasm_native_init"}],
               "registration_calls": [{"caller": "wasm_native_init", "getter": "get_apis", "table": None,
                                       "count": None, "mode": "normal", "module": module}
                                      for module in ["wasi_unstable", "wasi_snapshot_preview1"]]})
    rows, errors = providers(fs, {"roots": ["start"]})
    assert not errors
    assert {r["module"] for r in rows} == {"wasi_unstable", "wasi_snapshot_preview1"}
    assert all(r["source"] == "/project/api.c" for r in rows)


def test_runtime_init_args_direct_and_wasi_thread_spawn():
    fs = facts(rows=[{"index": 0, "name": "thread-spawn", "function": "foo_impl", "signature": "(i)i"}],
               calls=[{"caller": "main", "module": "wasi", "table": "table", "count": 1,
                       "mode": "normal", "function": "wasm_runtime_full_init"}])
    rows, errors = providers(fs, {"roots": ["main"]})
    assert not errors
    assert resolve({"module": "wasi", "field": "thread-spawn"}, rows)


def test_unknown_cross_caller_order_is_reported():
    fs = facts(calls=[{"caller": caller, "module": "env", "table": "table", "count": 1, "mode": "normal"}
                      for caller in ["first", "second"]])
    rows, errors = providers(fs, {"roots": ["first", "second"]})
    assert rows
    assert any(x["code"] == "PROVIDER_ORDER" for x in errors)


def test_plugin_getter_binding_requires_lifecycle_mapping():
    fs = facts()
    fs[0]["getters"] = [{"function": "get_native_lib", "table": "table", "count": 1, "module": "plugin"}]
    rows, errors = providers(fs, {})
    assert not rows and errors
    rows, errors = providers(fs, {"providers": [mapping(module="plugin")]})
    assert not errors
    assert rows[0]["module"] == "plugin"


def test_dynamic_registration_requires_mapping_but_known_count_guard_does_not():
    fs = facts(calls=[{"caller": "main", "module": "env", "table": "table", "count": 1,
                       "mode": "normal", "conditional": True}])
    _, errors = providers(fs, {"roots": ["main"]})
    assert any(x["code"] == "PROVIDER_DYNAMIC" for x in errors)
    fs[0]["registration_calls"][0]["count_guard"] = True
    _, errors = providers(fs, {"roots": ["main"]})
    assert not errors
    fs[0]["tables"][0]["rows"][0].update(signature=None, signature_known=False, signature_state="unresolved")
    rows, _ = providers(fs, {"providers": [mapping()]})
    assert rows[0]["signature_known"] is False
    assert rows[0]["signature_state"] == "unresolved"


def test_mutated_table_never_passes_even_with_an_explicit_mapping():
    fs = facts()
    fs[0]["tables"][0]["dynamic"] = True
    _, errors = providers(fs, {"providers": [mapping()]})
    assert any(x["code"] == "TABLE_DYNAMIC" for x in errors)


def test_external_table_mutated_from_another_translation_unit():
    fs = facts()
    fs.append({"source": "/project/mutation.c", "dynamic_tables": ["table"]})
    _, errors = providers(fs, {"providers": [mapping()]})
    assert any(x["code"] == "TABLE_DYNAMIC" for x in errors)
    fs[0]["tables"][0]["internal"] = True
    _, errors = providers(fs, {"providers": [mapping()]})
    assert not errors


def test_registration_function_identity_selects_the_exact_overload():
    fs = facts()
    selected = dict(fs[0]["functions"][0], id="source:4:foo", params=[{"kind": "int", "size": 4}])
    other = dict(selected, id="source:9:foo", params=[{"kind": "int", "size": 8}])
    fs[0]["functions"] = [other, selected]
    fs[0]["tables"][0]["rows"][0]["function_id"] = selected["id"]
    rows, errors = providers(fs, {"providers": [mapping()]})
    assert not errors
    assert rows[0]["function"] is selected


def test_native_feature_macros_are_validated_and_preserved():
    fs = facts()
    fs[0]["feature_macros"] = {"WASM_ENABLE_REF_TYPES": 0, "WASM_ENABLE_GC": 0}
    rows, errors = providers(fs, {"providers": [mapping()], "features": {"reference_types": True}})
    assert any(x["code"] == "FEATURE_CONFIG" for x in errors)
    assert rows[0]["features"]["reference_types"] is False
    rows, errors = providers(fs, {"providers": [mapping()], "features": {"reference_types": False}})
    assert not errors


def test_unknown_and_cross_unit_conflicting_native_features_are_incomplete():
    fs = facts()
    fs[0]["feature_macros"] = {"WASM_ENABLE_REF_TYPES": None}
    _, errors = providers(fs, {"providers": [mapping()]})
    assert any(x["code"] == "FEATURE_CONFIG" for x in errors)
    fs[0]["feature_macros"]["WASM_ENABLE_REF_TYPES"] = 0
    fs.append({"source": "/project/other.c", "feature_macros": {"WASM_ENABLE_REF_TYPES": 1}})
    _, errors = providers(fs, {"providers": [mapping()]})
    assert any(x["code"] == "FEATURE_CONFIG" for x in errors)
