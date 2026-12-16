# Checker profile reference

Start with the [quick start](../README.md) and [sample profile](sample.json). Version 1 paths resolve from the profile directory. Compilation database entries resolve from their own `directory`. Use direct Clang 21 commands with expanded arguments. Include generated headers, target flags and any SDK sysroot.

## Choose providers

`roots` names initialization functions. For dynamic loading or ambiguous ordering, replace `roots` with an ordered `providers` array, earliest first. Each entry selects the first `count` rows from a compiled table. For example, the following is the explicit equivalent of the sample registration.

```json
{
  "source": "../../../samples/wasm-host-struct-consistent/src/native_impl.c",
  "table": "native_symbols", "module": "env", "mode": "normal", "count": 4
}
```

Use `raw` for a raw registration. The checker verifies the wrapper shape and reports slot unpacking as unverified. `expected` accepts a list or the path to a JSON list. Optional `features` booleans are `reference_types`, `gc`, `stringref` and `memory64`. Conflicts with native macros are reported.

## Identify memory roles

When both declarations have typed record pointers, the checker infers the record. Otherwise, use `contracts` entries. For example, `fd_read` accepts an array of guest descriptors. Compare each descriptor to the native type that reads the guest bytes **before** conversion to host pointers.

```json
{
  "module": "wasi_snapshot_preview1", "field": "fd_read", "param": 1,
  "kind": "record_array", "direction": "in", "count_param": 2,
  "units": "elements", "guest": "__wasi_iovec_t", "native": "iovec_app_t",
  "fields": {"buf": "buf_offset", "buf_len": "buf_len"},
  "representations": {"buf": "wasm32_offset"}
}
```

`param` counts from zero after the execution environment. The descriptors are inputs even though their buffers receive data. `wasm32_offset` maps a guest pointer to an unsigned 32-bit offset.

| Role | Required evidence |
| --- | --- |
| `record`, `scalar` | Compatible pointee types on both sides |
| `record_array` | Record pair and `count_param` in `elements` |
| `buffer` | Byte or void pointers and `length_param` in `bytes` |
| `string` | Character pointers |
| `opaque_handle`, `offset` | Review `reason` and, for offsets, record names or scalar `native_type` |
| `translated` | Reports unverified because the checker cannot prove the conversion |

For a typed facade, add `module`, `field` and `function` to `declarations`. An optional `source` disambiguates guest translation units. A `narrow` rule needs `module`, `field`, `param`, `size` in bytes and a target-specific `reason`. Exclude a function in `external` only with its `module`, `field`, `provider` and `reason`. Use `allow_empty` only for intentionally empty scopes.

## Supply a schema for another guest language

Set `"guest": {"schema": "guest-schema.json"}` and skip `capture`. A schema is bound to the final module and labeled `declared`. This example describes an import accepting a pointer to an unsigned 32-bit value.

```json
{
  "version": 1, "sha256": "replace with the module SHA-256 hex digest",
  "endian": "little",
  "guest_declarations": [
    {"module": "env", "field": "read_value", "function": "read_value"}
  ],
  "functions": [{
    "name": "read_value", "variadic": false,
    "params": [{"kind": "pointer", "size": 4,
                "pointee": {"kind": "int", "size": 4, "align": 4, "signed": false}}],
    "result": {"kind": "void"}
  }],
  "records": []
}
```

A record pointee uses `"kind": "record"` and a `record` ID. Add a `records` entry with `id`, `name`, `size`, `align`, `endian` and `fields` containing `name`, byte `offset` and `type`. See the [compiler facts](../extractor/records.cpp) and [schema test](../tests/test_api_e2e.py).
