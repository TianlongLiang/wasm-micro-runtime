# Review guide for the WAMR import and layout checker

**Branch** `dev/data_structure_consistency` · **Base** `main` at `e14f7458` · **Tip** `dce0e716`

The question for this review is whether the checker has enough evidence to say a guest and host agree. Follow `env.configure_device` from the linked module through the native table to `device_report.status`. The same Wasm call type can work with a four-byte enum and fail with a one-byte enum.

```text
1. Reproduce the mismatch
   ▼
2. Extract facts
   ▼
3. Check compatibility
   ▼
4. Inspect the CLI result
   ▼
5. Review CI scope
```

## Start with the net change

Run these commands from the repository root. `git show` isolates a single review step, and `git diff` shows the final result.

```sh
git log --reverse --oneline main..HEAD
git diff --stat main...HEAD
git diff main...HEAD -- build-scripts .github/workflows/compilation_on_ubuntu.yml
git show 27b4c9a0 -- test-tools/struct-layout-checker/signatures.py
```

The temporary squash contained 7,884 additions across 78 files. The final series adds 6,220 lines across 67 files, including 1,891 lines of tests and 495 lines of profiles. Runtime sources under `core/` are unchanged. Ordinary builds leave the checker disabled.

## Review one commit at a time

### 1 · `f0138bbd` · Sample and failure mode

Read the [guest](samples/wasm-host-struct-consistent/wasm-app/main.c) and [native table](samples/wasm-host-struct-consistent/src/native_impl.c) together. The wrapper bounds its copy by both the guest length and local record size.

- [ ] Confirm the compatible sensor record passes on both architectures.
- [ ] Distinguish a guest-reported mismatch from an error loading or calling the module.

### 2 · `5ddaa24e` · Evidence extraction

Start with [compiler replay](test-tools/struct-layout-checker/extract.py). Inspect [table discovery](test-tools/struct-layout-checker/extractor/native.cpp) and [linked imports](test-tools/struct-layout-checker/extractor/wasm.cpp). The [AST tests](test-tools/struct-layout-checker/tests/test_native_ast.py) show macro expansion, typedefs, disabled rows and dynamic tables.

- [ ] Check that the target, flags and headers match the intended build.
- [ ] Check how ambiguous or mutable registrations prevent a confident result.

### 3 · `27b4c9a0` · Resolution, calling convention and memory

Follow [lookup](test-tools/struct-layout-checker/bindings.py), [signature decoding](test-tools/struct-layout-checker/signatures.py) and [memory contracts](test-tools/struct-layout-checker/contracts.py). The [resolver test](test-tools/struct-layout-checker/tests/test_signatures.py) compiles WAMR's own resolver for comparison.

- [ ] Verify newest-table precedence and the one-underscore fallback.
- [ ] Confirm `*~` means a byte length and `fd_read` counts descriptors in elements.
- [ ] Inspect [typed comparisons](test-tools/struct-layout-checker/compare.py) for equal-size fields with incompatible types or array shapes.

### 4 · `cf583a05` · CLI, reports and CMake

Use the [quick start](test-tools/struct-layout-checker/README.md) and inspect [the import audit](test-tools/struct-layout-checker/audit.py). The [end-to-end tests](test-tools/struct-layout-checker/tests/test_api_e2e.py) change the guest, signature, wrapper and layout independently.

- [ ] Follow one JSON import to its wrapper, declaration and field offsets.
- [ ] Verify a missing header, stale capture or stale assertion cannot pass.
- [ ] Confirm the opt-in [CMake target](build-scripts/check_struct_layout.cmake) runs after its dependencies and propagates failures.

### 5 · `dce0e716` · Linux inventory and CI policy

Compare the [Linux profile](test-tools/struct-layout-checker/profiles/linux.json) with the [verification driver](test-tools/struct-layout-checker/tests/verify_ci.py) and the [Ubuntu workflow](.github/workflows/compilation_on_ubuntu.yml).

- [ ] Review which four imports the linked Linux guest exercises. The other providers receive native lint coverage only.
- [ ] Decide whether the [known lint findings](test-tools/struct-layout-checker/profiles/linux-lint-baseline.json) are acceptable for this PR. Both WASI aliases expose the same two socket setter width mismatches, plus 56 narrow parameter findings in total. The CLI still returns 2. CI fails if the reviewed finding list changes.
- [ ] Confirm the four optional profiles claim native coverage only.

## Reproduce the evidence

