# WAMR import and layout checker

Check whether a linked wasm32 guest can call the native functions in one WAMR build. A successful check covers three agreements.

| Check | Evidence | Example failure |
| --- | --- | --- |
| Call | Linked import type and active `NativeSymbol` entry | The guest imports `i64` where the signature says `i32` |
| Prototype | Registration mode and native C function | The wrapper takes a 64-bit `size_t` for `i` |
| Memory | Guest declaration and native view of the same bytes | Short enums move the following fields |

```text
Host compile commands ──▶ Clang AST ──▶ Registrations and wrappers ──┐
                                                                     ▼
Linked Wasm ──▶ LLVM import and type reader ──────────────▶ Resolve each import
                                                                     │
                                                                     ▼
                                                         Check call and prototype
                                                                     ▼
Guest commands or schema ───────────────────────────────▶ Compare memory layouts
                                                                     │
                                                                     ▼
                                                           Findings and coverage
```

## Run the sample

Use Linux x86-64, Python 3, CMake 3.20+, a C++17 compiler, LLVM and Clang 21 development files and [wasi-sdk 29](https://github.com/WebAssembly/wasi-sdk/releases/tag/wasi-sdk-29) at `/opt/wasi-sdk`. On Ubuntu with the LLVM 21 repository enabled, the native packages are `clang-21 llvm-21-dev libclang-21-dev libclang-cpp21-dev`. Start at the repository root.

```sh
cd test-tools/struct-layout-checker
cmake -S extractor -B build/extractor -DWAMR_LLVM_ROOT=/usr/lib/llvm-21
cmake --build build/extractor --parallel 2
export PATH="$PWD/build/extractor:/usr/lib/llvm-21/bin:$PATH"

python3 tests/fixtures/prepare_sample.py
python3 main.py lint --profile profiles/sample.json
python3 main.py check --profile profiles/sample.json --wasm build/sample/main.wasm
```

The [fixture](tests/fixtures/prepare_sample.py) builds both sides and captures the guest inputs after linking. Expect `PASS` for three imports and two record parameters. The host also registers `env.process_raw`, which this guest never calls. `lint` checks all four wrappers.

To reproduce a failure, change only the host enum flags.

```sh
python3 tests/fixtures/prepare_sample.py --short-enums
python3 main.py check --profile profiles/sample.json --wasm build/sample/main.wasm
```

```text
LAYOUT env.configure_device param[0].size guest=48 native=40
LAYOUT env.configure_device param[0].status guest=4 native=1
```

The call still resolves. The shorter enum shifts `channel` and `calibration`. Run `python3 tests/fixtures/prepare_sample.py` again to restore the matching build. The [runtime example](../../samples/wasm-host-struct-consistent/README.md) shows the values the host reads.

## How the checker follows an import

Consider this entry from the [native table](../../samples/wasm-host-struct-consistent/src/native_impl.c).

```c
{ "configure_device", configure_device_native, "(*~)i", NULL }
```

1. **Resolve.** [LLVM](extractor/wasm.cpp) reads the final module's types and imports, even after stripping. [Clang](extractor/native.cpp) reads the host tables, getters and registration calls with the selected build flags. [Lookup](bindings.py) searches the newest table first. Within each table it tries the exact field, then drops one leading underscore.
2. **Check the signature.** [The decoder](signatures.py) maps `(*~)i` to `(i32, i32) → i32`. The native wrapper takes `wasm_exec_env_t` first, then a converted pointer and a 32-bit byte length. An empty or absent signature supplies no automatic pointer conversion.
3. **Compare the bytes.** [Memory contracts](contracts.py) identify the record for each pointer. [Comparison](compare.py) follows nested records and arrays, checking offsets, sizes, alignment, byte order, type categories, signedness and enum values. The native compiler checks generated C assertions in the wrapper's include context.

A bare `*` checks one byte at runtime. The tool cannot prove buffer bounds, pointer lifetime, wrapper behavior or host calls to guest exports. Unsupported cases include memory64, raw argument unpacking, variadic adapters, multiple results, SIMD, unmodeled references, unions, bitfields and flexible arrays.

## How the extraction works

The Python driver never parses C or Wasm itself. It calls one C++ helper, `wamr-api-extract`, built from [extractor](extractor/) against LLVM and Clang 21. The helper has three modes and prints JSON facts.

| Mode | Input | Library | Output |
| --- | --- | --- | --- |
| `native` | One host source and its compile flags | Clang LibTooling, `RecursiveASTVisitor` | `NativeSymbol` tables, registration calls, prototypes, record layouts |
| `guest` | One guest source and its wasm32 flags | Same visitor | Import declarations, prototypes, record layouts |
| `wasm` | The final linked module | `llvm::object::WasmObjectFile` | Import names and core Wasm types |

### Compiler replay

[extract.py](extract.py) selects exactly one entry per source from the compilation database and replays it through the helper. It drops output and dependency flags such as `-o`, `-c` and `-MD`, keeps every other flag, and refuses response files, `-Xclang` and plugins it cannot replay faithfully. The `--target` must match the profile. The helper then sees the same macros, include paths and ABI flags as the real build, for example `-m32`, `-fshort-enums` and every `WASM_ENABLE_*` definition.

### Native AST

[native.cpp](extractor/native.cpp) visits the fully preprocessed translation unit. Macros such as `REG_NATIVE_FUNC` are already expanded and rows disabled by `#if` are already gone, so no text matching is involved.

- **Tables.** Every initialized array whose element type is `NativeSymbol` becomes a table. Each row records the name string (following `const` string aliases), the function as a resolved `FunctionDecl`, the signature as present, empty, `NULL` or unknown, and whether an attachment is set. A row the visitor cannot evaluate statically is reported, not guessed.
- **Registration calls.** Calls to `wasm_runtime_register_natives`, `wasm_native_register_natives`, their `_raw` variants, and `native_symbols` passed through `RuntimeInitArgs` to `wasm_runtime_full_init` link a module name to a table. The visitor walks parent statements to record whether the call is conditional.
- **Getters and dynamic tables.** Functions that return `NativeSymbol *` or fill a `NativeSymbol **`, such as the libc-wasi export getter, are followed. A table that is written to or passed to an unanalyzed function is marked dynamic, and the result becomes incomplete.
- **Call edges.** Every direct call is recorded so [bindings.py](bindings.py) can keep only registrations reachable from the profile `roots`.
- **Dependencies.** Every file the compiler opened is listed, so `capture` can hash it and detect stale evidence.

### Layouts from the compiler

[records.cpp](extractor/records.cpp) asks Clang for the layout instead of computing it. `ASTContext::getASTRecordLayout` gives the size, alignment and bit offset of every field for the replayed target. Each type is described by kind (integer, enum with its values, float, pointer, array or record), size, alignment and signedness. The same code runs for the native target and for wasm32, so both sides come from the same compiler logic with their own flags.

```json
{"name": "device_report", "size": 40, "align": 8, "fields": [
  {"name": "status",  "offset": 28, "type": {"kind": "enum", "size": 1}},
  {"name": "channel", "offset": 29, "type": {"kind": "int",  "size": 1}}]}
```

This is abbreviated native output for x86-64 with `-fshort-enums`. The wasm32 guest reports `status` with size 4 and `channel` at offset 32.

### Guest declarations

In `guest` mode the same visitor runs with the guest's wasm32 flags. Every function declared without a body outside system headers is a guest import declaration. Its module and field come from `__attribute__((import_module(...), import_name(...)))`, and default to `env` and the function name. These declarations give the pointer parameter types that the linked module no longer carries.

### Linked Wasm reader

[wasm.cpp](extractor/wasm.cpp) opens the final module with LLVM's object reader and rejects relocatable objects. For each import it writes the ordinal, module, field, kind and, for functions, the parameter and result types from the type section. It also reports memory64. Only the import and type sections are read, and these survive `strip`, so the module needs no debug info.

```json
{"ordinal": 0, "module": "env", "field": "configure_device",
 "kind": "function", "params": ["i32", "i32"], "results": ["i32"]}
```

### Joining the facts

Python joins the three outputs per import.

1. [bindings.py](bindings.py) orders reachable registrations like `wasm_native.c` does: newest table first, exact field, then one leading underscore removed.
2. [signatures.py](signatures.py) decodes the signature string and checks three pairs independently: signature against the linked import type, signature against the native C prototype for the target's pointer and integer widths, and the guest C declaration against its lowered Wasm type.
3. [contracts.py](contracts.py) picks the record behind each pointer, and [compare.py](compare.py) compares the guest and native layouts field by field.
4. [emit_asserts.py](emit_asserts.py) writes `_Static_assert` guards for the verified layout and compiles them in the wrapper's own translation unit.

## Check your build

Use a trusted compilation database. The checker executes compiler commands from it. Select a profile for the exact build and run the following steps.

```sh
python3 main.py lint --profile "$PROFILE"
# Run immediately after the guest build produces the final module.
python3 main.py capture --profile "$PROFILE" --wasm "$WASM"
python3 main.py check --profile "$PROFILE" --wasm "$WASM" --format json > report.json
```

`capture` writes `$WASM.api.json` with module, source and header hashes, compiler identities and flags. A stale file requires a rebuild and fresh capture. The build must supply the inputs that produced the module. Hashes alone cannot establish that relationship. Native lint needs no WASI SDK.

### Profiles

Copy [sample.json](profiles/sample.json). Paths resolve relative to the profile. For CMake use `-DCMAKE_EXPORT_COMPILE_COMMANDS=ON` with Ninja or Unix Makefiles. Each selected source must have one compile command. Use `output` to disambiguate entries and include the target, sysroot and ABI flags.

```json
{
  "version": 1, "id": "my-app-x86_64",
  "native": {
    "target": "x86_64-pc-linux-gnu", "database": "build/compile_commands.json",
    "sources": ["host/init.c", "host/wrappers.c"]
  },
  "roots": ["main"], "expected": ["env.write_report"],
  "guest": {
    "target": "wasm32-wasi", "database": "build/guest_commands.json",
    "sources": ["guest/main.c"]
  }
}
```

Include every source involved in registration, lookup and implementation. `expected` lists unique provider names, including unused entries and module aliases. Missing or additional keys make the check incomplete. For scalar-only imports you can omit `guest`. Pointer checks require typed evidence. See the [profile reference](profiles/README.md) for mappings and non-C guests.

### Results and automation

| Exit | Meaning |
| --- | --- |
| 0 | Required checks passed, or capture succeeded |
| 1 | Confirmed mismatch |
| 2 | Tool error, incomplete evidence or empty required scope |

Exit 2 takes precedence. The JSON report retains confirmed mismatches. Follow `imports[].provider`, `wrapper`, `guest` and `records` to the relevant source locations and field layouts. `param[0]` is the first guest parameter. Coverage counts each import once, even when several fields differ.

For projects using `build-scripts/runtime_lib.cmake`, configure with `-DWAMR_CHECK_STRUCT_LAYOUT=ON` and an absolute `-DWAMR_API_PROFILE=...`. Set `WAMR_API_WASM` for a linked check or omit it for lint. Set `WAMR_API_DEPENDS` to targets that generate inputs, build the host and link and capture the guest. The prepared sample enables the explicit target.

```sh
cmake --build build/sample --target check_wamr_api
python3 main.py check --profile profiles/sample.json --wasm build/sample/main.wasm \
  --emit-guards build/sample/guards
python3 main.py check --profile profiles/sample.json --wasm build/sample/main.wasm \
  --verify-guards build/sample/guards
```

Use a dedicated guards directory. Verification compares the complete file list, assertions and input fingerprints. Keep the typed checks for properties that size and offset assertions cannot express.

### Investigate a layout

`source` builds a shared-header probe with two compilers. `binary` compares records by name in objects built with `-g`. Both use `llvm-dwarfdump` and compare alignment when both debug records specify it. These commands provide layout diagnostics only.

```sh
sample=../../samples/wasm-host-struct-consistent
python3 main.py source --source "$sample/src/native_impl.c" \
  --include-dir "$sample/shared" --native-cc gcc --wasi-sdk /opt/wasi-sdk
python3 main.py binary --native host.o --wasm guest.o --structs sensor_report
```

## Linux checks and CI

The [Ubuntu job](../../.github/workflows/compilation_on_ubuntu.yml) also installs GCC multilib, WABT and pytest. Use `ONNXRUNTIME_ROOT` for the optional ONNX Runtime 1.22.0 SDK. Run from this directory with the extractor built.

```sh
export PATH="/opt/wabt/bin:$PATH"
python3 tests/verify_ci.py
python3 main.py check --profile profiles/linux.json --wasm build/linux/guest.wasm
python3 main.py lint --profile profiles/linux.json --format json > build/linux/lint.json
```

The driver runs pytest, validates the sample and Linux fixtures and writes `build/reports/`. For Linux alone, prepare with `python3 tests/fixtures/prepare_linux.py`. The [Linux profile](profiles/linux.json) checks four linked imports. Its 168 table rows yield 262 providers because WASI registers two aliases.

**Full Linux lint currently exits 2.** Both WASI aliases expose `sock_set_recv_buf_size` and `sock_set_send_buf_size` with 32-bit signature arguments and 64-bit native `size_t` parameters. Another 56 narrow integer cases need review. CI compares the findings against a [reviewed baseline](profiles/linux-lint-baseline.json). See [optional profiles](profiles/OPTIONAL.md) for native-only coverage.