After the [tool setup](test-tools/struct-layout-checker/README.md), use the following commands from the checker directory. Set `ONNXRUNTIME_ROOT` to the extracted ONNX Runtime 1.22.0 SDK to include WASI-NN.

```sh
export PATH="/opt/wabt/bin:$PATH"
python3 tests/verify_ci.py
python3 main.py check --profile profiles/sample.json --wasm build/sample/main.wasm
python3 main.py lint --profile profiles/linux.json --format json > build/linux/lint.json
```

| Local verification | Observed result |
| --- | --- |
| Sample at commit 1 | GCC x86-64 and x86-32 read the compatible record correctly. The deliberate mismatch returns 3 and 7 guest errors respectively. |
| Commits 2, 3 and 4 | 29, 111 and 135 tests passed respectively. The CMake sample target passed at commit 4. |
| Full driver at commit 5 | 144 tests passed, zero skipped. Sample, generated guards and four linked Linux imports passed. |
| Negative fixture | `configure_device` reports guest/native record sizes 48/40 and enum widths 4/1. |
| Inventory | 168 active rows yield 262 providers after WASI aliases. Optional profiles cover 2 shared-heap, 30 Emscripten libc, 1 WASI threads and 7 WASI-NN registrations. |

The local run used LLVM and Clang 21, wasi-sdk 29 and ONNX Runtime 1.22.0. The pre-cleanup and final reports agree on provider identities, import outcomes, coverage and findings for the tested configurations. Hosted GitHub Actions still needs to run on publication.

## Review boundaries

- Capture is a trusted build step. It detects stale inputs but cannot prove that independently supplied sources produced a module.
- An ABI match leaves runtime bounds, address lifetime and arbitrary wrapper behavior to the application. A bare `*` checks just one byte.
- This guide is local. The tracked [tool guide](test-tools/struct-layout-checker/README.md) belongs in the PR. The original branch and pre-cleanup edits are available on `backup/data-structure-consistency-pre-cleanup`.

## Recommendation: make the profile optional

Today every run needs a hand-written profile. `wamr_add_api_check` stops with `FATAL_ERROR` without `WAMR_API_PROFILE`, and `load_profile()` requires `id`, `version`, `native` and `expected`. Normal builds are not blocked, because `check_wamr_api` is not part of `ALL`. A `void*` or `uint8_t*` parameter without a `contracts` entry is reported as `unverified` `MEMORY_EVIDENCE`, so the check target exits 2.

Most profile fields can be derived from the build:

| Profile field | Source when no profile is given |
| --- | --- |
| `native.database` | `${CMAKE_BINARY_DIR}/compile_commands.json`, already forced on by `WAMR_CHECK_STRUCT_LAYOUT` |
| `native.target` | `--target` in the compile command, or `cc -dumpmachine` |
| `native.sources` | `WAMR_NATIVE_API_SOURCES` for core libs, plus database entries that reference `NativeSymbol` |
| `roots` | Every `wasm_runtime_register_natives*` call found |
| `guest.*` | CMake arguments: the `WASM` path and the guest compile database |
| `expected` | Generated baseline, committed and diffed, instead of hand-written |
| `contracts` | Cannot be derived. The pointee type of a `void*` is not in the C types |

Proposed changes, in order:

1. Make the profile optional. With `-DWAMR_CHECK_STRUCT_LAYOUT=ON` and an optional `WAMR_API_WASM`, derive the fields above. Keep the profile as an override for cross builds or unusual registration paths.
2. Generate `expected` with `--update-baseline` and commit it. It still catches providers the extractor misses, which is the failure mode of the regex-based first design.
3. Treat an uncontracted `void*` as a warning with exit 0 by default, and as exit 2 under `--strict`. CI runs strict; local runs stay quiet.
4. Let wrapper authors declare the pointee in source, for example with a marker macro read by the clang extractor. Keep JSON `contracts` for code that cannot be edited.

```c
static int32 process_raw(wasm_exec_env_t env,
                         WAMR_NATIVE_RECORD(struct sensor_report) void *buf,
                         uint32 len);
```

Items 1 to 3 touch `profile_io.py`, `check_struct_layout.cmake` and the report exit logic. Item 4 also needs extractor support in C++.

## Verdict: how close is this to zero human input

The goal is a check that needs no human input: build WAMR and the Wasm app, and the tool finds every import/provider mismatch by itself. Hand-written JSON is acceptable only where it cannot be avoided, for example foreign-language guests or a `void*` with no type information.

**Verdict.** Keep the architecture. Facts come from the compiler (Clang AST, `getASTRecordLayout`) and the linked module (`WasmObjectFile`), not from regexes or a probe build, and that is the right base. The comparison logic is careful, and it reports "unverified" rather than guessing. The tool does not yet meet the no-human-input goal. Every run needs a profile with up to ten hand-written sections. Most of these sections can be derived from facts the extractor already has, or could get with a small AST addition. No redesign is needed, but the profile should become generated output instead of input.

### Profile sections: what a human writes today and what can replace it

| Section | Why it exists today | Can the tool derive it? |
| --- | --- | --- |
| `native.{database,sources,target}` | Selects host translation units | Yes. Use the CMake build database, every TU that defines a `NativeSymbol` table, and `--target` from the command. |
| `guest.{database,sources,target}` | Selects guest translation units | Yes. Take it from the guest build, given as one CLI or CMake argument. |
| `features` | Reference types, GC, memory64 | Yes. Read `WAMR_BUILD_*` defines in the compile commands and the module's target features. |
| `roots` / `providers` | Registration entry points, ordered tables | Yes for `roots`: every `wasm_runtime_register_natives*` call, already visited. `providers` is needed only for tables registered from code outside the build. |
| `expected` | Detects providers that extraction missed | Yes. Generate it with `--update-baseline`, commit it and review the diff. |
| `narrow` | 1- and 2-byte native integer parameters | Mostly. Promotion is a property of the target ABI, not of each API. Use one rule per target, and compare against the guest parameter width when a guest declaration exists. |
| `declarations` | WASI imports are declared with `int32_t` arguments | Yes. See "Typed WASI facades" below. |
| `contracts` | Pointer roles: buffer, record array, offset, handle | Mostly. See "Pointer contracts" below. |
| `external` | Imports served by another provider | Only when that provider's source is outside the build. |
| `guest.schema` | Non-C guests | Partly. See "Foreign-language guests" below. |

### Pointer contracts

I checked the `void*` claim against the core libraries instead of assuming it. In `libc-builtin`, `libc-wasi`, `lib-pthread` and `wasi-nn`, each registered `void*` parameter belongs to one of three groups, and the wrapper code identifies the group in every case:

- **`*~` byte buffers.** `random_get`, `fd_readdir`, the source of `memcpy`/`memmove`/`memcmp`, and `emscripten_memcpy_big`. The signature gives the byte length.
- **Bare `*` byte buffers whose length is in another argument.** `memset`, `memchr`, and the destination of `memcpy`/`memmove`. The body contains `validate_native_addr(s, (uint64)size)` with `size` as a parameter.
- **Address handles that the host never reads.** `free` and `realloc` pass the pointer to `addr_native_to_app()`, and `__cxa_begin_catch`/`__cxa_throw` discard it with `(void)`. The host never reads the contents of these pointers, so they have no pointee layout to check.

`contracts.check_memory` reports "unverified" `MEMORY_ROLE` for all three groups unless a contract is present. Add three rules:

1. A byte or `void` pointee with `*~` is a buffer whose byte length is the next argument.
2. A byte or `void` pointee checked by `validate_native_addr(p, param)` is a buffer whose byte length is `param`.
3. A pointer that is never read, only discarded or passed to `addr_native_to_app`, is an address handle.

Rule 1 needs only Python. Rules 2 and 3 need the AST and are part of item 5 below.

- **Record arrays.** `fd_read` needs `count_param` and `units: elements`. The wrapper body already states this: `validate_native_addr((void *)iovec_app, sizeof(iovec_app_t) * (uint64)iovs_len)`. 103 of the 148 `validate_native_addr` calls in `core/iwasm/libraries` have a `sizeof` expression on the same or the previous two lines. The extractor can read the size expression from the AST and get the element type and count parameter from it.
- **Renamed fields and offsets.** The `fd_read` contract maps `buf` to `buf_offset` and marks it `wasm32_offset`. Both are mechanical. The records have the same field count in the same order. A guest pointer facing a native 4-byte integer can only be a wasm32 offset. The wrapper confirms this with `addr_app_to_native(iovec_app->buf_offset)`.
- **Integer facades.** A native integer that the guest sees as a pointer is an offset if the wrapper passes it to `addr_app_to_native` or `validate_app_addr`, and an opaque handle otherwise. When the result is cast to a typed pointer (16 of the 31 `addr_app_to_native` uses), the cast gives the record type.
- **Redundant entries.** As I read `check_memory`, typed scalar pointees on both sides are already compared without a contract. So the two `kind: scalar` entries in `linux.json` (`fd_read` param 3, `sock_get_reuse_addr` param 1) do not change the result, and `direction` is never checked. Typed record pointers on both sides are also compared without a contract.

After these rules, a contract is still needed only where the pointee type is not in the code at all:

1. The type is chosen at run time, for example a `cmd` or tag argument that selects the struct, or a union.
2. The pointer goes into code outside the build, such as a prebuilt library, so the AST cannot see the cast or the bounds check.
3. The wrapper reads bytes by hand, for example with `memcpy` into several types or manual parsing, with no single `sizeof` or cast.

Case 3 is better fixed in the source with the `WAMR_NATIVE_RECORD(T)` annotation from the previous section than with JSON.

### Typed WASI facades

`declarations` exists because the real WASI import is untyped. For example, `wasi_socket_ext.h` declares `__imported_wasi_snapshot_preview1_sock_get_reuse_addr(int32_t, int32_t)` and wraps it in `static inline __wasi_sock_get_reuse_addr(__wasi_fd_t fd, bool *reuse)`. wasi-libc uses the same pattern. The extractor can find the facade automatically: a function in the same TU whose body only forwards each parameter, through a cast, to an import declaration. It can then use the facade's parameter types. No JSON is needed.

### Foreign-language guests

A hand-written `guest.schema` is impractical even where it is allowed. `read_guest` rejects a schema whose `sha256` differs from the linked module, so a hand-written file goes stale on every rebuild. Use this order:

1. **The bindings come from a C header** (Rust `bindgen`, cgo, Zig `@cImport`, TinyGo). Compile that header with wasi-sdk clang as the guest declaration source. The existing guest path already does this, and no JSON is needed.
2. **The guest is built with `-g`.** Read the guest layouts from DWARF in the linked module. `dwarf.py` already does this, but only the `diagnostics` command uses it. Wire it into `check` as a guest evidence source.
3. **Neither applies**, for example AssemblyScript or hand-written bindings without debug info. Only here does a human write a schema. Key the schema on the declaration contents, not the module hash, so it survives rebuilds.

### Another unavoidable case

The double check found a third human-input case besides foreign languages and `void*`: a provider whose source is not in the build, such as a prebuilt or closed-source library that calls `wasm_runtime_register_natives`. The AST cannot see that table, so `external` or `providers` is needed. Keep both sections for this case only. Accepting known findings, as `linux-lint-baseline.json` does, is a review decision, not authored data. It should stay a generated baseline that people review in diffs.

### Coverage gap: providers without a guest

`check` covers only the imports linked into the given module. The Linux CI guest imports 4 of the 262 providers, and the rest get native lint only. That leaves most of WAMR's own API without guest-side layout checks. WAMR's guest-facing APIs already have public guest headers (wasi-libc `wasi/api.h`, `wasi_socket_ext.h` and the pthread headers). Generate a probe guest that includes those headers and calls every declared import, link it with wasi-sdk, and check it like an app. All shipped providers then get full guest-side coverage in CI without anyone writing a test app.

### Suggested changes, in priority order

1. Make the profile optional and derive the native, guest, feature and root sections (previous section, item 1).
2. Generate `expected` and the lint baseline instead of writing them (previous section, item 2).
3. Infer `buffer` from `*~` with byte or `void` pointees. This needs no C++ change.
4. Detect typed facades for WASI-style imports, and remove `declarations` for those imports.
5. Read `validate_native_addr` size expressions, `addr_app_to_native` casts and `addr_native_to_app` round trips in wrapper bodies. They give byte buffers, record arrays, offsets and handles. This needs extractor work in C++.
6. Use DWARF as guest evidence in `check`, and key any remaining schema on declaration content.
7. Replace per-parameter `narrow` entries with one promotion rule per target.
8. Add a probe guest generated from WAMR's guest headers so that every provider gets guest-side coverage.
9. Loosen the extractor's exact LLVM/Clang 21 pin to a tested range. Distribution LLVM versions vary, and the pin is the main obstacle to running the tool locally.

After items 1 to 7, a normal WAMR or embedder build needs no JSON. JSON remains only for the three cases above: runtime-typed or opaque `void*`, foreign guests without a C header or DWARF, and providers outside the build.

### Limits of this review

This review comes from reading the code and grepping `core/iwasm/libraries`. I could not build `wamr-api-extract` on the review machine, which has LLVM 18 without Clang development headers, while the tool requires 21. So I did not run the tool to confirm that the redundant scalar contracts can be removed or to measure how many contracts the proposed rules would remove. Before implementing item 5, confirm both with a run.
