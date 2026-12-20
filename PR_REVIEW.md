# WAMR C import and layout checker

The [implementation guide](test-tools/struct-layout-checker/doc/implementation.md) describes the current checker, [the Linux native API checks](test-tools/struct-layout-checker/doc/implementation.md#what-the-linux-runs-showed) and [the recurring causes of the review findings](test-tools/struct-layout-checker/doc/implementation.md#why-the-reviews-kept-finding-problems). The review sections below preserve the behavior of the commits they examined.

The [checker](test-tools/struct-layout-checker/README.md) tests whether a linked wasm32 module and its WAMR host agree on the C interface they share. A guest record pointer becomes an `i32` offset in Wasm. WAMR can translate that offset to a native address, but the wrapper still reads the bytes according to the native compiler’s layout. The checker verifies both the call boundary and the data representation.

[Build pipeline](#build-pipeline) · [Running the checker](#running-the-checker) · [Reading results](#reading-results) · [Scope and limits](#scope-and-limits) · [Potential enhancements](#potential-enhancements) · [Fourth review fixes](#fourth-review-fixes) · [Review of the third review fixes](#review-of-the-third-review-fixes) · [Third review fixes](#third-review-fixes) · [Review of the follow-up fixes](#review-of-the-follow-up-fixes) · [Follow-up fixes](#follow-up-fixes) · [Review of the fixes](#review-of-the-fixes) · [Fixes following the review](#fixes-following-the-review) · [Review of the squashed branch](#review-of-the-squashed-branch)

## Scope of the current checker

The default `check` reports Call ABI (`call_abi`) and Data Layout (`data_layout`) for each import. It covers registration lookup, typed guest declarations, linked calls and declared layouts. It leaves implementation-dependent pointer roles unverified. `check --implementation` selects the earlier wrapper-use analysis in a separate invocation. Keep the two reports and their baselines separate. The [scope note](test-tools/struct-layout-checker/doc/v1-scope.md) explains the boundary, production tradeoffs and regression results. Earlier review scenarios use the optional check for their linked imports.

## Build pipeline

The checker runs as a separate build step. It consumes the linked guest module, compilation databases and the source trees used for the build. Python coordinates the work. A standalone C++ executable uses LLVM and Clang to read linked imports and C declarations. The build compilers supply the object measurements. The checker needs neither debug information nor execution on the target.

```mermaid
flowchart TD
    W[Linked wasm32 module] --> I[Read linked function imports]
    G[Guest compilation database] --> GC[Preprocess with guest compiler]
    N[Native compilation database] --> NC[Preprocess with native compiler]
    GC --> D[Find guest declarations and typed forwarding functions]
    NC --> P[Resolve registration tables and native wrappers]
    I --> B[Match module and field names]
    D --> B
    P --> B
    B --> A[Check Wasm types, signatures and C calling conventions]
    B --> M[Identify pointees and reachable records]
    M --> GP[Compile guest probes]
    M --> NP[Compile native probes]
    GP --> L[Compare layouts and field representations]
    NP --> L
    A --> R[Apply waivers and report results]
    L --> R
```

### 1. Select inputs and replay build commands

Export the native and guest C compilation databases. Preserve the toolchains, generated sources, headers, target settings and linked modules for the same configuration. Use trusted inputs because the checker invokes the recorded compilers. Select one command per C source and one native configuration per invocation.

[Compiler replay](test-tools/struct-layout-checker/utils/compiler/) preserves the working directory, source argument, language selection and build settings. Source selection uses resolved paths. Preprocessing keeps the original spelling after any requested path mapping, including relative paths and symlinks. Already preprocessed C input bypasses expansion.

By default the checker removes known output and dependency options and rejects unsupported commands with side effects. Disposable probes disable explicit LTO and GCC whole-program internalization and remove LLVM or `ccac` intermediate-output options so measurements have object data. `ccac` LTO preprocessing remains unsupported and gives a specific input diagnostic. The application keeps its release flags, objects and linked Wasm.

### 2. Discover imports and providers

The [Wasm reader](test-tools/struct-layout-checker/utils/extractor/wasm.cpp) reads the linked module’s function imports and their parameter and result types. This includes imports introduced by optimization. The [guest resolver](test-tools/struct-layout-checker/utils/checks/guest.py) matches the module and field to C declarations. An explicit Wasm import name takes precedence over an assembly label, followed by the C identifier.

A guest SDK may expose a typed function that forwards a record pointer as an integer offset. The checker retains the typed parameters when the observed uses establish that forwarding relationship. It checks the original import’s result even if the typed function discards it. For a matching WAMR libc-builtin registration, a system-header declaration can supply an optimizer-introduced import such as `env.calloc`.

The [native extractor](test-tools/struct-layout-checker/utils/extractor/native.cpp) finds `NativeSymbol` arrays, registration calls, runtime initializers, getters and forwarding functions. The [loop recognizer](test-tools/struct-layout-checker/utils/extractor/registration_loop.cpp) checks the iteration bounds, operand assignments, failure paths and table rows before publishing any registration from a loop. The [provider resolver](test-tools/struct-layout-checker/utils/checks/bindings.py) accounts for file-local names, known registration order, underscore aliases and WAMR’s in-place sorting of tables. Unresolved counts, mutations, escapes or ambiguous lookup order can leave registration incomplete.

A const table lookup with a selected, nonescaping definition preserves static evidence. A recognized `bsearch` reads its array, and writes through its result invalidate that array. Calls through a getter column of a constant global row array resolve to the selected getter definitions. Mutable escapes use conservative pointer-type checks. Table and count operands require one unambiguous reaching value from a constant, named table or automatic local. An earlier exit may report failure through a Boolean false result, a negative constant, a tested nonzero status or a proved cleanup path. A break or continue whose own loop or switch ends before registration does not make it conditional. A successful early return makes discovery incomplete unless a private flag proves this is a repeated setup. See the [evidence rules](test-tools/struct-layout-checker/doc/evidence.md#registration-and-lookup) for supported getters, forwarders and loops.

### 3. Check the Call ABI and identify Data Layout requirements

[Signature checks](test-tools/struct-layout-checker/utils/checks/signatures.py) compare the lowered guest declaration, linked Wasm type, registration signature and native wrapper. The native execution environment occupies the first wrapper parameter. For example, `(*~)i` describes a converted pointer, a following byte length and a 32-bit integer result. A missing or empty signature permits direct scalar checks using the linked type. An unresolved signature leaves independent numeric and environment checks active.

[Declared memory contracts](test-tools/struct-layout-checker/utils/checks/contracts.py) distinguish supported scalar, record, string and byte-buffer declarations from unresolved roles. Only the optional pass runs [memory analysis](test-tools/struct-layout-checker/utils/extractor/memory.cpp), [helper propagation](test-tools/struct-layout-checker/utils/checks/implementation_helpers.py) and [inferred contract checks](test-tools/struct-layout-checker/utils/checks/implementation.py). It can recover additional types or expose conflicting uses without changing a separate interface result.

### 4. Measure and compare records

The [measurement coordinator](test-tools/struct-layout-checker/utils/compiler/batches.py) keeps compiler results separate from the original declarations. Each app uses its own guest measurements and a shared set of native measurements.

The [probe generator](test-tools/struct-layout-checker/utils/compiler/probe.py) appends expressions and initialized objects to temporary copies of selected translation units. Each compiler produces an object for its own target. The checker reads marked data from those objects, batches records by source and splits failed batches so one unsupported type does not hide unrelated comparisons.

The [layout comparison](test-tools/struct-layout-checker/utils/checks/compare.py) checks record size, alignment, byte order, field names and offsets, scalar representations, array extents, enum values and bitfield masks. It recurses into nested records. Union alternatives are matched by name and membership. Struct fields inside a union keep their own offsets.

For a root pointee, native alignment must fit the guest alignment guarantee. A lower native requirement passes when the other measurements agree. Private-copy differences limited to names absent from the opposite record, additional unpaired enumerators with agreeing paired values, or an enum against an integer of equal width that represents every enumerator remain unverified and can accept waivers. An embedded guest pointer against an unsigned 32-bit native field at the same offset gives `LAYOUT_POINTER` until translation is established.

For a flexible array, the compiler can still measure the fixed part, tail offset and element type. The runtime length remains unknown. File-scope probes cannot name a wrapper-local type, even if a global type has the same name.

## Running the checker

Follow the [build instructions](test-tools/struct-layout-checker/README.md#build-the-checker) for Python 3.10+, CMake 3.20+, a C++17 compiler and matching LLVM and Clang 18–21 development files. The Python CLI uses the standard library. The commands below start at the repository root.

| Command | Inputs | Coverage |
| --- | --- | --- |
| `lint` | Native compilation database | Check all discovered static registrations and wrappers. No linked guest is required. |
| `check` | Native and guest databases plus linked Wasm | Resolve linked imports and compare the ABI and declared shared layouts. |
| `check --implementation` | Same inputs | Run the separate implementation-aware assessment, including wrapper casts, offsets, copies and helpers. |
| `layout` | Guest database, linked Wasm and selected native compile commands | Measure guest-selected records when native registration discovery is unavailable. |

```sh
python3 test-tools/struct-layout-checker/main.py lint --native-db host
python3 test-tools/struct-layout-checker/main.py check \
  --native-db host --guest-db guest --wasm guest/app.wasm --format json
python3 test-tools/struct-layout-checker/main.py layout \
  --native-db host --native-source src/native_impl.c \
  --guest-db guest --wasm guest/app.wasm --shared-header include/messages.h
```

Use `--native-target` and `--guest-target` to select CMake targets. Include definitions of the registration sites, helpers and wrappers. For several apps in one guest database, repeat `--guest-target` and `--wasm` in matching order. Each app retains its guest flags and report. Native discovery and measurements are shared.

Use `check --check-scalar-enums` when both sides of a parameter or result are enums and the enumerator values are part of the interface. Enum fields in shared records always receive value checks. For `layout`, `--shared-header` adds named records outside the imported parameters and `--native-source TYPE=FILE` selects a source for a particular record.

### CMake and CI

Enable `WAMR_CHECK_STRUCT_LAYOUT` in a build using [runtime_lib.cmake](build-scripts/runtime_lib.cmake). The targets run explicitly after the required build artifacts exist.

| Setting | Effect |
| --- | --- |
| `WAMR_API_WASM` | Selects the linked module for `check_wamr_api`. Without it the target runs `lint`. |
| `WAMR_API_GUEST_DB` | Selects a guest database instead of the default `guest_commands.json` beside the native database. |
| `WAMR_API_LAYOUT_SOURCE` | With a linked module, enables `check_wamr_layout` for the specified native source. |
| `WAMR_API_DEPENDS` | Supplies prerequisite targets or generated files. |
| `WAMR_API_ARGS` | Passes a list of options shared by both targets. |
| `WAMR_API_CHECK_ARGS` and `WAMR_API_LAYOUT_ARGS` | Append command-specific options, such as additional apps for `check` or shared headers for `layout`. |

See the [multi-app CMake example](test-tools/struct-layout-checker/README.md#cmake-integration). The [Ubuntu workflow](.github/workflows/compilation_on_ubuntu.yml) builds the LLVM 18 extractor, runs the checker tests, verifies matching Clang and GCC builds through CMake and exercises the runtime example on x86-64 and x86-32.

### Worked example

The [host and guest sample](samples/wasm-host-struct-consistent/README.md) registers three functions. Two take pointers to shared records. After building the checker, run the following on x86-64 Linux with wasi-sdk 29 and host Clang available.

```sh
cd samples/wasm-host-struct-consistent
python3 prepare_sample.py --cc gcc
cmake --build cmake_build/checker --target check_wamr_layout check_wamr_api
python3 prepare_sample.py --cc gcc --short-enums
python3 ../../test-tools/struct-layout-checker/main.py check \
  --native-db cmake_build/checker --wasm cmake_build/checker/main.wasm
```

Both CMake targets pass with matching layouts. Rebuilding with `--short-enums` changes the native enum representation. The final check returns 1. The `env.configure_device` signature still matches, but the compiler measurements for `device_report` differ.

| Measurement in bytes | wasm32 guest | x86-64 GCC with short enums |
| --- | ---: | ---: |
| Record size | 48 | 40 |
| Width of `status` | 4 | 1 |
| Offset of `channel` | 32 | 29 |
| Offset of `calibration` | 40 | 32 |

Run `python3 prepare_sample.py --cc gcc` again to restore matching sample settings.

## Reading results

| Exit | Meaning |
| ---: | --- |
| 0 | The selected checks passed, including any accepted exceptions. |
| 1 | At least one confirmed mismatch exists. It takes precedence over incomplete evidence. |
| 2 | Input or evidence is incomplete and there is no confirmed mismatch. |

These are the default exit codes. With `--baseline`, the checker preserves the ordinary verdicts and gates new or changed active findings. An accepted `--registration-statements` entry marks an otherwise passing result as `stated`. The [command guide](test-tools/struct-layout-checker/README.md#reviewed-registrations-and-build-gates) describes both options and the compiler identities reported for each side.

Both CMake targets fail on either nonzero status. In JSON, each linked import has a verdict. Findings include a code, a parameter or result path and the available evidence. A multi-app report has a `modules` entry per app. Native lint returns a `providers` inventory, including the registration table, wrapper, signature and location.

In a check report, the per-import `provider_complete` flag states whether lookup is complete for that module. A discovery finding with a known `registration_module` affects only imports from that module. An unknown module or an opaque table consumer can affect every import. The run can still exit 2 when some individual imports verify. Incomplete imports retain comparisons against the known provider as unverified findings with `candidate_provider` and `candidate_status`. They identify the table, wrapper and original result without establishing which provider is used. Independent guest lowering findings retain their status.

`records_checked` counts complete parameter layout comparisons, including comparisons that found differences. A partial comparison can prove a mismatch while contributing zero completed records. Check the actual findings alongside `guest_records_probed` and `native_records_probed`.

[Waivers](test-tools/struct-layout-checker/utils/reporting/waivers.py) require an exact import, finding code, path and reason. Accepted warnings and unverified findings stay visible. A waiver cannot suppress a confirmed mismatch. Invalid, duplicate or unused rules leave the check incomplete.

## Scope and limits

- The source model covers C and linked wasm32 modules. The extractor is a separate program. The application build does not load a compiler plugin.
- Guest discovery requires Clang 18–21. Native discovery supports compatible Clang and GCC builds and experimental little-endian ILP32 MetaWare ARC builds. For `ccac`, the recorded compiler preprocesses and measures the source. Clang uses a substitute ILP32 target for parsing. This cannot establish the ARC calling convention.
- [Portable layout mode](test-tools/struct-layout-checker/README.md#check-shared-layouts-with-a-cross-compiler) requires compatible C expressions and compile-only object output. It checks the guest-selected names. It cannot prove which wrapper uses a type or detect all extra native fields hidden in padding.
- Setup analysis treats a tested nonzero status returned unchanged as failure. Review APIs that use a positive success code.
- Root alignment is directional. A direct native access requiring more alignment than the guest guarantees fails. A byte copy into separate storage imposes no such requirement. Nested alignment changes are checked through the sizes and offsets they affect.
- Static analysis cannot prove runtime bounds, lifetime, active union selection, arbitrary control flow, plugin contents or whether the current files produced the linked artifact. Raw argument unpacking and unsupported ABI features remain unverified.

## Code and tests

The [implementation](test-tools/struct-layout-checker/) keeps `main.py` as its CLI. [Audit orchestration](test-tools/struct-layout-checker/utils/audit.py), [compiler adapters](test-tools/struct-layout-checker/utils/compiler/), [extraction](test-tools/struct-layout-checker/utils/extractor/), [checks](test-tools/struct-layout-checker/utils/checks/) and [reporting](test-tools/struct-layout-checker/utils/reporting/) live under `utils/`. The [tests](test-tools/struct-layout-checker/tests/) contain the compiler, rule and integration suites and their fixtures.

The [WASI socket wrappers](core/iwasm/libraries/libc-wasi/libc_wasi_wrapper.c) use 32-bit WASI buffer sizes for both setters and getter outputs on 32-bit and 64-bit hosts. The [WASI-NN type header](core/iwasm/libraries/wasi-nn/include/wasi_nn_types.h) defines the prefixed error type as a type name usable in guest function declarations. The integration suite compiles the guest headers and checks the linked imports.

The [Linux socket checks](test-tools/struct-layout-checker/doc/implementation.md#interpreting-the-48-socket-results) now verify both getters. The host's explicit three-byte padding in the address hints matches the guest's trailing gap. This gives an unverified member in the interface report. The optional implementation check can recognize its padding convention. Enum and pointer evidence remains incomplete for nine of the 48 socket imports on x86-64. The historical results below describe earlier revisions.

The [evidence reference](test-tools/struct-layout-checker/doc/evidence.md) describes which expressions can establish a registration, pointer role or field layout. The guest and native adapters use the same Clang AST action with the selected compiler’s preprocessing and target settings.

Follow [the test setup](test-tools/struct-layout-checker/README.md#run-the-tests), then run `python3 -m pytest -q tests` from `test-tools/struct-layout-checker/`. The runtime example has [separate build and run instructions](samples/wasm-host-struct-consistent/README.md#run-the-example).

## Potential enhancements

These proposals describe possible extensions to the current implementation. Each includes a way to verify the change.

### Highest priority for release builds

| Proposal | What it would add | How to validate it |
| --- | --- | --- |
| Licensed ARC compiler and hardware CI | Run matching and deliberately incompatible release builds with an installed MetaWare compiler. Keep simulated driver results separate. | Build the guest with wasi-sdk and the native host with the licensed ARC toolchain. Exercise representative registrations and wrappers on the target. Record the compiler release, target settings and any skipped hardware checks. |
| Build provenance and drift detection | Extend the reported compiler identities with the extractor build identity and a build manifest. An optional build manifest could also record normalized commands, selected targets, databases, generated headers, dependencies and linked Wasm fingerprints. | Require deterministic output for identical inputs. Switch to a stale extractor or change one header, command flag, target, compiler or module. Compare with a manifest captured at build time to distinguish stale artifacts from current sources. |
| Per-import evidence in JSON | Show equivalent guest declarations, translation units, selected facade and provider, command identity, helper calls and parameter positions, conversions, aliases, writes or escapes, accepted role, rejection reason and skipped measurements. Explain the first differing field when declarations conflict. | Trace duplicate declarations and separate guest configurations. Match each negative fixture to its source expression. Include reordered and recursive calls. Distinguish validation-only from actual translation, including ignored results and dead branches. Exclude random temporary paths. |
| Compiler side effects | Organize driver options by compiler family and whether they can be removed, redirected or must prevent replay. Extend the current checks to new compiler versions and vendor-specific report options. | Compare directory contents and bytes before and after real discovery and object probes in both clean and populated directories. Check that intended outputs stay in temporary storage and unsupported options fail before writing. |
| ABI capability reporting | Publish the checks available for each target and compiler, alongside the fallback reasons in JSON. Include register arguments, narrow signedness and Boolean interpretation, references, GC and multiple results. | Exercise supported and unsupported cases in each target configuration. Require explicit incomplete evidence whenever the native convention cannot be established. |

### More precise C and layout checks

| Proposal | What it would add | How to validate it |
| --- | --- | --- |
| Pointees behind embedded offsets | Follow the translated pointer to its typed consumer and compare the guest pointee with the native scalar or record, including nested records and enums. The current embedded check establishes the address representation only. | Compare a guest `short *` with an offset consumed as `unsigned *`. Cover width, alignment, signedness, values, nested arrays and recursive records. Stop safely on cycles, lost types and ambiguous consumers. |
| Read-only helpers and longer alias chains | Extend the direct-call analysis to prove read-only access, propagate length evidence across multiple calls and track writes and escapes across translation units. Account for transformed arguments and indirect callees when their targets can be proved. | Pair every read-only case with a mutation, alias rewrite, callback escape and conflicting definition. Include cycles, repeated call sites, pointer arithmetic, unresolved callbacks and helpers that validate before accessing a different type. |
| Complete guest import ABI | Store the raw parameter vector alongside recovered facade memory types, as the checker now does for the result. Describe width conversions, pointer returns, discarded values and implicit lengths independently of the facade’s public prototype. | Compare the same raw import through returning, discarding and casting facades. Include returned addresses, narrowing, changed arguments, a second conflicting declaration and a bypassing call. |
| Extended anonymous aggregate diagnostics | Include the enclosing alternative path and field locations for successful, partial and failed comparisons, extending the current membership mismatch details. Preserve anonymous struct boundaries, unnamed padding and declared order even for overlapping fields. | Compare a packed anonymous struct, nested alternatives, leading unnamed bitfields and multiple renamed offsets. Validate the paths against source declarations and check that ambiguous mappings stay unresolved. |
| Local type measurements | Investigate compiler-derived expressions or instrumentation at the declaration site that can identify block-scope types without selecting a namesake. Keep scope failures local to the affected wrapper or record. | Compare shadowed tags, nested typedefs, locally declared enums and names reused in sibling blocks. Include a file-scope control with identical spelling and a different layout. |
| Variable-size payloads | Extend fixed-prefix measurements with evidence for the tail length and units where the API provides a count or byte length. Isolate errors for missing or unsupported fields so other properties can still be measured. | Exercise zero-length extensions, flexible arrays of nested records, count versus byte length, missing tail fields and independently changed fixed fields. Never infer a runtime allocation size from the header alone. |
| Bit-precise integer ABI | Record the declared precision, signedness and lowering of `_BitInt` parameters and results on each supported target. Assess preserved address bits separately from call compatibility. | Measure signed and unsigned 17-, 31-, 32- and 33-bit values across the guest and native compilers. Equal storage sizes must never be sufficient to infer equal precision. |
| Registration lifetime | Distinguish an unregister call from an arbitrary table mutation. Explain whether registration, replacement or teardown occurs before the module is loaded when the call order is provable. | Compare register/unregister sequences, helper-mediated removal, re-registration and teardown-only functions. A proven removal before loading must eliminate the provider. Unknown ordering must remain incomplete. |
| Reverse scalar storage order | Give a specific diagnostic for unsupported GCC storage-order attributes. Any future support needs per-field object representation evidence in addition to target endianness and offsets. | Compare ordinary and reversed integer fields, arrays and bitfields. Require measured agreement or a local incomplete result. Rejection by a generated field-address expression is currently conservative. |
| Scalar object bytes | Compile representative initialized scalar fields to complement size, category and offset checks. Compare the meaningful bytes and account for padding. | Exercise non-symmetric integer patterns, negative values, floating-point values, arrays and nested records. Vary padding and alignment independently of the payload. Flag unavailable representations as incomplete. |
| Conditional execution | Extend the syntactic guard checks to control-flow paths that skip registration or conversion through earlier returns, jumps, short circuits or unreachable branches. Deduplicate variable-length bound expressions exposed through multiple AST parents. | Compare code with early successful returns, initialization failures, cleanup labels, constant branches and nested array bounds. Preserve independent providers and distinguish an unreachable call from one with unknown reachability. |
| Linker identities across native files | Track native assembly labels and aliases when resolving external wrappers and helpers across translation units. Preserve ordinary file-local naming. | Link differently named declarations to the same external symbol, then change the target definition, remove it or add a conflicting alias. Require a unique resolution before transferring evidence. |
| Relocated filenames and prefix maps | Extend filename checks to relocated builds, compiler wrappers, vendor-specific macros and user-supplied file or macro prefix maps. Detect when a probe cannot reproduce the compile-time spelling. | Compare the recorded compiler’s literal expansions with the probe for source and nested header names. Include mapped Windows paths, GCC invoked through a launcher, paths containing spaces, and simultaneous build prefix maps. |
| Broader compiler coverage | Exercise packing pragmas, explicit alignment, storage order, enum ABI choices, calling convention attributes and C language modes across GCC, Clang and available vendor drivers. Include different compiler and extractor releases, even patch releases of the same major version. | Select alternative registrations, wrapper widths and guest declarations with compiler conditionals. Compare checker results with the actual preprocessor output, compiled objects and linked import types. Include matching and deliberately incompatible controls. |

### CI, command-line and reporting improvements

| Proposal | What it would add | How to validate it |
| --- | --- | --- |
| LLVM version coverage in CI | Extend the existing LLVM 18 job to cover at least the oldest and newest supported releases. A full 18–21 matrix can run on a schedule. | Compare extractor schemas, compiler-built inference cases and verdicts across versions. Report unavailable licensed compiler checks as skipped with a reason. |
| Systematic equivalence tests | Generate equivalent C variants for the existing GCC and Clang fixtures. Extend the paired tests for union order and unevaluated operations to all observation paths, including registration loops, helpers and alias propagation. | Permute union alternatives and inject unevaluated calls, writes and casts. Require unchanged verdicts and coverage for equivalent variants. Activate each operation or move a field between alternatives to verify that the negative control is detected. |
| Dedicated SDK smoke checks | Publish individual CI results for Clang, GCC, the simulated driver and any licensed compiler runs using the integration fixtures and the WAMR host and guest sample. | Require expected diagnostics and exit status for deliberate mismatches. Reusing a build must preserve unrelated artifacts. Report skipped compiler checks separately. |
| Baseline portability | G2 excludes diagnostic source positions. Support explicit mapping of Wasm artifact paths when checkouts move and absolute app paths change. | Relocate a checkout, map the app paths and introduce a measured change. Verify that moved apps match, the measured change fails and different apps stay distinct. |
| Registration discovery diagnostics | Report discovered and rejected tables separately from wrapper and layout coverage. Include the caller, getter, count and reasons such as escapes, mutable metadata, changing sort prefixes and ambiguous aliases. | Check complete and partial selections and missing external forwarders. An unresolved registration must not be counted as a proved missing provider. |
| Waiver match details | Show the rule identity and every affected app, import or lint provider index in a structured summary. Retain the original finding, reason and waiver scope. | Test one rule across two apps, repeated provider names, warnings beside mismatches, invalid rules and unused entries. A waiver must never change a confirmed mismatch to a pass. |
| App-specific waiver selection | Let a rule optionally select a particular guest target or module artifact. Preserve the existing invocation-wide meaning of a rule without a selector. | Use the same module, field, code and path in two apps. Waive one app and check that the other remains incomplete. Reject ambiguous selectors, unused rules and any attempt to waive a mismatch. |
| Text lint inventory | Offer a detailed text view of native providers with index, module, field, table, wrapper, signature, location and status. Keep the concise summary available for CI. | Compare every text entry with the JSON provider inventory, including verified, waived and duplicate entries. |
| Layout coverage totals | Count verified, mismatched, incomplete and skipped imports and record comparisons separately. Distinguish shared-header roots from records reached through imports. | Combine a scalar-only import, a missing declaration, matching and mismatched records, an unmeasurable record and an extra header. Reconcile the totals with the individual JSON entries. |
| Multi-app CMake selection | Accept paired lists of application modules and guest targets directly in CMake. Track each artifact as a build dependency while keeping `layout` scoped to one module. The existing CLI and `WAMR_API_CHECK_ARGS` already accept explicit pairs. | Configure two apps with different flags and paths containing spaces. Verify ordering, rebuild dependencies, missing files and rejection of unequal list lengths. |
| Invocation time budget | Add an optional deadline shared across compiler processes, extractor calls, probe retries and multiple apps. Keep the per-process limit available. | Run slow commands concurrently and force a probe retry. Preserve completed findings, report unfinished work and ensure a confirmed mismatch still determines the exit status. |
| Compilation database diagnostics | Extend the existing database and entry diagnostics for malformed fields to identify unsupported launchers, problematic option operands and ambiguous multiple inputs by source and option. | Feed missing directories, non-string arguments, compiler launchers, incomplete option pairs, forced includes and multiple sources. Require a stable JSON input error and exit 2 for unsupported entries. Keep valid operands paired with their options. |
| Compiler launchers and response files | Support recognized `ccache` and `sccache` launchers and expand trusted response files using the build driver’s quoting and path conventions. Apply the normal option checks to the expanded command. | Compare with direct commands for spaced paths, quoted definitions, nested files, missing inputs, cycles, multiple sources and output flags. Unsupported or ambiguous expansions should give an input error before compiler execution. |

## Fourth review fixes

The [fourth review](#review-of-the-third-review-fixes) records the behavior before these changes. The [sample](samples/wasm-api-check-review/README.md#fourth-review-items) at `fd7f490d` reproduced 16 failures with Clang 18 and GCC 13. Each compiler now reports 16 `FIXED` and 13 `OK` lines with `python3 run.py --fourth`. The default, `--followup` and `--third` sets retain 42, 34 and 35 lines with no `CHANGED` results.

An import-by-import comparison of the earlier GCC reports revealed two stronger results. V12 (`port_push`) and V20 (`more_pull`) changed from unverified to confirmed mismatches. Both copy between records of the same size with different fields. C34 now measures that difference in both copy directions. A baseline made with the previous checker can therefore fail on this evidence even if the only source edit was a comment.

The comparison still uses the linked Wasm function imports and the measurements from each side's compiler. Several regressions arose when the checker inferred too much from the shape of an expression or from source order. A byte buffer can have scalar storage, an integer can carry an address and two reviewed calls can be alternatives. The regression tests vary these properties independently and check cases in which evidence is missing.

| Item | Result and limits |
| --- | --- |
| C33 | Byte declarations on both sides can use scalar storage. A copy can use a whole array, an exact element count or the unchanged length paired with the pointer. A modified, truncated or unrelated length cannot prove a complete record. A different record size needs a proved size check before an extent based on the length can establish a mismatch. |
| V29 | The checker follows an address into fixed or variadic integer arguments, message fields and visible helper bodies across selected files. Recovering the pointer can make the role unverified. Printing, comparing or storing the integer alone retains the value-use rule. |
| G2 | Finding positions are display information. Baselines retain measured values and distinguish imports, fields and member paths. Added and removed apps contribute new and resolved findings respectively. This replaces the three app-selection expectations in `test_baseline.py` for a different Wasm path, a different target and an absent app. Duplicate app identities and incompatible scopes remain invalid. Lint flags lost registrations with `BASELINE_PROVIDER_LOST`. |
| V30 | The checker measures the providers in opposite branches and records their individual verdicts under `alternatives`. The older table in `alt` proves a mismatch. Unknown precedence or an import absent on one path leaves the result incomplete. |
| G1 | Distinct modules at a shared loop call can be stated when their operands can be recovered from immutable rows. A helper can be reviewed at its invocation or inner registration if it preserves the operands. A fresh unconditional getter can replace both previously conditional local outputs when neither slot escapes. |
| G3 | The report identifies the checker sources and executed extractor binaries. Baselines emit one note for missing or changed provenance. `--strict-toolchain` makes this an active finding. |
| C34 | A typed parameter copied into a separate record retains its own comparison and gains a private-record comparison. A complete copy of its declared type needs only one comparison. Prefix matching descends through unique leading members. |
| C35 | The checker recognizes cleanup and result labels, signed failure results, guarded Boolean setup calls, whole-object clearing of private initialization arguments, simple repeat accessors and snapshots, and a failed Boolean step in a void entry point. Early success, changed flags, partial clearing and escaping storage remain incomplete. |
| V31 | A copied float and integer with equal size and alignment give a waivable `LAYOUT_COPY_REPRESENTATION` finding. Independent differences in size or offset and conflicting in-place typed accesses remain mismatches. |

The checks on previously untested options reproduced writes to existing dependency files, compilation database fragments and serialized diagnostics with explicit keep overrides. The checker now rejects these output requests before invoking a compiler. Other explicitly kept vendor options can have side effects. Use trusted commands and review overrides individually.

A statement without a line or column can still follow a moved call if it uniquely matches. Statements have no content fingerprint. When the count is unknown, omitting it selects the entire array, including a terminator. Such a row gives `PROVIDER_ROW`. Provide the reviewed prefix count to exclude it. An invalid baseline gives exit 2 and keeps the ordinary verdict, including exit 1, in `baseline.original_exit_code`.

All 1,918 tests passed with LLVM 18 and again with LLVM 21. The Linux runner verified 240 of 240 providers in both Debug and Release. The fourth set also passed with the two 32-bit stand-ins used for compiler replay. The original embedded project, its Windows build and licensed compiler were unavailable for this validation. The 246 verified, 12 mismatched and 29 unverified imports below are historical scratch-run results. A release gate still needs an import-by-import comparison on the actual build with reviewed statements, waivers and baseline.

See the [command guide](test-tools/struct-layout-checker/README.md#reviewed-registrations-and-build-gates) and [evidence rules](test-tools/struct-layout-checker/doc/evidence.md) for the report fields and the exact scope of each check.

## Review of the third review fixes

This section reviews commit `26aeb28b8` on `dev/wamr-api-checker`. It covers the five commits summarized under [Third review fixes](#third-review-fixes), which answer the [review of the follow-up fixes](#review-of-the-follow-up-fixes). This time the review looks at the whole branch, not only at the delta. New items continue the numbering: V items are wrong verdicts, C items are coverage gaps, and the new G items concern the three build-gate features (reviewed registration statements, stored baselines and compiler identity). Every example uses invented names. The [review sample](samples/wasm-api-check-review/README.md#fourth-review-items) reproduces the items with `python3 run.py --fourth`.

The checker is a build-time static analysis tool. Every item below is about the accuracy or the coverage of its comparison on ordinary C code. The review does not analyze runtime behavior, and the sample runs no application code. The [terms](#terms) of the first review apply.

[Verdict](#verdict-on-the-third-review-fixes) · [Earlier items](#status-of-items-v24-to-p10) · [Project evaluation](#fourth-evaluation-on-the-embedded-project) · [New items](#items-of-the-fourth-review) · [Results](#results-to-correct-before-a-gate) · [Gate features](#limits-of-the-gate-features) · [Coverage](#remaining-coverage-gaps) · [Untested](#not-tested-in-this-review) · [How it was checked](#how-the-third-review-fixes-were-checked)

### Verdict on the third review fixes

All 15 items of the previous review are fixed: V24–V28, C28–C32, P9 and P10. The three requested gate features exist and work on the embedded project: a reviewed statement completes a registration that the checker cannot resolve, a stored report turns known findings into `UNCHANGED`, and the report records the native and guest compiler. The test suite grew from 1,483 to 1,734 tests and passes (1,733 passed, 1 skipped). The three earlier sets of the sample print `FIXED` for all 75 items and `OK` for all 36 controls with Clang 18, GCC 13 and the licensed `ccac`.

The embedded project gives the same result as in the previous review with one exception. One import that was verified is now unverified (C33). The cause is the new scalar copy rule of C30. It gives no wrong pass, but it is a regression on correct code, and a gate with a stored baseline from the previous checker reports it as new.

Four results need a correction before the exit status gates a product build.

- **A new wrong pass (V29).** An address converted to an integer and read back as another record in a visible variadic body is verified. The fix of C28 made the integer conversion a value use, also where the body proves the opposite. The same blind spot existed before for a fixed integer parameter.
- **A wrong pass through two statements (V30).** Two reviewed statements for the two branches of `if` / `else` both apply. The later table is compared, the alternative table is never compared, and the run exits 0.
- **A regression on correct code (C33).** Copies whose extent is not a `sizeof` of the destination object stay unverified: the checked size parameter, a bounded length, or `sizeof` of a whole array of scalars.
- **A baseline that fails on unrelated edits (G2).** Finding positions and paths are part of the comparison key. One comment line above a known finding turns it into `CHANGED` and fails the gate. One new app makes the whole baseline `BASELINE_INVALID`.

The other items are narrow: one typed copy that is never compared (C34), four more setup shapes (C35), limits of the statements (G1) and of the compiler identity (G3).

**Readiness.** The checker can run on the product build as a reporting step now. Its exit status can gate the build after V29, V30, C33 and G2. Fixes for C33, V29 and G2 were tried in a scratch copy of the checker. With them, the project result equals the result of the previous review import by import, and the baseline survives edits that move findings. V30 needs a decision about statements for alternative branches.

Recommended order of work:

1. C33 and V29, with the negative tests listed below.
2. G2, then V30.
3. G1, G3, C34 and C35, when a code base needs them.

### Status of items V24 to P10

| Items | Status | Remaining |
| --- | --- | --- |
| V24 | Fixed. A write through a returned row without a proved table origin makes the registrations incomplete. The search, return-cast and linear-return probes of the previous review are unverified. | |
| V25 | Fixed. A copy of the leading bytes adds no layout, and a copied header is compared with the leading guest member. | Copies of a whole typed parameter or of a nested leading member are not compared (C34). |
| C28 | Fixed. An integer variadic argument is a value use, and the `0x%x` wrappers are verified. | The rule also applies when a visible body reads the integer back as an address (V29). |
| V26, V27 | Fixed. | |
| V28 | Fixed. A helper without a definition has an unknown module scope. | |
| C29, C31 | Fixed. | |
| C30 | Fixed for a scalar read into a local variable. | Copies into scalar storage now need a complete extent, which removes earlier verified results (C33). |
| C32 | Fixed for all eight shapes of the sample. All negative variants of the previous review stay unresolved. | Further shapes (C35). |
| P9, P10 | Fixed. Checked with the licensed compiler: `-Hbatchnotmp`, `-Hbatchnotmp=` and `-Hnoobj` are rejected with advice, `--replay-keep=-o` is rejected, and an explicit keep of a batch option gives a clear "produced no output" message. | |
| Gate features | Added: `--registration-statements`, `--baseline` and `compilers` in the JSON report. | G1, G2 and G3. |

### Fourth evaluation on the embedded project

The setup is that of the [first evaluation](#evaluation-on-an-embedded-project): an RTOS host built with `ccac`, 54 C units in the native target, 19 guest apps and 287 linked imports. Sources and release commands were unchanged.

| Run | Providers | Verified | Mismatch | Unverified | Exit | Time |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `lint` | 160 | 156 | 0 | 4 | 2 | 1:46 |
| `check`, 19 apps | 160 | 245 | 12 | 30 | 1 | 2:22 |
| `check` with the report of this run as baseline | 160 | 78 findings `UNCHANGED` | | | 0 | 2:33 |
| `check` with the report of the previous review as baseline | 160 | 1 finding `NEW` | | | 2 | 2:33 |
| `lint` with the report of this run as baseline | 160 | 8 findings `UNCHANGED` | | | 0 | 1:54 |
| `check`, scratch copy with the fixes proposed below | 160 | 246 | 12 | 29 | 1 | 2:33 |

The 12 mismatches and 29 of the unverified imports are the same as in the previous review. The one new unverified import is a wrapper that takes `const void *data, uint32_t size`, checks the size, copies the bytes into an array of `uint64_t` with `memcpy(value, data, size)` and passes the array on. The guest also declares `const void *`. Both sides use bytes, so the copy carries no layout, but the new rule asks for a complete copy extent first (C33). The scratch copy restores the verified result and changes nothing else.

The report records the native compiler of the build commands and the compiler that the path map selected for the replay. In this evaluation they were two different installations of `ccac`. The report shows both paths and the version of the replayed one, without a finding (G3). Peak memory use is 660 MB. Repeated runs gave identical findings, and no run wrote a file into the build directory of the project.

### Items of the fourth review

| ID | Summary | Effect | Scenario |
| --- | --- | --- | --- |
| [V29](#v29-an-address-passed-on-as-an-integer) | Address passed on as an integer and read back as another record. | Verified. | `next` |
| [V30](#v30-statements-for-two-alternative-registrations) | Statements for two alternative registrations. | Alternative table never compared, exit 0. | `alt` |
| [C33](#c33-copy-extents-that-are-not-sizeof-of-the-destination) | Copy extents that are not `sizeof` of the destination. | Unverified. Was verified. | `next` |
| [G2](#g2-baseline-keys-contain-positions) | Baseline keys contain positions and paths. | Gate fails on unrelated edits. | `tree-moved` |
| [C34](#c34-a-typed-parameter-copied-whole-into-a-private-record) | Typed parameter copied whole into a private record. | Unverified, no layout compare. | `next` |
| [C35](#c35-further-shapes-of-the-setup-function) | Further shapes of the setup function. | No providers, exit 2. | `shape-*` |
| [G1](#g1-statements-for-loops-and-helpers) | Statements for loops and non-forwarding helpers. | Cannot be stated, exit 2. | `stated-loop`, `stated-helper` |
| [G3](#g3-compiler-identity-is-informational) | Compiler identity is informational. | No finding for a substituted compiler. | Project only |
| [V31](#v31-raw-bits-of-a-float-copied-into-an-integer) | Raw bits of a float member copied into an integer. | Mismatch for code that may be correct. | Probe only |

### Results to correct before a gate

#### V29: an address passed on as an integer

[port_next.c](samples/wasm-api-check-review/native/port_next.c), `next_ctl` and `next_post`:

```c
static int svc_control(int op, ...)
{
    va_list args;
    const svc_frame_v1_t *frame;

    va_start(args, op);
    frame = (const svc_frame_v1_t *)va_arg(args, uintptr_t);
    va_end(args);
    return op + frame->flags;
}

int next_ctl(wasm_exec_env_t exec_env, const demo_frame_info_t *info)
{
    return svc_control(1, (uintptr_t)info);
}

static int svc_read(int op, uintptr_t address)
{
    const svc_frame_v1_t *frame = (const svc_frame_v1_t *)address;
    return op + frame->flags;
}
```

Both imports are verified. The visible bodies read the guest record as `svc_frame_v1_t`, which has another layout. With a pointer argument (`-DDEMO_CONTROL`) both are unverified.

Cause: since C28, an integer variadic argument is a value use before the checker looks at the body. For `svc_read` the integer parameter ends the tracking of the address. That case was verified at `a53978bfd` too. The same holds for an address stored in an integer member of a message.

**Fix.** Treat an integer that was converted from a tracked address as a pointer when a visible callee converts its parameter or its `va_arg` result back to a pointer. Keep the value use when the body only prints or compares the integer, which preserves C28. A scratch copy that applies the first half to variadic bodies makes `next_ctl` unverified and keeps every other result. Add negative tests for a body that converts another argument and for a body that stores the integer without converting it.

#### V30: statements for two alternative registrations

[register_alt.c](samples/wasm-api-check-review/native/register_alt.c):

```c
if (demo_legacy_board()) {
    if (!wasm_runtime_register_natives("port", port_natives_v2, 1))
        return false;
}
else {
    count = get_port_natives(&natives);
    if (!wasm_runtime_register_natives("port", natives, count))
        return false;
}
```

With one statement for each call, the run exits 0 and `demo_app_port_get_name` is `stated`. Only the later table is compared. The older table registers a wrapper that fills in another record and is never compared. With a statement for one call only, the other call stays `PROVIDER_DYNAMIC`, and there is no way to state that a call does not run on this build.

**Fix.** Treat stated registrations of one module name on different paths as alternatives, and compare the import with every alternative. Report a mismatch with any alternative as a mismatch. Alternatively, let a statement say `"runs": false` for a call that a build excludes, and require one statement per call.

#### C33: copy extents that are not sizeof of the destination

[port_next.c](samples/wasm-api-check-review/native/port_next.c):

```c
int next_hist(wasm_exec_env_t exec_env, const void *data, uint32_t size)
{
    uint64_t value[4] = { 0 };

    if (!data || size != sizeof(value))
        return -1;
    memcpy(value, data, size);
    return svc_publish(1, value, sizeof(value));
}

int next_checked(wasm_exec_env_t exec_env, const void *data, uint32_t size)
{
    demo_frame_info_t frame;

    if (size != sizeof(frame))
        return -1;
    memcpy(&frame, data, size);
    return (int)frame.bytes;
}
```

Five wrappers are unverified with `MEMORY_ROLE` "Copy extent does not establish the complete observed object": `next_hist` and `next_samples` copy bytes into 64-bit or 16-bit storage, `next_checked` and `next_fill` copy with the size parameter that they compared with the record, and `next_words` copies `sizeof(words)` bytes into an array of `uint32_t`. Four of them were verified at `a53978bfd`. The controls with byte storage, `sizeof(frame)` or a typed pointer are verified.

Cause: C30 records a copy into scalar storage as typed copy evidence, with the element type of the array, and `copy_complete` is true only for `sizeof` of that element. The contract check then reports any incomplete copy as unverified, even when both declarations are byte pointers.

**Fix.** Three rules, tried in a scratch copy:

1. When both declarations are byte or `void` pointers, a copy into scalar storage adds no layout evidence, as for V25.
2. An extent that is the unchanged length parameter of the same pointer (`*~`) covers the whole guest object for a record destination.
3. `sizeof` of the whole array, or a count times `sizeof` of one element, is a complete extent.

With the three rules, all five wrappers and the project import are verified, and no other result of the samples or the project changes. Add negative tests: a length parameter that the wrapper changes before the copy, a length that belongs to another pointer, and a count that exceeds the array.

#### G2: baseline keys contain positions

The `tree-moved` scenario adds one comment line at the top of [port.c](samples/wasm-api-check-review/native/port.c) and compares with the report of the unchanged tree. All 10 findings become `CHANGED` and the run exits 1. The findings say the same thing at another line.

On the embedded project, an offline replay of the stored report gives these results.

| Edit | Result |
| --- | --- |
| One row added to a native table | 30 of 78 findings `CHANGED`, exit 1 |
| One line added to a shared header | 18 `CHANGED`, exit 1 |
| One line added to the message header | 19 `CHANGED`, exit 2 |
| Checkout moved to another directory | 76 `CHANGED`, exit 1 |
| One more app since the baseline | `BASELINE_INVALID`, exit 2, no comparison |

Cause: the finding signature includes `location`, `guest_location`, `native_location`, `candidate_provider.location` and the `path:line:col` texts inside `message`. An app set that differs from the baseline is an input error.

**Fix.** Leave positions out of the signature: drop the three location fields and `candidate_provider.location`, and reduce `path:line:col` in messages to the file name. Keep the positions in the output for the reader. Treat an app without a stored report as an app with only new findings, and an app that is gone as resolved. A scratch copy of this fix gives 0 `CHANGED` for the first four edits and one `NEW` finding for the added app. It changes three tests of `test_baseline.py` that state the current app-set rule. Add a negative test in which a finding moves to another import with the same message.

### Limits of the gate features

#### G1: statements for loops and helpers

Statements match one registration call each. Some call sites register more than one module:

- One call in a loop that runs from the last row to the first ([register_stated.c](samples/wasm-api-check-review/native/register_stated.c), `-DDEMO_STATED_LOOP`), or in a `while` loop over the rows. Two statements for the one call give `REGISTRATION_UNUSED` twice. One statement binds, but the loop stays unresolved.
- One call inside the project's own registration function that runs a board step first (`-DDEMO_STATED_HELPER`). The table escapes into a defined function that is no forwarder, and the result is `TABLE_DYNAMIC`.

Both runs exit 2, and no statement can complete them. The control with one call per module passes. A related false result: after a getter call inside `if`, the locals `natives` and `count` are unstable, and an unconditional registration that uses them later is `PROVIDER_DYNAMIC` too.

**Fix.** Allow several statements for one call site when each names another module, and bind them by the module name. Accept a statement for a call inside a defined helper when the statement names the helper's call site.

#### G3: compiler identity is informational

`compilers.native` records the compiler of the build commands, the compiler after the path map, `mapped: true` and the version text of the replayed compiler. A different installation, or another version, is not a finding, and the baseline does not compare compilers. The report also has no checker or extractor version, so a baseline from another checker version is accepted without a note.

**Fix.** Record the checker version and the extractor build in the report. In a baseline comparison, report a different compiler version or checker version as one `NOTE` line, or as an input error when the user asks for it.

### Remaining coverage gaps

#### C34: a typed parameter copied whole into a private record

```c
int next_same(wasm_exec_env_t exec_env, const demo_frame_info_t *info)
{
    svc_frame_t frame;

    memcpy(&frame, info, sizeof(frame));
    return (int)frame.bytes;
}
```

`svc_frame_t` has the same fields and offsets as the guest record and is declared packed. The import is unverified with "reinterprets a typed native pointer", and no layout is compared. The control that assigns the fields is verified. A copy of the first member of a nested leading record (`uint16_t kind` of a header inside the guest record) is unverified with "Copied prefix of 2 bytes cannot be paired". Both were unverified at `a53978bfd`.

**Fix.** Compare a whole copy of a typed parameter like a private copy (V17 rules): verified when the layouts agree, a mismatch when they differ. Pair a scalar prefix with the leading scalar of the nested leading member.

#### C35: further shapes of the setup function

[register_shapes.c](samples/wasm-api-check-review/native/register_shapes.c) has four forms, each with exit 2 and no providers:

- `-DDEMO_SHAPE_LABELS`: a cleanup label before the result label.
- `-DDEMO_SHAPE_INT`: one exit label and an integer result that starts as `-1`.
- `-DDEMO_SHAPE_CHAIN`: guarded steps, one of which is no registration.
- `-DDEMO_SHAPE_CLEAR`: static initialization arguments cleared with `memset` before use.

Probes found three more forms: a repeat flag read through an accessor, a repeat guard whose result is in a variable, and an entry function without a result that calls a board step. Registration helpers whose bodies contain a guard, a list, a board step, a skip or four registrations stay unresolved at both commits. That is conservative.

**Fix.** Add the forms one at a time when a code base needs them, each with the negative variants that C32 used.

#### V31: raw bits of a float copied into an integer

A wrapper copies the first member of the guest record, a `float`, into a `uint32_t` to forward the raw bits. The result is a `LAYOUT_TYPE` mismatch, float against integer. The tests state this result on purpose. It is correct when the native side reads the value as a number, and wrong when it only moves the bits. It was unverified at `a53978bfd`. A mismatch cannot be waived.

**Fix.** Report a float/integer pair of equal size and alignment as unverified with its own code, so that a waiver can accept it.

### Not tested in this review

The review stopped before these parts were checked. Treat them as open.

- The fourth sample set ran with GCC 13 only. It did not run with Clang 18 or the licensed `ccac`, and not against the scratch copy of the checker. The scratch fixes were checked with probes of the same shapes.
- V30, G1, G3, C34, C35 and V31 have no scratch fix. Their proposed fixes are untested.
- The scratch fixes did not run with the licensed `ccac` on the sample.
- A statement without a line number keeps binding after the call site changes. Whether a statement should carry a fingerprint of the call was not tried.
- A statement without `count` registers the whole array. Whether that includes a terminator row was not tried.
- `--replay-keep` rejects every option that starts with `-o`. Other output options, for example `-MF`, can still be kept. Not tried.
- From reading the code: a baseline from another checker version is accepted, a lint baseline does not gate a lost provider, and `BASELINE_INVALID` turns a mismatch run (exit 1) into exit 2. None of these was run.
- The original Windows build of the embedded project. All project runs used its compilation database through path maps on Linux.

### How the third review fixes were checked

- The test suite at `26aeb28b8`: 1,733 passed, 1 skipped, 5:32.
- The three earlier sample sets with Clang 18, GCC 13 and the licensed `ccac`: 32 `FIXED` and 10 `OK` (34 with `--ccac`), 21 and 13, 22 and 13. The fourth set with GCC 13: 16 `REPRODUCED` and 13 `OK`, exit 0. The earlier sets were rerun after the sample change and keep their 42, 34 and 35 lines.
- The probes of the previous review at this commit, and about 50 new probes of copies, variadic bodies, integer addresses, statements, setup shapes and helper bodies. Before/after results came from an export of `a53978bfd` with its own extractor build.
- The embedded project with unchanged release commands, with and without baselines, and with the scratch copy. The WAMR Linux runner in Release and Debug: 240 of 240 providers verified, exit 0.
- The scratch copy (C33, V29, G2) with the test suite: 1,730 passed, 3 failed, 1 skipped. The three failures are the app-set tests that G2 changes on purpose.

## Third review fixes

The [historical review below](#review-of-the-follow-up-fixes) describes commit `a53978bfd`. This round addresses V24–V28, C28–C32, P9 and P10 and adds the three requested build-gate features. The original project measurements remain historical evidence. The licensed compiler and original embedded build were unavailable during implementation.

| Items | Current behavior |
| --- | --- |
| V24, V28 | A write through a returned row with no proved table origin makes registration discovery incomplete. An undefined registration helper has unknown module scope even when its first argument is a string. |
| V25, C29–C31 | Copy evidence retains its byte extent, combines compatible observations and distinguishes direct access from separate storage. A unique leading guest member can supply a prefix layout. Unknown prefixes remain unverified. Typed scalar and pointer destinations can expose measurable differences. |
| C28, V26, V27 | Integer variadic arguments are value uses even when converted from an address. Wider scalar member copies expose incompatible element types. A list forwarded to a scanning function cannot establish logging evidence. |
| C32 | Additional setup forms require bounded proofs of result propagation, repeat flags, table immutability and optional getter rows. Ambiguous forms remain incomplete. |
| P9, P10 | Reject vendor batch-script output and keep overrides that replace the replay's output or compilation step. Empty compiler macro output identifies the replay failure and the drop override. |
| Build gates | Reviewed registration statements, stored-report comparison and compiler identity are available through the [command guide](test-tools/struct-layout-checker/README.md#reviewed-registrations-and-build-gates). |

The [sample integration tests](test-tools/struct-layout-checker/tests/integration/test_review_sample.py) exercise all three scenario sets. The reviewed snapshot reproduced all 22 third-set findings with Clang 18 and GCC 13. The updated checker prints 22 `FIXED` and 13 `OK` lines. The earlier sets retain their 42 and 34 lines. The [evidence reference](test-tools/struct-layout-checker/doc/evidence.md) documents the acceptance conditions and remaining limits.

Three earlier test cases now reflect C29 and C30. Duplicate observations of one record still expose a measured difference, and copying a wider scalar in either direction supplies type evidence. The C32 mutability tests now introduce real writes to the private arrays. An array that lacks a `const` qualifier can still be proved unchanged.

## Review of the follow-up fixes

This section is historical. Its verdict, project measurements and reproduction counts describe `a53978bfd` before the third review fixes above.

This section reviews commit `a53978bfd` on `dev/wamr-api-checker`, 24 commits on top of upstream `e14f74585`. It covers the five commits that are summarized under [Follow-up fixes](#follow-up-fixes). They answer the [review of the fixes](#review-of-the-fixes), whose items were V19–V23, C20–C27, P7 and P8. New items continue that numbering. V items are wrong verdicts, C items are coverage gaps and P items concern the replay of build commands. Every example uses invented names. The [review sample](samples/wasm-api-check-review/README.md#third-review-items) reproduces the new items with `python3 run.py --third`.

The checker is a build-time static analysis tool. It compares the C declarations and the compiler layouts that a guest module and its host use for the same imported functions. Every item below is about the accuracy or the coverage of that comparison on ordinary C code. The review does not analyze runtime behavior, and the sample runs no application code. The [terms](#terms) of the first review apply.

[Verdict](#verdict-on-the-follow-up-fixes) · [Earlier items](#status-of-items-v19-to-p8) · [Project evaluation](#third-evaluation-on-the-embedded-project) · [New items](#items-of-the-third-review) · [First fixes](#results-to-correct-first) · [Further results](#further-results-to-correct) · [Coverage](#further-coverage-of-copies-and-setup-code) · [Replay](#replay-of-vendor-options-and-overrides) · [Product use](#before-the-checker-gates-a-product-build) · [How it was checked](#how-the-follow-up-fixes-were-checked)

### Verdict on the follow-up fixes

All 15 items of the previous review are fixed, and the fixes hold on real code. For the first time the checker evaluates the embedded project as committed, without a scratch patch. It finds 160 providers, verifies 246 of 287 imports and reports 12 mismatches, which come from three real differences, in under three minutes. The result equals the scratch-patched result of the previous review import by import, except that `env.memcpy` is verified again. The two earlier sets of the sample print `FIXED` for all 55 items and `OK` for all 23 controls with Clang 18, GCC 13 and the licensed `ccac`. No scenario needed a changed expectation. The test suite grew from 1,241 to 1,483 tests and passes.

This review then tried the new rules with more than 60 further shapes of ordinary C code. Most give the right result. That includes every other way that was tried in which a table or one of its rows leaves a function. Three results need a correction before the exit status can serve as a gate.

- **One wrong pass (V24).** A lookup helper returns a table row, and its caller replaces the wrapper in that row. The import is verified against the old wrapper and the run exits 0.
- **Confirmed mismatches for correct code (V25).** A wrapper that copies the leading bytes of its buffer into a local record gets exit 1. A waiver cannot accept a mismatch, so a gated build would stop without a reviewed way forward.
- **A verified result that was lost (C28).** A wrapper that prints the address of its parameter as an integer, for example with `0x%x`, is now unverified.

The other new items are narrow: three wrong verdicts of low weight (V26–V28), three gaps in the new copy rules (C29–C31), shapes of setup code that stay unresolved (C32) and two details of the replay (P9 and P10). None of the new items occurs in the evaluated project.

**Readiness.** The checker can run on the product build as a reporting step now. Its results on the embedded project are stable, every finding there was traced to a real cause in the project's code, and a run writes nothing into the build tree. Before its exit status gates the product build, three things remain.

1. V24, V25 and C28. Each fix is small and was tried in a scratch copy of the checker.
2. The work in the project that the reports ask for: three real differences, and ten imports that stay unverified after one waiver. The [evaluation](#third-evaluation-on-the-embedded-project) lists them.
3. Three additions that a gate needs in daily use: a reviewed statement for a registration that the checker cannot resolve, a comparison with a stored baseline, and the compiler identity in the report. See [Before the checker gates a product build](#before-the-checker-gates-a-product-build).

Recommended order of work:

1. V24, V25 and C28.
2. The three additions for a gate.
3. V26–V28, C29–C31, P9 and P10.
4. C32, when a code base needs one of its shapes.

### Status of items V19 to P8

| Items | Status | Remaining |
| --- | --- | --- |
| P7 | Fixed. Target options of `ccac` reach the compiler, and the commands of the embedded project replay unchanged. | One more option that writes a file passes the filter (P9). |
| P8 | Fixed. Dependency requests through `-Wp,` are stripped. `--replay-keep` and `--replay-drop` handle every other option, and the `INPUT` message names both. | `--replay-keep` also accepts the output option (P10). |
| C20 | Fixed. `bsearch` counts as a reader with and without an inline body. The Debug and Release builds of the WAMR Linux runner give 240 verified providers. | The result of the search can leave its function through a return statement (V24). |
| C21, C22 | Fixed. | |
| C23 | Fixed. An earlier exit that reports failure no longer makes the registrations conditional. | Setup functions that report failure in another way (C32). |
| C24 | Fixed. `env.memcpy` of the embedded project is verified again. | |
| C25 | Fixed. An unresolved registration affects the imports of its module only, and an incomplete import still shows the comparison with the known provider. | The module of a helper without a definition is taken from its first argument (V28). |
| C26 | Fixed for a copy to or from a local record object. | The copy is compared as the whole pointee (V25). A scalar object, a record behind a pointer and a cast beside the copy are not covered (C29–C31). |
| C27 | Fixed: row alias, walking parameter, trace macro, skipped empty table, empty initializer record with local or static storage, repeat guard and cast through an integer. | Further shapes (C32). |
| V19 | Fixed. A variadic argument is a value use only with logging evidence. The deferred logging controls keep their results. | An address that is passed as an integer is treated like a pointer (C28). A body that forwards its list to a scanning function is accepted (V27). |
| V20, V21, V22 | Fixed. | |
| V23 | Fixed for arrays of records. The wrapper of the embedded project that copies three member arrays now gets three comparisons, and they pass. | Arrays of scalars (V26). |

### Third evaluation on the embedded project

The setup is that of the [first evaluation](#evaluation-on-an-embedded-project): an RTOS host built with `ccac`, 54 C units in the native target, 19 guest apps and 287 linked imports. Sources and release commands were unchanged. The first three runs use the checker exactly as committed.

| Run | Providers | Verified | Mismatch | Unverified | Exit | Time |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `lint` | 160 | 156 | 0 | 4 | 2 | 1:52 |
| `check`, 19 apps | 160 | 246 | 12 | 29 | 1 | 2:39 |
| The same with one waiver | 160 | 246 | 12 | 10 and 19 waived | 1 | 2:20 |
| `check`, scratch copy with the fixes proposed below | 160 | 246 | 12 | 29 | 1 | 2:32 |

`lint` counts providers. The four unverified ones are wrappers with integer parameters narrower than 32 bits, which the checker does not verify for this target (`WRAPPER_NARROW`).

The `check` run equals the run that the previous review obtained with its scratch patches, import by import, with one difference: `env.memcpy` is verified (C24). The 12 mismatches are three differences in the project's code. One wrapper reads a packed record in place through an unpacked private copy (6 apps, alignment 1 on the guest side and 4 on the native side). One shared record holds arrays of plain `char`, and the two compilers disagree on the signedness of `char` (5 apps). One import has no provider. The 29 unverified imports have four causes: an embedded pointer field that one wrapper forwards unchanged (19 apps, accepted by one waiver), narrow integer parameters in three wrappers (8 imports), one app that calls an import without its typed facade, and one wrapper with two untyped pointers.

Repeated runs gave identical findings. Peak memory use is 655 MB. No run wrote a file into the build directory of the project. The last row shows that the fixes proposed in this review change no result of the project.

For exit 0 the project has to resolve the three differences, give the narrow wrapper parameters 32 bits, call the one import through its facade, give the two pointers a type and keep the one waiver. All of this is work in the project. None of it needs a change of the checker.

### Items of the third review

| ID | Summary | Effect | Scenario |
| --- | --- | --- | --- |
| [V24](#v24-a-table-row-returned-by-a-lookup-helper) | Table row returned by a lookup helper and replaced by the caller. | Verified, exit 0. | `rows`, `rows-search` |
| [V25](#v25-a-copy-of-the-leading-bytes-compared-as-the-whole-pointee) | Copy of the leading bytes compared as the whole pointee. | Mismatch for correct code, exit 1. Was unverified. | `extra` |
| [C28](#c28-an-address-printed-as-an-integer) | Address printed as an integer. | Unverified. Was verified. | `extra` |
| [V26](#v26-a-member-array-of-scalars-copied-into-wider-elements) | Member array of scalars copied into wider elements. | Verified. | `extra` |
| [V27](#v27-an-argument-list-forwarded-to-a-scanning-function) | Argument list forwarded to a scanning function. | Verified. | `extra` |
| [V28](#v28-the-module-of-a-registration-helper-without-a-definition) | Module of a registration helper without a definition. | Import verified while the run exits 2. | `owner` |
| [C29](#c29-a-cast-and-a-copy-of-the-same-record) | Cast and copy of the same record. | Unverified. One alignment difference is no longer reported. | `extra` |
| [C30](#c30-a-scalar-read-with-a-byte-copy) | Scalar read with a byte copy. | Unverified. | `extra` |
| [C31](#c31-a-copy-into-a-record-reached-through-a-pointer) | Copy into a record reached through a pointer. | Unverified. The layout difference is not reported. | `extra` |
| [C32](#c32-further-shapes-of-the-setup-function) | Further shapes of the setup function. | No providers. | `setup-*` |
| [P9](#p9-one-more-vendor-option-that-writes-a-file) | One more vendor option that writes a file. | A file in the build directory and an unclear `INPUT` message. | Licensed compiler only |
| [P10](#p10-the-keep-override-accepts-the-output-option) | `--replay-keep` accepts the output option. | Object files of the build are replaced. | Command below |

### Results to correct first

#### V24: a table row returned by a lookup helper

```c
/* Returns the row of the named function in the "port" table. */
static NativeSymbol *demo_find_native(const char *name)
{
    NativeSymbol *natives;
    uint32_t count = get_port_natives(&natives);

    for (uint32_t i = 0; i < count; i++) {
        if (strcmp(natives[i].symbol, name) == 0)
            return &natives[i];
    }
    return NULL;
}

bool demo_use_legacy_name(void)
{
    NativeSymbol *row = demo_find_native("demo_app_port_get_name");

    if (!row)
        return false;
    row->func_ptr = (void *)port_get_name_v2; /* a wrapper for another record */
    return true;
}
```

`demo_app_port_get_name` is verified against the wrapper of the table initializer, and the run exits 0. This is the family of V7. The loop form above gave the same result at the earlier commits. A second form is new. When the helper is `return bsearch(name, natives, count, sizeof(NativeSymbol), demo_symbol_cmp);`, the earlier commit left the table unresolved because of the `bsearch` call (C20), and the reader rule for `bsearch` now accepts it. A helper that returns a pointer to const, with a cast in the caller, gives the same pass.

The reader rule itself is careful. A search result that is stored in a local variable, assigned later, kept in a struct member or a file-scope variable, cast, passed to a helper, used with `memcpy` or written by a struct assignment makes the table `TABLE_DYNAMIC` in every case that was tried. Only the return statement is not followed.

**Cause.** The extractor sees the write and records the helper's name in `dynamic_getters`. `mark_dynamic` in [bindings.py](test-tools/struct-layout-checker/utils/checks/bindings.py) then looks up a getter of that name. The helper is no getter, because it returns one row and not a table with its count. The lookup finds nothing, and the function returns without a finding.

**Fix.** When `mark_dynamic` cannot resolve the name, the changed table is unknown. Add a `PROVIDER_UNRESOLVED` finding without a module, so that every lookup is incomplete. The reader branch of `_registrations` calls the same function and needs the same treatment. As a refinement, the extractor can record the table behind each returned row, so that only this table becomes `TABLE_DYNAMIC`. Tried in a scratch copy: the three forms are unverified, and the controls stay verified (a caller that only tests or reads the row, a helper that returns one field).

#### V25: a copy of the leading bytes compared as the whole pointee

```c
/* Guest: int demo_app_extra_head(const uint8_t *data, uint32_t len); */
int extra_head(wasm_exec_env_t exec_env, const uint8_t *data, uint32_t len)
{
    demo_head_t head; /* uint16_t kind, length */

    if (len < sizeof(head))
        return -1;
    memcpy(&head, data, sizeof(head));
    return head.kind;
}

/* Guest: typedef struct { demo_head_t head; uint32_t body[4]; } demo_packet_t; */
int extra_prefix(wasm_exec_env_t exec_env, const void *packet, uint32_t size)
{
    demo_head_t head;

    if (size < sizeof(head))
        return -1;
    memcpy(&head, packet, sizeof(head));
    return head.length;
}
```

`extra_head` gives a `MEMORY_ROLE` mismatch, "Guest and inferred native pointee categories disagree". `extra_prefix` gives eight layout mismatches, starting with size 20 against 4. Both runs exit 1. Both imports were unverified at the previous commit. Both wrappers are correct C. A copy of the leading bytes into a local record is the usual way to read a header, and it needs no alignment.

**Cause.** The rule for C26 records the type of the local object as the observed type of the whole parameter (`record_cast` with `copy` in [memory.cpp](test-tools/struct-layout-checker/utils/extractor/memory.cpp)). It considers neither the number of bytes copied nor the guest's declaration. `check_memory` in [contracts.py](test-tools/struct-layout-checker/utils/checks/contracts.py) then compares the guest pointee with that record. A byte pointee gives the category message. A larger guest record gives a size difference and a difference for each field.

**Why it matters.** Exit 1 means a confirmed difference, and a waiver cannot accept it. A gated build would stop on correct code, and the only ways forward would be to rewrite the wrapper or to change the checker.

**Fix.** Three rules, each tried in a scratch copy.

1. When both declarations are byte or `void` pointers, a copy into separate storage adds no guest layout. Keep the byte-buffer result. Report the record as an unverified `MEMORY_ROLE` finding that a waiver can accept, for example "Guest declares bytes while native code copies them into demo_head_t". The scratch copy gives this result for `extra_head`.
2. When the copied record is smaller than the guest record, compare it with the leading part of the guest record. Here that is the first member, `head`, and `extra_prefix` is verified. When no leading member has this size, report an unverified finding with both sizes. A record that is larger than the guest record remains a mismatch.
3. The first rule also fits a record that is read in place. `(const svc_wire_head_t *)data` on a byte parameter gives the same `MEMORY_ROLE` mismatch, at this commit and at the previous one, also for a packed record. For an in-place read the alignment rule can decide: `LAYOUT_ALIGNMENT` when the record needs more than byte alignment, and the unverified finding otherwise.

#### C28: an address printed as an integer

```c
int extra_trace(wasm_exec_env_t exec_env, const demo_frame_info_t *info)
{
    demo_log("frame info at 0x%x", (unsigned int)(uintptr_t)info);
    return (int)info->bytes;
}
```

The import is `MEMORY_ROLE` unverified with "The wrapper or its helper reinterprets a typed native pointer". With an erased parameter and one cast the message is "conflicting or incomplete evidence in helper demo_log". A `%lx` conversion with `unsigned long` behaves the same. Both wrappers were verified at the previous commit, and both are verified with `%p`. The integer form is common on small targets, where the logging function has no `%p` conversion or the project prefers a fixed width.

**Cause.** The fix for V19 asks for a literal `%p`, a printf attribute or a forwarding body. `emitHelperCalls` in [memory.cpp](test-tools/struct-layout-checker/utils/extractor/memory.cpp) finds the parameter with `strip`, which removes the integer casts, so the integer argument counts as a pointer argument whose conversion is not `%p`. In `retainedUse` the pointer-to-integer conversion is followed only when it is the argument itself.

**Fix.** In `variadicValue`, accept an argument whose expression has no pointer type. An integer is passed by value, whatever the callee does with it. In `retainedUse`, follow parentheses and integer conversions from the pointer-to-integer conversion up to the call. Tried in a scratch copy: both wrappers are verified.

### Further results to correct

#### V26: a member array of scalars copied into wider elements

```c
/* Shared: typedef struct { uint32_t count; uint16_t levels[4]; } demo_table_t; */
int extra_levels(wasm_exec_env_t exec_env, const demo_table_t *table)
{
    uint32_t levels[4];

    memcpy(levels, table->levels, sizeof(levels));
    return (int)levels[0];
}
```

The import is verified. The rule for V23 adds a `member_copy` observation only when both element types are records. The same copy from a parameter of type `const uint16_t *` gives `MEMORY_ROLE` unverified, so the two rules disagree.

**Fix.** For a member, treat scalar elements of another width or another kind like the parameter case, or compare the two element types. Elements of one byte stay excluded, as in C24. Tried in a scratch copy with the first choice: the import is unverified, and the control with equal element types stays verified.

#### V27: an argument list forwarded to a scanning function

```c
/* Stores the values that it reads from the text, like vsscanf. */
int demo_vscan(const char *text, const char *format, va_list args)
    __attribute__((format(scanf, 2, 0)));

static void demo_scan_all(const char *text, const char *format, ...)
{
    va_list args;

    va_start(args, format);
    demo_vscan(text, format, args);
    va_end(args);
}

int extra_scan(wasm_exec_env_t exec_env, void *out, uint32_t size)
{
    demo_stats_t *stats = out;

    if (!out || size != sizeof(*stats))
        return -1;
    stats->frames = 0;
    demo_scan_all("7", "%hu", out); /* stores 16 bits through out */
    return 0;
}
```

The import is verified against `demo_stats_t`. V19 is fixed for a variadic function without a body. For a body that passes its list on, `forwardsVariadicList` accepts any direct callee, and `variadicValue` returns before it reads the literal format. A format of `%s` gives the same result, while the [evidence reference](test-tools/struct-layout-checker/doc/evidence.md#pointer-evidence) says that such a conversion cannot establish a value use.

**Fix.** Reject a forwarding body whose callee has a `scanf` format attribute or a name of the scan family. State in the evidence reference that the format is not examined for a forwarding body, because deferred logging can place type tags between the arguments. Tried in a scratch copy: the import is unverified, and the control that forwards to a printing function stays verified.

#### V28: the module of a registration helper without a definition

```c
/* Not in the database. The first argument is a label for its log lines. */
bool demo_register_table(const char *owner, NativeSymbol *table, uint32_t count);

bool demo_register_natives(void)
{
    ...
    return demo_register_table("legacy", port_natives_v2, 1);
}
```

The run exits 2 with "unresolved helper demo_register_table", which is right. `port.demo_app_port_get_name` is reported as verified with `provider_complete: true`. The scope rule for C25 takes the module of the finding from the first argument of the call. For a helper without a definition nothing shows that this argument is the module name. The helper can register the table as "port", and then the other wrapper provides the import.

**Fix.** Give the finding for an unresolved helper no module, so that it affects every import. No run passes because of this item, since the exit status is 2 in both cases. The per-import verdict is what changes. Tried in a scratch copy.

### Further coverage of copies and setup code

#### C29: a cast and a copy of the same record

```c
static demo_frame_info_t last_frame;

int extra_both(wasm_exec_env_t exec_env, const void *buf, uint32_t size)
{
    const demo_frame_info_t *in = buf;

    if (!buf || size != sizeof(*in) || in->bytes == 0)
        return -1;
    memcpy(&last_frame, buf, sizeof(last_frame));
    return 0;
}
```

The wrapper checks one field and stores the record. Both uses name the guest's type, and the import is `MEMORY_ROLE` unverified with "in helper memcpy". Copying from `in` gives the same status. `last_frame = *in;` is verified. A third form is `extra_twice` in the sample. It reads the service's unpacked copy of a packed record in place and also copies it. The cast alone gives the `LAYOUT_ALIGNMENT` mismatch of C14. With the copy the import is unverified and the alignment difference is not reported.

**Cause.** The cast and the copy give two `record_cast` observations, and `check_memory` asks for exactly one. The helper list of the cast contains `memcpy`, which has no definition in the database. `retainedUse` does not accept a typed pointer that is passed to `memcpy`.

**Fix.** Leave recognized copy calls out of the helper list of a cast, because the copy rule covers them. In `retainedUse`, accept a typed pointer that is passed to a recognized copy when the other operand has the same pointee type or is a byte pointer. In `check_memory`, treat observations that name the same type as one. An in-place use keeps its alignment requirement. Tried in a scratch copy: the first two forms are verified, and `extra_twice` reports the alignment mismatch.

#### C30: a scalar read with a byte copy

```c
/* Guest: int demo_app_extra_word(const uint32_t *value); */
int extra_word(wasm_exec_env_t exec_env, const void *value)
{
    uint32_t word;

    memcpy(&word, value, sizeof(word));
    return (int)word;
}
```

The import is unverified with "Erased native pointee has no single observed type". The copy rule records record objects only, and a test of the branch states this. A read through `const uint32_t *` is verified.

**Fix.** Record a scalar object that is wider than one byte in the same way. This depends on the first rule of V25, so that a length field read from a byte buffer gives no finding.

#### C31: a copy into a record reached through a pointer

```c
svc_frame_v1_t *slot = svc_slot(0); /* uint16_t frame, flags; uint32_t bytes */

if (size != sizeof(*slot))
    return -1;
memcpy(slot, buf, sizeof(*slot));
```

The guest passes a `demo_frame_info_t` with two 32-bit fields. The import is unverified, and the layout difference is not reported. With `&slots[0]` as the destination it is a mismatch.

**Fix.** When the other operand of the copy is no address of an object, use its pointee type or its element type. Tried in a scratch copy together with C30: `extra_word` is verified and `extra_slot` is a mismatch.

#### C32: further shapes of the setup function

Each shape below gives `PROVIDER_DYNAMIC` or `PROVIDER_UNRESOLVED`, and the affected registrations give no providers. The checker never picks a wrong provider for them. The first eight have scenarios. No shape occurs in the evaluated project, so each rule can wait until a code base needs it.

| Shape | Example | Possible rule |
| --- | --- | --- |
| Repeat guard in a function that returns 0 for success. | `if (registered) return 0;` | Apply the rule for `return true` when the other exits return a negative constant. |
| One exit label with the result in a variable. | `bool ok = false; ... goto out; ... ok = true; out: return ok;` | The variable is false on every jump when its only assignment follows the last registration. |
| One return statement after guarded steps. | `if (ok) { ...; ok = wasm_runtime_register_natives(...); } return ok;` | A step under `if (ok)` has run whenever the function returns true. |
| Setup that returns a handle. | `if (!demo_board_init()) return NULL;` | A null pointer result reports failure like `false`. |
| Entry function without a result. | `if (!wasm_runtime_init()) return;` | Treat a failed start of the runtime like a failed registration. |
| Loop that stores the result. | `ok = wasm_runtime_register_natives(...); if (!ok) return false;` | Follow the single assignment to the test. |
| Module table that is not const. | `static struct demo_module modules[] = { ... };` | A file-local array that no code writes or takes the address of keeps its initializer. |
| Row without a getter. | `if (!modules[i].get_natives) continue;` | Leave out the rows whose getter is a null constant. |
| Initializer record with static storage that carries a table. | `static RuntimeInitArgs init_args;` | Read the fields like those of a local record when all writes are in the calling function. |
| Loop with an `int` index and a cast count. | `(uint32_t)count` | Accept a widening or sign conversion of the count. |

Two related shapes should stay unresolved. A repeat guard that sets its flag before the registrations, `if (registered) return true; registered = true;`, returns true on a second call even when the first call failed halfway. A lookup whose table parameter is not a pointer to const can write to the table.

The rule for C23 follows a convention that the README should state among its limits. A tested nonzero status counts as a failure. `if (legacy != 0) return legacy;` between two registrations of the same name is therefore accepted, and the import is verified against the later table, also when a positive value means success in that code base.

The same question arises for every shape that a recognizer does not know. The first addition under [Before the checker gates a product build](#before-the-checker-gates-a-product-build) answers it without a new rule for each shape.

### Replay of vendor options and overrides

#### P9: one more vendor option that writes a file

```sh
ccac -HL -Hnosdata -Hbatchnotmp=cmds.sh -c port.c -o port.o
```

`ccac_flags` in [commands.py](test-tools/struct-layout-checker/utils/compiler/commands.py) stops on `-Hkeepasm`, `-Hkeeptmp` and `-Hbatch`, each with or without a value. The compiler has a second spelling of the last one, `-Hbatchnotmp`, which also writes a shell script and compiles nothing. It passes the filter. With the licensed compiler the replay writes `cmds.sh` into the build directory. The compiler prints no macros, and the run ends with `INPUT`, "ccac discovery requires a little-endian ILP32 ARC configuration", which does not name the option. `-Hnoobj`, which runs the front end only, gives `WRAPPER_EVIDENCE` for every provider, because the measurement finds no object file.

Fifteen other options were replayed with the licensed compiler. `-Hlto`, `-Hmerge`, `-Hmerge0`, `-Hkeep`, `-Hobjdir=`, `-Houtdir=`, `-Hanno`, `-Hremarks`, `-Hinline_report`, `-Hattributes`, `-Hcomment` and `-Hasopt=-l` give the results of the plain command and no new file. `-Hkeepasm=`, `-Hbatch` and an option that the compiler itself rejects end with a clear `INPUT` message. `check` gives the same findings with and without `-Hlto` and `-Hmerge`.

**Fix.** Add `-Hbatchnotmp` to the list. When the macro query returns nothing, say that the compiler produced no output for the replayed command, and name `--replay-drop`.

#### P10: the keep override accepts the output option

```sh
python3 main.py lint --native-db host --replay-keep=-o
```

The override keeps `-o FILE` in the replayed command. The preprocessing step then writes to the object file of the build. After the run every object file of the native database holds preprocessed C text, and the report says `NO_COVERAGE` with exit 2. The documentation warns that a kept option keeps its outputs. This option can never be useful, because the replay has to choose its own output, and the result is a build tree whose object files are newer than their sources and no longer objects.

**Fix.** Refuse `--replay-keep` for the options that select the output or the compilation step: `-o`, `--output`, `-c`, `-S`, `-E` and `-fsyntax-only`. Report it as `INPUT` before any compiler runs.

### Before the checker gates a product build

1. **Fix V24, V25 and C28.** After that, no known shape gives a wrong pass, and no known shape of correct code gives exit 1.
2. **Add a reviewed statement for a registration that the checker cannot resolve.** A finding about registration discovery belongs to no import, so a waiver cannot accept it. When setup code takes a shape that no recognizer knows, every import of the module stays unverified until the checker is extended. C32 lists ten such shapes. A statement in the waiver file, or in a file beside it, could name the module, the table, the source file of the call and a reason. The checker would use it for that call, mark the providers as stated and not proved, and report a statement that matches no unresolved call like an unused waiver. A confirmed mismatch stays outside every waiver, which is why V25 matters.
3. **Add a comparison with a stored baseline.** The project starts with 12 mismatches and 10 unverified imports after its waiver. Until all of them are resolved, the exit status cannot gate anything. A mode that compares a run with a stored report and fails only on a new or changed finding lets the gate start at once. The [enhancement tables](#ci-command-line-and-reporting-improvements) list it as strict regression mode. For product use it belongs to the first group.
4. **Put the compiler identity into the report.** `--native-path-map` can replace the recorded compiler with another executable. The evaluation here mapped the project's compiler release to an older installed one, and nothing in the JSON shows it. Record for each side the executable that ran and its version text, and mark a compiler that a path map replaced. The gate should measure with the release that builds the product. The enhancement tables list this under build provenance.
5. **Run the gate where the product compiler runs.** A run needs a Linux host or WSL, LLVM and Clang 18–21 development files for the extractor, wasi-sdk, the licensed vendor compiler and both compilation databases of the same build, with path maps for recorded Windows paths. It takes under three minutes and 0.7 GB for 54 native units and 19 apps.
6. **Choose the exit policy.** Exit 1 can gate the build as soon as the project has resolved its three differences. Exit 2 can gate it after the project work listed in the [evaluation](#third-evaluation-on-the-embedded-project), or from the first day with the baseline of point 3.

### How the follow-up fixes were checked

- Environment: x86-64 Linux, LLVM 18 for the extractor, wasi-sdk with Clang 21, host Clang 18 and GCC 13, and a licensed MetaWare `ccac`.
- `python3 -m pytest -q tests` gives 1,483 passed and 1 skipped in under five minutes. The skipped test needs an Arm cross compiler.
- The default run of the sample prints 32 `FIXED` and 10 `OK` lines with Clang 18 and with GCC, and 34 `FIXED` with `--ccac`. The `--followup` run prints 21 `FIXED` and 13 `OK` lines with Clang 18, with GCC and with the licensed `ccac` in place of the stand-in driver.
- The `--third` run prints 22 `REPRODUCED` and 13 `OK` lines with Clang 18, with GCC and with the licensed `ccac` as the native compiler. The integration test of the sample still passes with the added files.
- `lint` of the WAMR Linux runner gives 240 verified providers in the Debug and in the Release configuration.
- The 29 registration shapes of the previous review were run again. Of the 19 that tested coverage, 14 now pass and the other 5 appear under C32. The 10 that must stay unverified still do.
- New shapes that gave correct results: eleven ways to write through a `bsearch` result, a lookup through the getter column followed by a write, a row alias that is cast or passed on, a walking parameter that is cast, a module name in a variable, an initializer record that a helper fills with a table in four ways, a static initializer record that another function fills, `-Wp,-MD` and the two override options.
- The fixes proposed for V24–V28, C28–C31 and P9 were applied to a scratch copy of the checker outside the repository. With it the `--third` run prints 14 `FIXED`, 13 `OK` and the 8 `REPRODUCED` lines of C32, the two earlier sets print the same lines as before, and the result on the embedded project is unchanged import by import. The suite gives 1,480 passed and 3 failed. The three failures are the tests that state the rules which C29 and C30 propose to change: `test_erased_copy_observes_only_a_record_object` with a scalar object in both directions, and `test_unresolved_record_reports_only_unique_measured_difference` with two observations of one record.

## Follow-up fixes

The [review of the fixes](#review-of-the-fixes) records the findings at `f5486b1c6`. This follow-up addresses V19–V23, C20–C27, P7 and P8 while preserving the earlier review and its original measurements.

| Items | Current rule |
| --- | --- |
| P7, P8 | Preserve vendor target options, strip dependency outputs and reject known additional side outputs. Use the [exact replay overrides](test-tools/struct-layout-checker/README.md#preprocessed-sources-and-compiler-options) for other reviewed switches. |
| C20–C22 | Recognize binary-search readers and their result aliases, resolve getter columns of constant global arrays and distinguish macro-local jumps from jumps that skip registration. |
| C23, C25 | Accept proved failure exits and limit incomplete lookup to affected modules. Show known-provider differences as unverified evidence while precedence remains uncertain. |
| C24, C26, V20, V23 | Byte pointers carry no copy layout. Model typed copies in both directions, infer erased parameters from local records and compare member-array element records with compiler measurements. |
| V19 | Require logging evidence before treating a variadic argument as a pointer-value use. Deferred logging controls retain their results. |
| V21, V22 | Exchanged field names remain mismatches. Equal-width private enum/integer pairs stay unverified when both types represent every enumerator. |
| C27 | Follow unchanged const row aliases, walking pointers, statement-macro traces and empty-table skips. Recognize empty local and private static runtime initializers, guarded repeat setup and casts through integers that preserve all pointer bits. |

The [sample](samples/wasm-api-check-review/README.md#follow-up-items) reproduced 21 findings and passed 13 controls before this round. With the fixes, Clang and GCC each produced 21 `FIXED` and 13 `OK` lines. The default run retained 32 `FIXED` and 10 `OK` lines. No scenario required a changed expectation.

The [regression suite](test-tools/struct-layout-checker/tests/integration/test_review_sample.py) combines two Windows path mappings, a complete target command, unoptimized lookup code, deferred logging, local row aliases and empty-table skips. With the ILP32 stand-in, lint found all 17 providers and the linked check reported the alignment difference for `port_enqueue`. The Linux Debug configuration verified all 240 providers. The licensed compiler and original embedded build remain separate validation steps.

## Review of the fixes

This section is historical. Its verdict, measurements and reproduction counts describe `f5486b1c6` before the follow-up fixes summarized above.

This section reviews commit `f5486b1c6` on `dev/wamr-api-checker`, 18 commits on top of upstream `e14f74585`. It covers the five commits that are summarized under [Fixes following the review](#fixes-following-the-review). They answer the [review of the squashed branch](#review-of-the-squashed-branch), whose items were V7–V18, C12–C19, P5 and P6. New items continue that numbering. V items are wrong verdicts, C items are coverage gaps and P items concern the replay of build commands. Every example uses invented names. The [review sample](samples/wasm-api-check-review/README.md#follow-up-items) reproduces each new item with `python3 run.py --followup`.

The checker is a build-time static analysis tool. It compares the C declarations and the compiler layouts that a guest module and its host use for the same imported functions. Every item below is about the accuracy or the coverage of that comparison on ordinary C code. The review does not analyze runtime behavior, and the sample runs no application code. The [terms](#terms) of the earlier review apply.

[Verdict](#verdict-on-the-fixes) · [Earlier items](#status-of-items-v7-to-p6) · [Project evaluation](#second-evaluation-on-the-embedded-project) · [New items](#items-of-this-round) · [Blocking items](#blocking-items) · [Results to correct](#results-to-correct) · [Further coverage](#further-coverage) · [Before product use](#before-product-use) · [How it was checked](#how-the-fixes-were-checked)

### Verdict on the fixes

The fixes are substantial, and they are correct for the code they were tested on. All 34 scenarios of the sample print `FIXED`, including the two that need the licensed `ccac`. The test suite grew from 940 to 1,241 tests and passes. In nine further registration shapes that this review tried, the checker never picked the wrong wrapper. The findings now name the statement, the helper or the caller that stopped a proof.

The branch is still not ready to gate the product build. On the evaluated project it again verifies nothing, for four reasons that no test of the branch covers.

1. **The replay rejects the project's compiler options (P7).** The fix for P5 accepts one `ccac -H` option. The project's commands contain seven others, such as `-HL` and `-Hnosdata`, which select the target and write no file. The run stops with `INPUT` after five seconds.
2. **The runtime's own lookup makes every registration incomplete (C20).** WAMR resolves an import with `bsearch` over a registered table. Where the C library declares `bsearch` without an inline body, the checker now treats this call as an unknown user of the table. Optimized glibc builds supply an inline body, so the tests of the branch pass. A Debug build of the WAMR Linux runner already shows the finding.
3. **Two shapes of the project's setup code are not recognized (C21 and C22).** The lookup function calls each module getter through the module table, and the RTOS logging macro contains `break` statements that leave its own `do { } while (0)`.
4. **One unresolved registration now makes every import unverified (C25).** This is the cautious reading of an incomplete registration list. It also turns each gap above into the loss of all results, including the layout differences that the checker has measured.

With scratch patches for P7, C20, C21 and C22 the checker gives the useful result of the earlier review again: 160 providers, 245 of 287 imports verified, and the 12 real differences reported. The fixes also changed three results for the worse (C24, V19 and V21) and left two earlier items partly open (V12 as V20, V17 as V22). One more wrong verdict of the same family as V12 occurs in a wrapper style that the evaluated project uses (V23).

Recommended order of work:

1. P7, C20, C21 and C22. They block the evaluated project.
2. C25 and C23, so that one gap no longer removes every result.
3. C24 and V19–V23.
4. C26, C27 and P8.

### Status of items V7 to P6

| Items | Status | Remaining |
| --- | --- | --- |
| V7–V11, V15 | Fixed. The tracking of tables is now based on types. | The rule for earlier exits is stricter than needed (C23). |
| V12 | Fixed when the parameter is the source of the copy. | Not when it is the destination (V20) or when a member is copied (V23). The rule also marks plain byte copies (C24). |
| V13, V14, V16, V18 | Fixed, including V16 with `ccac`. | |
| V17 | Fixed for an extra enumerator, an unsigned integer in place of an enum and renamed fields. | Exchanged field names are downgraded too (V21). A signed integer in place of an enum is still a mismatch (V22). |
| C12 | Fixed for a lookup that indexes its parameter. | Other forms of the lookup (C21 and C27). |
| C13 | Fixed. The walk has no depth limit. | A `break` inside the macro (C22). |
| C14 | Fixed, also for the logging macro of the evaluated project. | The rule covers every variadic call, not only logging (V19). |
| C15, C16, C17, C19 | Fixed. | A copy through a local record is a related gap (C26). |
| C18 | Fixed for a call before the getter. | A statement macro before the getter (C27). |
| P5 | Fixed for the listed options. | The rule for `ccac` rejects ordinary target options (P7). |
| P6 | Fixed for seven assembler switches. | Other forwarded options still stop the run (P8). |
| Other observations | Addressed: the `provider_complete` flag, the locations in findings, the measurement objects under LTO and LLVM output, the hint for a `bool` result and the documentation. | The effect of `provider_complete` is too wide (C25). |

### Second evaluation on the embedded project

The setup is that of the [earlier evaluation](#evaluation-on-an-embedded-project): an RTOS host built with `ccac`, 54 C units in the native target, 19 guest apps and 287 linked imports. Sources and release commands were unchanged. The scratch patches were applied to a copy of the checker outside the repository.

| Run | Providers | Verified | Mismatch | Unverified | Exit | Time |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `lint` or `check`, reviewed commit | | | | | 2 | 0:05 |
| `check`, scratch patch for P7 | 54 | 0 | 0 | 287 | 2 | 1:31 |
| `lint`, scratch patches for P7, C20, C21 and C22 | 160 | | | | 2 | 1:52 |
| `check`, the same patches | 160 | 245 | 12 | 30 | 1 | 2:38 |
| The same with one waiver | 160 | 245 | 12 | 11 and 19 waived | 1 | 2:40 |

The first run ends with `INPUT`, "cannot replay compiler option". The second run reports `PROVIDER_UNRESOLVED` at the `bsearch` call of the runtime and at the getter call of the lookup function, and `PROVIDER_DYNAMIC` for each of the eight rows of the registration loop. Every import is then unverified with "incomplete registrations prevent provider lookup". The third run leaves only the eight `WRAPPER_NARROW` findings.

The fourth run matches the result that the earlier review obtained with its scratch patches, with one exception. `env.memcpy` was verified and is now `MEMORY_ROLE` unverified in the one app that imports it (C24). The finding for the import that is called without its typed facade now names the calling function and its location. Peak memory use is unchanged at 656 MB. Run times vary with the load of the machine. Measured back to back, `lint` takes 110 s with the earlier version and 107 s with this one.

One verified import of the project deserves a note. Its wrapper translates the shared record into a private one, and it copies three member arrays with `memcpy` into arrays of a private element type. The checker compares the shared record only. The two element types agree today, which another import happens to confirm, but nothing compares them for this wrapper (V23).

### Items of this round

| ID | Summary | Effect | Scenario |
| --- | --- | --- | --- |
| [P7](#p7-target-options-of-ccac-are-rejected) | Target options of `ccac` are rejected. | Input error. Stops the evaluated project. | `ccac-target`, `ccac-combined` |
| [C20](#c20-a-binary-search-in-the-runtimes-own-lookup) | Binary search in the runtime's own lookup. | Registrations incomplete. Stops the evaluated project. | `search` |
| [C21](#c21-a-getter-called-through-the-module-table-outside-the-loop) | Getter called through the module table outside the loop. | Registrations incomplete. Stops the evaluated project. | `lookup-rows` |
| [C22](#c22-a-break-inside-a-statement-macro) | `break` inside a statement macro before a registration. | No providers. Stops the evaluated project. | `log-break`, `combined` |
| [C25](#c25-one-unresolved-registration-makes-every-import-unverified) | One unresolved registration makes every import unverified. | No results while any gap remains. | `partial` |
| [C24](#c24-bytes-copied-through-a-helper) | Bytes copied through a helper. | Unverified. Was verified. | `more` |
| [V19](#v19-a-variadic-function-that-uses-the-pointee) | Variadic function that uses the pointee. | Verified. Was unverified. | `more` |
| [V20](#v20-a-typed-parameter-as-the-destination-of-a-copy) | Typed parameter as the destination of a copy. | Verified. | `more` |
| [V21](#v21-a-private-copy-with-exchanged-field-names) | Private copy with exchanged field names. | Unverified and waivable. Was a mismatch. | `more` |
| [V22](#v22-a-private-copy-that-stores-an-enum-as-int) | Private copy that stores an enum as `int`. | False mismatch. | `more` |
| [V23](#v23-a-member-array-copied-into-another-element-layout) | Member array copied into another element layout. | Verified. | `more` |
| [C23](#c23-a-failed-initialization-check-before-the-registrations) | Failed initialization check before the registrations. | No providers. | `init-check` |
| [C26](#c26-a-copy-through-a-local-record) | Copy through a local record. | Unverified. | `more` |
| [C27](#c27-further-shapes) | Further shapes of lookups, loops and initializers. | No providers. | `reader-*`, `loop-*` |
| [P8](#p8-forwarded-options-outside-the-built-in-lists) | Forwarded options outside the built-in lists. | Input error. | `wp-deps` |

### Blocking items

#### P7: target options of ccac are rejected

```sh
ccac -HL -Hnosdata -Hoff=Stackcheck_alloca -Hnocrt -Hnoarcexlib -Hno_default_include -Hld_cycles=1 -Hnocopyr -c port.c -o port.o
```

The earlier review asked for a list of `-H` options that write no files. `ccac_flags` in [commands.py](test-tools/struct-layout-checker/utils/compiler/commands.py) strips `-Humake` and `-Hmake`, keeps `-Hnocopyr` and stops on every other `-H` option. The options above select the byte order, the small-data model, the default include paths and the libraries. None of them writes a file. Several change the preprocessing or the layout, so they must reach the compiler during replay.

**Fix.** Pass `-H` options through by default. Strip the ones that only request dependency output (`-Humake`, `-Hmake`, `-Hdepend=`, `-Hmakeof=`). Stop only on the ones known to write other files (`-Hkeepasm`, `-Hkeeptmp`, `-Hbatch=`). If a list of accepted options is kept, start it with the options above and let the user extend it (P8). Test with a complete command line of a real build. The stand-in driver of the sample shows how to do this without the licensed compiler.

#### C20: a binary search in the runtime's own lookup

```c
void *demo_resolve(NativeSymbol *natives, uint32_t count, const char *name)
{
    NativeSymbol key = { 0 };
    const NativeSymbol *found;

    key.symbol = name;
    found = bsearch(&key, natives, count, sizeof(NativeSymbol), demo_symbol_cmp);
    return found ? found->func_ptr : NULL;
}
```

`lookup_symbol` in WAMR's [wasm_native.c](core/iwasm/common/wasm_native.c) has this form. Since the fix for V15, a `NativeSymbol` pointer that reaches a function without a body makes the registrations incomplete (`symbolConsumers` in [native.cpp](test-tools/struct-layout-checker/utils/extractor/native.cpp), "unresolved symbol table consumer" in [bindings.py](test-tools/struct-layout-checker/utils/checks/bindings.py)). The `qsort` call in `register_natives` is exempted by name. The `bsearch` call is not. glibc defines `bsearch` inline when the build optimizes, so the call has a body in the tests of the branch. Without optimization, or with another C library, it has none.

The WAMR sources reproduce this without the sample. The Release configuration passes with 240 providers. The Debug configuration gives `PROVIDER_UNRESOLVED` at `wasm_native.c:191` and exit 2.

```sh
cmake -S product-mini/platforms/linux -B /tmp/iwasm-debug -DCMAKE_BUILD_TYPE=Debug \
  -DCMAKE_C_COMPILER=clang-18 -DCMAKE_EXPORT_COMPILE_COMMANDS=ON -DWAMR_BUILD_SIMD=0
python3 test-tools/struct-layout-checker/main.py lint --native-db /tmp/iwasm-debug
```

**Fix.** Treat `bsearch` as a reader of its array argument. Treat its result as another name for that array, so that a write through the result still makes the table dynamic. Add the Debug configuration of the Linux runner to the tests.

#### C21: a getter called through the module table outside the loop

```c
bool demo_has_native(const char *module, const char *name)
{
    NativeSymbol *natives;
    uint32_t count;

    for (uint32_t i = 0; i < MOD_NUM; i++) {
        if (strcmp(module, modules[i].name) != 0)
            continue;
        count = modules[i].get_natives(&natives);
        if (demo_native_listed(name, natives, count))
            return true;
    }
    return false;
}
```

The loop recognizer accepts `modules[i].get_natives(&natives)` inside the registration loop. In any other function the same call is an indirect call that receives a `NativeSymbol **`, and the checker reports "unresolved symbol table consumer <indirect>". The lookup of the evaluated project has this form. The earlier sample modeled that lookup with direct getter calls, so the fix for C12 was never tried on it.

**Fix.** Resolve a call through a field of a constant global array of rows to the functions in that column, as `readRows` does for the loop. When each of them is a resolved getter, treat the call like a direct getter call. The rule of C12 then applies to the function that reads the table.

#### C22: a break inside a statement macro

```c
#define DEMO_LOG_ERR(fmt, ...)          \
    do {                                \
        if (demo_log_level < 1) {       \
            break;                      \
        }                               \
        demo_log(fmt, __VA_ARGS__);     \
    } while (0)

if (!wasm_runtime_full_init(&init_args)) {
    DEMO_LOG_ERR("cannot start the runtime (%d)", 1);
    return false;
}
for (uint32_t i = 0; i < MOD_NUM; i++) {
    ...
}
```

`priorTransfer` in [native.cpp](test-tools/struct-layout-checker/utils/extractor/native.cpp) makes a registration conditional when any `break` or `continue` precedes it in the function. The `break` above leaves only the macro's own `do { } while (0)`. With a plain call in place of the macro the same function passes. The logging macro of the evaluated project expands to four such `break` statements per use.

**Fix.** Find the loop or `switch` that a `break` or `continue` belongs to. When that statement ends before the registration begins, ignore the jump.

#### C25: one unresolved registration makes every import unverified

```c
count = get_status_natives(&natives);
if (!wasm_runtime_register_natives("status", natives, count))
    return false;
count = get_port_natives(&natives);
if (count > demo_port_limit())
    count = demo_port_limit();
return wasm_runtime_register_natives("port", natives, count);
```

The count of the "port" registration is unknown, which is correct. A guest that imports only `status.demo_app_status_get` is then unverified as well. `_check_import` in [audit.py](test-tools/struct-layout-checker/utils/audit.py) returns `PROVIDER_UNRESOLVED` for every import when any registration is unresolved, before the wrapper and layout checks run. WAMR compares the module name first when it resolves an import, so a registration under the name "port" cannot provide a "status" import.

The second effect is the loss of measured results. In the second run of the evaluation the checker knows 54 providers and reports nothing about them. While any gap remains in a large code base, the user sees no layout difference at all.

**Fix.** Keep the module name of an unresolved registration when it is a constant. Set `provider_complete` to false only for imports of that module, or for all imports when the module name is unknown. For an import that stays incomplete, still compare it with the provider found in the known tables and report each difference as an unverified finding that names this provider, so that an incomplete run shows what it has measured.

### Results to correct

#### C24: bytes copied through a helper

```c
static int demo_copy_bytes(void *dst, uint32_t dst_size, const void *src, uint32_t n)
{
    char *to = (char *)dst;
    char *from = (char *)src;

    if (!to || !from || n > dst_size)
        return -1;
    memcpy(to, from, n);
    return 0;
}

int more_copy(wasm_exec_env_t exec_env, void *dst, const void *src, uint32_t size)
{
    if (!demo_buf_ok(exec_env, dst, size))
        return -1;
    return demo_copy_bytes(dst, size, src, size);
}
```

Since the fix for V12, a `memcpy` whose two arguments have other pointee types marks the source parameter as reinterpreted (`copyCalls` in [memory.cpp](test-tools/struct-layout-checker/utils/extractor/memory.cpp)). Here the parameter is `const void *` and the destination is a `char *`, so the types differ, although only bytes are copied. The import is `MEMORY_ROLE` unverified with "The wrapper or its helper reinterprets a typed native pointer".

WAMR's libc wrapper for `memcpy` copies through such a helper. A guest that imports `env.memcpy`, checked against the Release build of the Linux runner, was verified by the earlier version and gives exit 2 now.

**Fix.** A copy to or from a character pointer or a `void` pointer carries no layout. Mark a reinterpretation only when both pointee types are records or scalars wider than one byte, and they differ.

#### V19: a variadic function that uses the pointee

```c
int demo_device_control(int request, ...); /* like ioctl, not in the database */

int more_control(wasm_exec_env_t exec_env, void *arg, uint32_t size)
{
    const demo_setup_t *setup = arg;

    if (!arg || size != sizeof(*setup) || setup->id > 3)
        return -1;
    return demo_device_control(1, arg);
}
```

Since the fix for C14, an argument in the variadic part of any direct call counts as a use of the pointer value only (`variadicValue` in [memory.cpp](test-tools/struct-layout-checker/utils/extractor/memory.cpp)). That is right for a logging call. A function like `ioctl` receives the bytes and reads them with a layout of its own. The import is verified against `demo_setup_t`. Before the fix it was unverified.

The rule cannot simply be narrowed to functions with a printf `format` attribute. The logging macro of the evaluated project passes the pointer three times: to a variadic function with a literal format in a branch that is never taken, to an inline variadic function whose body only forwards its `va_list`, and to an empty function with the `format` attribute. `-DDEMO_LOG_DEFERRED` in the sample's [helper.c](samples/wasm-api-check-review/native/helper.c) models this macro. It is a control that must keep its result.

**Fix.** Count a variadic argument as a value use only when the call is recognizably a logging call. One of the following is enough: the callee has a printf `format` attribute, the format argument is a string literal whose conversion for this argument is `%p`, the callee's body is in the selection and only forwards its `va_list`, or the user names the callee with a new option. Every other variadic call is an unknown use, as before the fix.

#### V20: a typed parameter as the destination of a copy

```c
int more_pull(wasm_exec_env_t exec_env, demo_frame_info_t *out)
{
    svc_frame_v1_t frame = { 1, 2, 64 }; /* uint16_t frame, flags; uint32_t bytes */

    memcpy(out, &frame, sizeof(frame));
    return 0;
}
```

The fix for V12 looks at the second argument of `memcpy` only. When the parameter is the first argument, the import is still verified, although the wrapper writes another layout into the guest's record.

**Fix.** Apply the rule in both directions, with the exception of C24.

#### V21: a private copy with exchanged field names

```c
typedef struct { uint32_t frame; uint32_t bytes; } demo_frame_info_t; /* shared */
typedef struct { uint32_t bytes; uint32_t frame; } svc_swapped_t;     /* private copy */
```

Since the fix for V17, a field of a private copy whose name differs at the same offset and size gives `LAYOUT_PRIVATE_FIELD`, an unverified finding that a waiver can accept. That fits a renamed field. Here both names exist on both sides at exchanged offsets, which shows that the fields were reordered. The earlier version reported a mismatch.

**Fix.** Downgrade a name difference only when the native name does not occur among the guest's fields and the guest name does not occur among the native ones. Otherwise report the `LAYOUT_FIELD` mismatch.

#### V22: a private copy that stores an enum as int

```c
typedef struct { uint32_t id; demo_port_speed_t speed; } demo_port_cfg_t; /* shared */
typedef struct { uint32_t id; int speed; } svc_port_level_t;              /* private copy */
```

`compare_type` in [compare.py](test-tools/struct-layout-checker/utils/checks/compare.py) downgrades an enum against an integer only when width and signedness agree. Clang and GCC give an enum without negative enumerators an unsigned type, so `uint32_t` gives `LAYOUT_PRIVATE_TYPE` and `int` gives a `LAYOUT_TYPE` mismatch. `int` is the more common choice for such a field.

**Fix.** For an enum against an integer of the same width in a private copy, ignore the signedness when both types can represent every enumerator value.

#### V23: a member array copied into another element layout

```c
typedef struct { uint16_t reg; uint16_t value; } demo_op_t;      /* shared */
typedef struct { uint32_t count; demo_op_t ops[4]; } demo_seq_t; /* shared */
typedef struct { uint32_t reg; uint32_t value; } svc_op_t;       /* private */
typedef struct { uint32_t count; svc_op_t ops[4]; } svc_seq_t;   /* private */

int more_sequence(wasm_exec_env_t exec_env, void *seq, uint32_t size)
{
    const demo_seq_t *in = seq;
    svc_seq_t out = { 0 };

    if (!seq || size != sizeof(*in) || in->count > 4)
        return -1;
    out.count = in->count;
    memcpy(out.ops, in->ops, in->count * sizeof(out.ops[0]));
    return (int)out.ops[0].value;
}
```

The wrapper casts to the shared record and translates it into the service's own record. Scalar fields are assigned one by one, which the compiler checks. The array is copied as bytes into elements of another type. The import is verified, because the checker compares `demo_seq_t` on both sides and does not look at the copy. The fixes for V12 and V20 consider only a copy of the parameter itself.

**Fix.** Extend the copy rule to a member of the parameter's pointee. When `memcpy` copies between a member, or an array of members, and an object of another record type, compare the two element records like a private copy. Report a difference as a mismatch. The control of the sample, with equal element layouts, must stay verified.

### Further coverage

#### C23: a failed initialization check before the registrations

```c
bool demo_register_natives(void)
{
    if (!demo_board_init())
        return false;
    ...
}
```

An earlier exit is accepted when it tests a registration call or shares a proved failure label. Every other check makes the later registrations conditional, here with `PROVIDER_DYNAMIC` and no providers. The same holds for `rc = demo_board_start(); if (rc != 0) return rc;`. V11 needed the strict rule for an exit that reports success. An exit that reports failure follows the assumption that the checker already makes for a failed registration: a setup function that fails leaves no registration state in use.

**Fix.** Accept an earlier exit, whatever call it tests, when it reports failure: `return false`, a negative constant, the nonzero status that the condition has just tested, or a jump to a label that leads to one of these. Keep the current rule for every other exit.

#### C26: a copy through a local record

```c
int more_load(wasm_exec_env_t exec_env, const void *in, uint32_t size)
{
    demo_frame_info_t frame;

    if (size != sizeof(frame) || !demo_buf_ok(exec_env, in, size))
        return -1;
    memcpy(&frame, in, sizeof(frame));
    return (int)frame.bytes;
}
```

Copying a guest buffer into a local record is the usual way to read it on a target with alignment constraints. It is also the natural remedy for an alignment mismatch that the checker reports. The checker gives `MEMORY_ROLE` unverified for it, whether the local record has the guest's layout or another one. The opposite direction, `memcpy(out, &frame, sizeof(frame))` into an erased output, gives the same result.

**Fix.** When one argument of `memcpy` is an erased parameter and the other is the address of a record object, use the type of that object as the observed type of the parameter, like a record cast. Compare it with the guest type. The sample expects "verified" for `more_load` and a mismatch for `more_fill`, which copies a record with another layout.

#### C27: further shapes

The first four have scenarios. The others were tried with scratch files.

| Shape | Result | Proposed rule |
| --- | --- | --- |
| A lookup names the row first: `const NativeSymbol *row = &list[i];`. | `TABLE_DYNAMIC` | Follow a local pointer to const that is initialized from the parameter and never assigned. |
| A lookup walks the table with its parameter: `for (; count; count--, list++)`. | `TABLE_DYNAMIC` | Incrementing the parameter changes the local pointer, not the table. |
| A trace line through a statement macro precedes the getter call in the loop. | `PROVIDER_DYNAMIC` | Apply the rule of C22. A `do { } while (0)` always runs once. |
| The loop skips an empty table: `if (!count) continue;`. | `PROVIDER_DYNAMIC` | Treat it like the `count &&` guard. |
| A helper in the same file fills in the `RuntimeInitArgs` before `wasm_runtime_full_init`. | `PROVIDER_DYNAMIC` | The initializer registers nothing when no code in the selection assigns its three registration fields. |
| The `RuntimeInitArgs` object has static storage. | `PROVIDER_DYNAMIC` | The same rule. |
| A guard against repeated setup returns early: `if (registered) return true;`. | `PROVIDER_DYNAMIC` | Accept a flag that is set only after the test in the same function. |
| The only cast goes through an integer type: `(const svc_job_t *)(uintptr_t)job_bytes`. | `MEMORY_ROLE` unverified | Follow the conversion back to a pointer as a cast of the parameter. |

#### P8: forwarded options outside the built-in lists

`-Wp,-MD,deps.d` gives `INPUT` and exit 2, as do `-Wp,-MMD,deps.d`, `-Wa,-I.`, `-Wa,--defsym,DEMO=1`, `-Wa,-mrelax-relocations=no` and `-Wa,--gdwarf-5`. `_assembler_flags` accepts seven switches and `_preprocessor_flags` accepts `-D`, `-U` and `-I`. Builds in the style of Kbuild request dependency files with `-Wp,-MD,file`. As with P7, every option outside a list ends the run without a result, and the user cannot extend a list.

**Fix.** Strip `-Wp,-MD,file` and `-Wp,-MMD,file` like the plain dependency options. Add two options, for example `--replay-drop OPTION` and `--replay-keep OPTION`, that take precedence over the built-in lists, and name them in the `INPUT` message.

### Before product use

1. Fix P7, C20, C21 and C22. Then repeat the evaluation on the product build with the compiler release that the build uses. The evaluation here used an older release of the vendor compiler.
2. Make the tests of the branch see these cases. Use a complete `ccac` command line with the stand-in driver, the Debug configuration of the Linux runner and the combined scenario of the sample. Add `--followup` to the integration test of the sample.
3. Fix C25. A large code base will always contain some registration that the checker cannot resolve, and the checker should then report what it knows.
4. Add the two replay options of P8. A list of accepted compiler options cannot be complete, and every miss is a full stop.
5. Restore the three changed results (C24, V19 and V21) and close V20, V22 and V23.
6. The project then has to fix the differences that the checker reports and to waive the reviewed unverified findings. Only after that can exit 2 gate the build. Exit 1 can gate it as soon as the real differences are fixed.

### How the fixes were checked

- Environment: x86-64 Linux, LLVM 18 for the extractor, wasi-sdk with Clang 21, host Clang 18 and GCC 13, and a licensed MetaWare `ccac`.
- `python3 -m pytest -q tests` gives 1,241 passed and 1 skipped in about four minutes. The skipped test needs an Arm cross compiler.
- The default run of the sample prints 34 `FIXED` and 10 `OK` lines with Clang 18 and `ccac`. The follow-up run prints 21 `REPRODUCED` and 13 `OK` lines with Clang 18, with GCC and with the licensed `ccac` in place of the stand-in driver.
- With the scratch patches for P7, C20, C21 and C22, the follow-up run prints `FIXED` for the six scenarios of these items and no `CHANGED` line, and the default run still prints `FIXED` for every item. The patches are not part of this branch.
- The integration test of the sample still passes with the added files.
- Cases that gave correct results: a table entry written through `natives + 0`, a struct member, `memcpy`, a helper in another file, a `void *` name and a struct assignment; a count that refers to itself; a registering function that is called under a condition; two entry points that register the same name; a lookup in another file, a lookup that returns a field and a lookup with other parameter order; a loop bound written with `sizeof`; a private enum with exchanged values; a private copy with one more field; a cast to two record types.

## Fixes following the review

This summary records the first five fix commits through `f5486b1c6`. The [follow-up fixes](#follow-up-fixes) refine their copy, logging and incomplete-provider rules.

The [review sample](samples/wasm-api-check-review/README.md) reproduced all 32 host scenarios and passed all 10 controls before the fixes. With the fixes, Clang 18, Clang 21 and GCC produced 32 `FIXED` and 10 `OK` lines each, including the 32-bit alignment scenario. The [historical review](#review-of-the-squashed-branch) below preserves the original findings and measurements.

| Items | Rule after the fixes |
| --- | --- |
| C12, C13, C18 | Preserve selected const table readers, walk large failure macros with an explicit stack, accept immutable local row pointers and harmless trace statements before a getter. Unsupported loops identify the rejected statement when available. |
| C14–C16, V12, V13 | Pointer-value logging preserves pointee evidence. Braced initializers, a unique local assignment and recognized clearing calls preserve typed uses. Byte copies expose incompatible typed accesses. Inferred wrapper casts are checked against a helper's own definition. A unique record cast still permits an independent measured mismatch. |
| V7–V11, V15 | Track mutable escapes by pointer type, reject ambiguous operands and unknown counts, and account for earlier successful returns and jumps. Unknown wrapped registration functions leave discovery incomplete. A later assignment may reuse a local table pointer when each call has one unambiguous reaching value. |
| V14, V16–V18 | Distinguish anonymous records by their enclosing declaration. Compare root alignment in the guest-to-native direction. Keep the listed private-copy differences and unproved embedded address conversions unverified. |
| C17, C19 | Accept harmless failure logging and cleanup, bare-count guards, unconditional first operands of logical and conditional expressions and `do ... while (0)` macros. A constant status result is ignored only when a getter supplies a count output. |
| P5, P6 | Remove known dependency, trace and profiling outputs. Expand supported preprocessor forwarding. Drop reviewed assembler-only switches and reject unknown switches or output-producing variants. |
| Other observations | Report per-import provider completeness, defer provider-specific verdicts when registrations are incomplete, name bypassing guest calls and lost pointer evidence, preserve measurement payloads under release flags and suggest `int32_t` for a Boolean wrapper result against Wasm `i32`. |

The [integration tests](test-tools/struct-layout-checker/tests/integration/test_review_sample.py) also combine the lookup, a 256-term logging macro and the pointer-printing helper. They require all 17 providers, an alignment mismatch for `port_enqueue`, a verified `port_apply_ops` and unchanged build files. The tests use Clang, GCC and a Clang-based ILP32 driver for the vendor replay path. The [Linux tests](test-tools/struct-layout-checker/tests/integration/test_linux.py) also cover a single WASI threads provider whose registration shares a cleanup label with its initialization check. The original embedded build and the two additional scenarios requiring licensed `ccac` remain separate validation steps. See the [evidence reference](test-tools/struct-layout-checker/doc/evidence.md) for limits and waiver codes.

## Review of the squashed branch

This historical review describes `f510a3d56` before the fixes summarized above. All measurements, current-result descriptions and baseline test totals in this section refer to that commit.

This section reviews commit `f510a3d56` on `dev/wamr-api-checker`, 12 commits on top of upstream `e14f74585`. It follows the earlier review of this work, whose items were V1–V6, P1–P4 and C1–C11. New items continue that numbering. V items are wrong verdicts, C items are coverage gaps and P items concern the replay of build commands. Every example uses invented names. The [review sample](samples/wasm-api-check-review/README.md) contains the same code and reproduces each item.

The checker is a build-time static analysis tool. It compares the C declarations and the compiler layouts that a guest module and its host use for the same imported functions. Every item below is about the accuracy or the coverage of that comparison on ordinary C code: the checker reports a match that it has not established, reports a difference that does not exist, or compares nothing where it could. The review does not analyze runtime behavior, and the sample runs no application code.

[Verdict](#verdict) · [Terms](#terms) · [Earlier items](#status-of-the-earlier-items) · [Project evaluation](#evaluation-on-an-embedded-project) · [New items](#new-items) · [Wrong verdicts](#wrong-verdicts) · [Coverage gaps](#coverage-gaps) · [Command replay](#command-replay) · [Other observations](#other-observations) · [How this review was checked](#how-this-review-was-checked)

### Verdict

The design is sound and the code is well organized. All 21 earlier items are fixed for the examples that the earlier review gave. The test suite passes. The branch is still not ready to gate a product build, for three reasons.

1. **The checker verifies nothing on the evaluated project.** With unchanged sources and release commands, `lint` now finds 0 providers and `check` verifies 0 of 287 imports. Two patterns in the registration code cause this (C12 and C13). The earlier review reported one of them as C1. The fix handles the short example from that review, but the real logging macro is much larger.
2. **A real layout difference is not reported.** A helper that prints its pointer argument in an error message makes its callers unverified (C14). On the project the checker therefore does not report an alignment difference in a record that six apps pass.
3. **Some verdicts are wrong.** Eight shapes give "verified" although the import may be bound to another wrapper, or the wrapper may use another layout (V7–V14). One gives a mismatch where the evidence is incomplete (V15). Three groups report a mismatch for code that is correct (V16–V18).

The fixes were tested against the earlier examples only. A near variant of the same pattern often still fails, so each fix below names the general rule and not one more accepted shape. Recommended order of work:

1. C12, C13, C14 and C15. With a scratch patch for these four, the checker resolves all 160 providers of the unchanged project and verifies 246 of 287 imports.
2. V7–V11 and V15, which concern the wrapper that an import is bound to.
3. V12–V14, which concern the layout that a wrapper uses.
4. V16–V18, then C16–C19, P5 and P6.

### Terms

The finding codes are the checker's own names.

| Term | Meaning |
| --- | --- |
| Import | A function that a guest module declares and the host implements. |
| Provider | A row of a `NativeSymbol` table that registers a native function for an import. |
| Wrapper | The native C function of a provider. |
| Facade | A typed inline function in the guest SDK that calls the integer-typed import. |
| Private copy | A second definition of a shared record that the native side keeps in its own header. |
| Verified, mismatch, unverified | The results for an import: both sides agree, they differ, or the checker could not compare them. |
| `TABLE_DYNAMIC` | The checker assumes that the code changes a registration table, so it does not use the rows. |
| `PROVIDER_DYNAMIC` | The checker cannot determine at build time what a registration call registers. |
| `PROVIDER_UNRESOLVED` | A registration could not be resolved, so the provider of an import is unknown. |
| `MISSING_PROVIDER` | No registered function matches an import. |
| `NO_COVERAGE` | Nothing could be checked, for example because no provider was found. |
| `MEMORY_ROLE` | The checker could not determine which C type a pointer parameter refers to, or the two sides use different kinds of pointee. |
| `LAYOUT_*`, `CHAR_SIGNEDNESS` | The two compilers lay out a record differently, or one of its fields could not be compared. |
| `WRAPPER_NARROW` | A wrapper declares an integer parameter narrower than 32 bits. |
| `PRIVATE_RECORD_COPY` | A warning that a wrapper uses a private copy. |
| `INPUT` | The checker could not use one of its inputs, such as a compile command. |

### Status of the earlier items

| Items | Status | How it was checked |
| --- | --- | --- |
| V1–V5, P1–P3, C1–C8 | Fixed for the earlier examples. | The earlier review sample prints 18 `FIXED` and 7 `OK` lines, including the `ccac` scenario. The earlier findings sample passes 14 of 14 scenarios. |
| V6, P4, C9–C11 | Fixed. | These had no scenario. The changes and their tests were read. |
| C1 | Fixed for a short macro. Not fixed for a macro of realistic size. | See C13. |
| V1 | Fixed for an indexed write. Not fixed for a write through an entry pointer. | See V7. |
| V3 | Fixed for a direct call to an unknown helper. Not fixed for a wrapped call. | See V15. |
| C2 | Fixed for an initializer and a call argument. Not fixed for a later assignment. | See C16. |

The branch deleted both earlier samples. The new review sample replaces them.

### Evaluation on an embedded project

The checker ran on the build of an embedded product that hosts WAMR on an RTOS. The native side is built with MetaWare `ccac` for a little-endian ILP32 ARC target, with `-Werror`, `-std=c17` and `-Hnocopyr`. Its compilation database was written on Windows and needs two path mappings. The selected native target has 54 C units. The guest side has 19 apps built with wasi-sdk, with 287 linked imports in total. The registration code calls a getter per module in a loop over a constant table and logs failures through the RTOS logging macro. Neither tree was modified, and the runs left no files in them.

| Run | Providers | Verified | Mismatch | Unverified | Exit | Time | Peak RSS |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `lint`, unchanged sources | 0 | | | | 2 | 1:16 | 653 MB |
| `check`, unchanged sources | 0 | 0 | 0 | 287 | 2 | 1:21 | 653 MB |
| `check`, two source workarounds for C12 and C13 | 160 | 238 | 6 | 43 | 1 | 2:03 | 633 MB |
| `check`, unchanged sources, scratch fixes for C12–C15 | 160 | 246 | 12 | 29 | 1 | 2:10 | 651 MB |
| The same with one waiver | 160 | 246 | 12 | 10 and 19 waived | 1 | 2:10 | |

The earlier review found 54 providers with `lint` on the same sources. The last commit before the squash also finds 0, so the squash did not cause this. The tables became dynamic during the fixes that followed the earlier review (C12), and the loop is not recognized with the real macro (C13).

The results of the fourth run are the ones a user should get. They are useful.

| Imports | Result | Assessment |
| ---: | --- | --- |
| 6 | `LAYOUT_ALIGNMENT` mismatch, guest 1 and native 4. | A real difference. The guest record is packed, and the wrapper uses an unpacked private copy, so the two compilers assume different alignments for the same record. Not reported at the reviewed commit because of C14. |
| 5 | `CHAR_SIGNEDNESS` mismatch. | A real difference. A shared record has a `char` array, and the native compiler's `char` is unsigned. It does not matter for text. The message recommends `uint8_t` or matching flags. |
| 1 | `MISSING_PROVIDER`. | A real difference. One app imports a function that no table registers. |
| 19 | `LAYOUT_POINTER` unverified. | Correct. A message record carries a guest pointer that the native side forwards unchanged. One waiver accepts all 19. |
| 8 | `WRAPPER_NARROW` unverified. | Correct. The interface uses integer parameters narrower than 32 bits. The checker supports this on Linux x86-64 only. |
| 1 | `MEMORY_ROLE` unverified: the import is called without its typed facade. | Correct. One app declares the import a second time and calls that declaration with a `void *`. The finding does not say where. See [diagnostics](#other-observations). |
| 1 | `MEMORY_ROLE` unverified: the pointee has no C type. | Correct. Both sides use `void *` for two coordinate arrays. |

Compared with the earlier review, the following shapes now verify on the project: a record with an anonymous union, enums in a private copy whose enumerators differ in prefix only, and a wrapper that ignores its pointer.

### New items

| ID | Summary | Effect | Scenario |
| --- | --- | --- | --- |
| [V7](#v7-a-table-entry-replaced-through-another-pointer) | Table entry replaced through another pointer. | Verified against the wrong wrapper. | `entry` |
| [V8](#v8-a-count-changed-by-a-compound-assignment) | Count changed by `count -= 1`. | Verified against the wrong wrapper. | `count` |
| [V9](#v9-and-v10-operands-that-depend-on-a-condition-or-another-function) | Conditional getter call with two outputs. | Verified against one of two tables. | `select` |
| [V10](#v9-and-v10-operands-that-depend-on-a-condition-or-another-function) | Table and count in file-scope variables. | Verified against one of two tables. | `global` |
| [V11](#v11-an-early-return-between-two-registrations) | Early return between two registrations. | Verified against one of two tables. | `early` |
| [V12](#v12-a-typed-parameter-copied-into-another-layout) | Typed parameter copied into another layout. | Verified. | `direct` |
| [V13](#v13-a-typed-helper-built-with-another-definition) | Typed helper built with another definition. | Verified. | `direct` |
| [V14](#v14-two-records-with-the-same-location-and-name) | Two unnamed records at the same source location. | Verified with the wrong measurement. | `direct` |
| [V15](#v15-a-wrapped-call-to-an-unknown-registration-function) | Wrapped call to an unknown registration function. | Mismatch in place of incomplete. | `wrapped` |
| [V16](#v16-a-lower-native-alignment) | Native alignment lower than the guest's. | False mismatch. | `direct`, `m32`, `ccac` |
| [V17](#v17-a-private-copy-with-the-same-bytes) | Private copy that differs in names or enum form only. | False mismatch. | `direct` |
| [V18](#v18-an-embedded-offset-translated-by-a-helper) | Embedded offset translated by a helper. | False mismatch. | `direct` |
| [C12](#c12-a-table-read-by-a-lookup-function) | Table read by a lookup function. | No providers on the project. | `lookup` |
| [C13](#c13-a-depth-limit-in-the-failure-branch) | Depth limit in the failure branch of a loop. | No providers on the project. | `loop-macro` |
| [C14](#c14-a-helper-that-prints-its-pointer-argument) | Helper that prints its pointer argument. | Unverified. A real difference is not reported. | `direct` |
| [C15](#c15-fields-read-in-a-braced-initializer) | Fields read in a braced initializer. | Unverified. | `direct` |
| [C16](#c16-a-late-assignment-and-a-clearing-call) | Late assignment, `memset` on the typed pointer. | Unverified. | `direct` |
| [C17](#c17-shapes-around-a-direct-registration) | Helper and guard shapes around a registration. | No or fewer providers. | `helper`, `guard-*` |
| [C18](#c18-loop-shapes) | Loop that names the row or logs first. | No providers. | `loop-row`, `loop-trace` |
| [C19](#c19-getter-and-pointer-shapes) | Status-returning getter, reused local pointer. | Unverified. | `getter`, `reuse` |
| [P5](#p5-dependency-options-that-write-files) | Dependency options that write files during replay. | Files left in the build directory. | `user-deps`, `ccac-umake` |
| [P6](#p6-an-assembler-option-stops-the-run) | `-Wa,` option. | Input error. | `as-option` |

### Wrong verdicts

In V7–V11 the checker picks one wrapper for an import although the code can register another one. In each example the other wrapper, `port_get_name_v2`, fills in a record with another layout, so with the wrong wrapper the checker does not report a real layout difference.

#### V7: a table entry replaced through another pointer

```c
NativeSymbol *natives;
uint32_t count = get_port_natives(&natives);
NativeSymbol *entry = &natives[0]; /* demo_app_port_get_name */

entry->func_ptr = (void *)port_get_name_v2;
wasm_runtime_register_natives("port", natives, count);
```

The import is verified against the original wrapper. The indexed form `natives[0].func_ptr = ...` is detected. The extractor follows a fixed list of alias shapes (`rememberAlias`, `getterName` and `tableName` in [native.cpp](test-tools/struct-layout-checker/utils/extractor/native.cpp)). It does not follow `&natives[0]`, `natives + 1`, a pointer stored in a struct member or a global, and a getter called through a function pointer. The same limit applies to `RuntimeInitArgs`: a helper that receives a pointer to one of its members, or a later function that changes a file-scope initializer, is not seen.

**Fix.** Replace the list of shapes with a rule based on types. In every function of the selection, find each expression of type `NativeSymbol *` or `NativeSymbol **` that is not a direct operand of a recognized registration. If it is stored, written through, or passed to a parameter that is not a pointer to const, mark every table that the function can name as dynamic. Do the same for `RuntimeInitArgs`. This is coarser than alias tracking, but it cannot miss a shape. C12 gives the matching rule for reads.

#### V8: a count changed by a compound assignment

```c
static NativeSymbol override_natives[] = {
    { "demo_app_port_reset", port_reset, "()i", NULL },
    { "demo_app_port_get_name", port_get_name_v2, "(*)i", NULL },
    { NULL, NULL, NULL, NULL }, /* terminator */
};

count = sizeof(override_natives) / sizeof(override_natives[0]);
count -= 1; /* without the terminator */
wasm_runtime_register_natives("port", override_natives, count);
```

`VisitBinaryOperator` records the right-hand side of any assignment operator as the new value, so `count` becomes 1. The checker then sees only the first row and verifies `demo_app_port_get_name` against an earlier table. With the count written as one expression the checker reports the mismatch.

**Fix.** Only a plain `=` may define a count. A compound assignment, `++` or `--` on a count variable makes the count unknown.

#### V9 and V10: operands that depend on a condition or another function

```c
get_legacy_name(&natives, &count);
if (!demo_legacy_board())
    get_current_name(&natives, &count);
wasm_runtime_register_natives("port", natives, count);
```

```c
static NativeSymbol *port_table = port_natives_v2;
static uint32_t port_count = 1;

void demo_select_current_port(void) /* only some boards call this */
{
    port_count = get_port_natives(&port_table);
}

bool demo_register_natives(void)
{
    return wasm_runtime_register_natives("port", port_table, port_count);
}
```

Both are verified against the current table. In V9 the call that sets both outputs is recorded in `getterAliases` and `countGetterAliases` without the guard test that single-output getters get. In V10 the assignment in another function is taken as certain. An `extern` variable assigned in another file behaves the same way.

**Fix.** A table or count operand must be a constant, a named table, or a local variable with exactly one assignment that dominates the registration. Everything else gives `PROVIDER_DYNAMIC`.

#### V11: an early return between two registrations

```c
if (!wasm_runtime_register_natives("port", port_natives_v2, 1))
    return false;
if (demo_legacy_board())
    return true;
count = get_port_natives(&natives);
return wasm_runtime_register_natives("port", natives, count);
```

The second registration takes precedence in the lookup, so the import is verified against it. On a legacy board it never runs. `executionGuards` inspects the ancestors of the call only. A `goto` that skips or reorders registrations has the same effect.

**Fix.** A registration is unconditional only if no `return`, `goto`, `break` or `continue` precedes it in the function, other than in the failure branch of an earlier registration. Otherwise mark it conditional, which already gives `PROVIDER_DYNAMIC`.

#### V12: a typed parameter copied into another layout

```c
int port_push(wasm_exec_env_t exec_env, const demo_frame_info_t *info)
{
    svc_frame_v1_t frame; /* uint16_t frame, flags; uint32_t bytes */

    memcpy(&frame, info, sizeof(frame));
    return frame.flags;
}
```

The guest record has two `uint32_t` fields. The declared parameter type matches the guest, so the import is verified. The copy is not modeled.

**Fix.** Treat `memcpy`, `memmove` and their builtin forms as an access to the source with the pointee type of the destination. If the two record types differ, report `MEMORY_ROLE` as for any other conflicting access.

#### V13: a typed helper built with another definition

```c
/* port.c */
int port_report(wasm_exec_env_t exec_env, void *report, uint32_t size)
{
    if (!report || size != sizeof(demo_report_t))
        return -1;
    return svc_report((const demo_report_t *)report);
}

/* svc_wide.c, built with DEMO_WIDE_COUNTERS: the record has one more field */
int svc_report(const demo_report_t *report)
{
    return (int)report->bytes;
}
```

The checker compares definitions across files when the wrapper's parameter has a declared record type. Here the parameter is `void *`, and `_helper_reinterprets` in [bindings.py](test-tools/struct-layout-checker/utils/checks/bindings.py) uses the declared pointee and skips the comparison. The two files disagree on the size of the record, and the checker does not report it.

**Fix.** Use the inferred cast type when the declared pointee is `void`. Compare the measured layout of the helper's parameter in its own file with the wrapper's.

#### V14: two records with the same location and name

```c
/* port_item.h, included twice with other definitions of the two macros */
typedef struct {
    struct {
        uint64_t stamp;
        DEMO_ITEM_TYPE value; /* uint32_t, then long */
    } item;
    uint32_t count;
} DEMO_ITEM_NAME;
```

`recordId` in [records.cpp](test-tools/struct-layout-checker/utils/extractor/records.cpp) identifies a record by its location and name. The unnamed inner record of both expansions gets the same ID, so the measurement of the first is used for the second. `long` has 4 bytes in the guest and 8 on an LP64 host. The checker verifies `demo_app_port_read_total`.

**Fix.** Add the path from the enclosing named record or typedef to the ID of an unnamed record. If two different declarations still get the same ID, report the record as unmeasured.

#### V15: a wrapped call to an unknown registration function

```c
bool sdk_register_module(const char *name, NativeSymbol *natives, uint32_t count);

static bool add_port(NativeSymbol *natives, uint32_t count)
{
    return sdk_register_module("port", natives, count);
}
```

The guest import is reported as `MISSING_PROVIDER` with exit 1. A direct call to the unknown function gives `PROVIDER_UNRESOLVED` with exit 2, which is correct. `_registrations` reports the unresolved call only when the call itself carries a named table or a getter result. Inside the wrapper the arguments are parameters.

**Fix.** Apply the rule from V7. A `NativeSymbol *` that reaches a function without a body in the selection makes the registrations incomplete, whatever the argument is.

#### V16: a lower native alignment

```c
#pragma pack(push, 1)
typedef struct {
    uint32_t frame;
    uint32_t bytes;
} svc_frame_t; /* private copy of an unpacked shared record */
#pragma pack(pop)

int port_get_time(wasm_exec_env_t exec_env, uint64_t *out);
```

Both give a `LAYOUT_ALIGNMENT` mismatch. The size and all offsets agree. A guest object always has the larger guest alignment, which also satisfies the smaller native one. The second case affects every `uint64_t`, `int64_t` and `double` pointee on native targets that align them to 4, including x86-32 and ARC with `ccac`. It will be common on embedded targets.

**Fix.** Report an alignment mismatch for the root pointee only when the native alignment is larger than the guest's. Keep comparing offsets and sizes as now, since they cover the effect of alignment on nested fields.

#### V17: a private copy with the same bytes

```c
typedef enum { SVC_PORT_SLOW = 0, SVC_PORT_FAST = 1, SVC_PORT_SPEED_COUNT } svc_port_speed_t;
typedef struct { uint32_t id; svc_port_speed_t speed; } svc_port_cfg_t;  /* LAYOUT_ENUM */
typedef struct { uint32_t id; uint32_t speed; } svc_port_mode_t;         /* LAYOUT_TYPE */
typedef struct { uint32_t first; uint32_t length; } svc_window_t;        /* LAYOUT_FIELD */
```

The shared record has `demo_port_speed_t speed` with two enumerators, and the shared frame record has fields named `frame` and `bytes`. Each private copy has the same bytes, and each is a mismatch that a waiver cannot accept. The checker cannot know whether a renamed field has the same meaning, so "verified" would be wrong too.

**Fix.** When the native record is a private copy, downgrade three differences to unverified findings with their own codes: an enumerator without a partner whose paired enumerators agree, an enum against an integer of the same width and signedness, and fields that differ in name only. Keep them as mismatches when both sides include the same definition.

#### V18: an embedded offset translated by a helper

```c
typedef struct { uint32_t len; uint8_t *data; } demo_msg_t; /* guest */
typedef struct { uint32_t len; uint32_t data; } svc_msg_t;  /* native */

int port_send(wasm_exec_env_t exec_env, const svc_msg_t *msg)
{
    return svc_send(wasm_runtime_get_module_inst(exec_env), msg);
}
```

`svc_send` calls `wasm_runtime_addr_app_to_native(inst, msg->data)`. When the wrapper makes that call itself the import is verified. Through the helper, or when the field is stored or indexed first, `compare_type` reports `LAYOUT_TYPE` because one side is a pointer and the other an integer.

**Fix.** A guest pointer against a native unsigned 32-bit field with the same offset is a representation match. Without an observed conversion report `LAYOUT_POINTER` as unverified, as for a native pointer field.

### Coverage gaps

#### C12: a table read by a lookup function

```c
static bool demo_native_listed(const char *name, const NativeSymbol *list, uint32_t count)
{
    for (uint32_t i = 0; i < count; i++) {
        if (strcmp(list[i].symbol, name) == 0)
            return true;
    }
    return false;
}

bool demo_has_native(const char *name)
{
    NativeSymbol *natives;
    uint32_t count = get_status_natives(&natives);

    return demo_native_listed(name, natives, count);
}
```

A host can use such a function to find out whether a name is one of its native functions. The checker takes any function with a string, a table and a count as a candidate registration, and any call that mentions a getter's result marks the getter as modified (`VisitCallExpr` and `markModified`). `mark_dynamic` in `_registrations` then reports `TABLE_DYNAMIC` for the tables and drops all their rows. On the project this drops WAMR's own libc-builtin table, so no app can be checked. Reordering the parameters does not help.

**Fix.** This is the read side of the rule in V7. A table passed to a parameter of type pointer to const `NativeSymbol` stays static when the callee's body is in the selection and neither casts the qualifier away nor passes the pointer on. Passing fields of a row by value, as in `strcmp(list[i].symbol, name)`, is a read.

#### C13: a depth limit in the failure branch

```c
#define DEMO_LOG_ERR(fmt, ...)                         \
    do {                                               \
        _Bool no_pointer = DEMO_P_COUNT(fmt) == 0;     \
        if (demo_log_level >= 1 && no_pointer)         \
            demo_log(fmt, __VA_ARGS__);                \
    } while (0)

if (count && !wasm_runtime_register_natives(name, natives, count)) {
    DEMO_LOG_ERR("cannot register %s", name);
    goto fail;
}
```

`DEMO_P_COUNT` adds one term per character position of the format string, 128 in the sample. An RTOS logging macro does this to reject `%p` with a string argument. On the project one such statement expands to about 61,000 characters with a chain of 254 additions. `FailurePath::harmless` in [registration_loop.cpp](test-tools/struct-layout-checker/utils/extractor/registration_loop.cpp) returns false at a depth above 80, and a chain of additions is a left-deep tree. The loop is then not recognized and all registrations are lost.

**Fix.** Walk the statement with an explicit stack and no depth limit. The statement is finite, and the test looks for a small set of node kinds only. Check the other fixed limits as well: `referencesUnstable` and `executionGuards` stop at a fixed depth and then treat the code as recognized. When a limit is reached, the result must be "not recognized".

#### C14: a helper that prints its pointer argument

```c
bool demo_buf_ok(wasm_exec_env_t exec_env, const void *ptr, uint32_t size)
{
    if (!ptr || !wasm_runtime_validate_native_addr(
                    wasm_runtime_get_module_inst(exec_env), (void *)ptr, size)) {
        demo_log("invalid buffer %p of %u bytes", ptr, size);
        return false;
    }
    return true;
}

int port_enqueue(wasm_exec_env_t exec_env, uint8_t *job_bytes)
{
    const svc_job_t *job = (const svc_job_t *)job_bytes;

    if (!demo_buf_ok(exec_env, job_bytes, sizeof(*job)))
        return -1;
    return svc_enqueue(job);
}
```

`emitPointerRoles` in [memory.cpp](test-tools/struct-layout-checker/utils/extractor/memory.cpp) sets `pointee_uses` for the helper's parameter because one reference to it is neither an argument of the checking call nor a null test. `_helper_memory` then turns the cast in every caller into `unresolved_cast`, and `check_memory` skips the comparison. In the sample the guest record is packed and `svc_job_t` is not. Without the `%p` argument the checker reports the alignment difference. With it the import is only unverified, like every other caller of the helper. The finding does not name the helper or the reference.

**Fix.** Passing a pointer to a variadic parameter, or converting it to an integer for printing, is not a use of the pointee. Independently, when a wrapper has exactly one record cast, compare that record even if the role stays unresolved, and report a difference as a mismatch. A difference that the checker can measure must be reported even when other evidence is incomplete.

#### C15: fields read in a braced initializer

```c
const demo_setup_t *in = cfg;
svc_setup_t out = { 0 };

out.ae = (svc_ae_t){ .exposure = in->ae.exposure, .gain = in->ae.gain };
```

Clang keeps a syntactic and a semantic form of an initializer list, so `getParents()` returns two parents for the expressions inside. `retainedUse` and `typedUse` give up when an expression has more than one parent. The same fields read in two assignments verify.

**Fix.** When all parents are forms of the same `InitListExpr`, continue with one of them.

#### C16: a late assignment and a clearing call

```c
demo_stats_t *out;

if (!buf || size != sizeof(*out))
    return -1;
out = buf;
```

```c
demo_stats_t *out = buf;

memset(out, 0, sizeof(*out));
out->frames = 1;
```

Both are unverified. `retainedUse` accepts a conversion in an initializer but not in an assignment, and it treats passing the typed pointer to a `void *` parameter as a loss of type.

**Fix.** Accept one assignment to a local that has no other assignment. Model `memset` as a byte write that keeps the role. V12 covers `memcpy`.

#### C17: shapes around a direct registration

```c
static bool register_module(const char *name, NativeSymbol *natives, uint32_t count)
{
    if (!wasm_runtime_register_natives(name, natives, count)) {
        demo_log("cannot register %s", name);
        return false;
    }
    return true;
}
```

```c
if (count && !wasm_runtime_register_natives("port", natives, count))
    return false;
```

```c
return wasm_runtime_register_natives("status", natives, count) ? 0 : -1;
```

The sample has a fourth form with the call inside a `do { ... } while (0)` macro. `forwardsRegistration` requires a helper whose body is one statement. `positiveCountGuard` accepts `count > 0` and `count != 0` but not `count`. `executionGuards` treats a conditional operator and a `do` statement as conditions, although the first operand of `? :` and the body of `do` always run.

**Fix.** Accept a forwarding helper whose parameters reach the registration unchanged and whose other statements pass the failure-branch test of C13. Accept `count` and `count && ...` as count guards. Do not treat the condition operand of `? :`, the body of `do ... while`, or the left operand of `&&` and `||` as conditional.

#### C18: loop shapes

```c
for (uint32_t i = 0; i < MOD_NUM; i++) {
    const struct demo_module *module = &modules[i];

    demo_log("registering %s", module->name);
    count = module->get_natives(&natives);
    ...
}
```

The loop recognizer requires `modules[i]` in each operand (`Operands::collect` and `column`), and it rejects a statement before the getter call. Further shapes that fail: a row whose getter may be NULL and is skipped, a loop that ends at a sentinel row, a `while` loop, a result stored in a local before the test and a registration in an `else` branch.

**Fix.** Resolve a local pointer or reference to the row when it is initialized from `&table[i]` or `table[i]` and never assigned. Apply the failure-branch test to statements before the call. The other shapes can remain unsupported if the finding names the first statement that was rejected.

#### C19: getter and pointer shapes

```c
static int get_name_natives(NativeSymbol **natives, uint32_t *count)
{
    *natives = name_natives;
    *count = sizeof(name_natives) / sizeof(name_natives[0]);
    return 0;
}
```

```c
NativeSymbol *natives = name_natives;

if (!wasm_runtime_register_natives("port", natives, 1))
    return false;
natives = state_natives;
return wasm_runtime_register_natives("status", natives, 1);
```

`getterBodySafe` takes an integer result as the count, which conflicts with the count parameter. `markModified` takes the second assignment to the pointer variable as a change of the first table.

**Fix.** When a getter has a count output parameter, ignore a constant integer result. Assigning a pointer variable changes the variable, not the table. Use the value that reaches each registration, subject to the rule of V9.

### Command replay

#### P5: dependency options that write files

The replay removes the common dependency options. It keeps the long form `--write-user-dependencies -MF deps.d`, which writes `deps.d` into the build directory during discovery. With `ccac`, `-Humake` does the same. Further `ccac` options with side outputs pass through: `-Hkeepasm=`, `-Hmakeof=` (which modifies the named file), `-Hdepend=`, `-Hkeeptmp` and `-Hbatch=`. `_flags` in [commands.py](test-tools/struct-layout-checker/utils/compiler/commands.py) passes on options that it does not know.

**Fix.** Add the long aliases of the dependency options. For `ccac`, keep a list of `-H` options known to write no files and stop with an input error on any other, as the checker already does for options of other compilers that write files.

#### P6: an assembler option stops the run

`-Wa,--fatal-warnings` gives `INPUT` and exit 2, as does any other `-Wa,` option. `-Wp,-DNAME`, `-ftime-trace` and `-fprofile-generate` do the same. Builds that treat warnings as errors often pass the first one.

**Fix.** When replaying a command, leave out `-Wa,` options that only change how the assembler works, since the measurements do not depend on them. Keep stopping on those that write files, such as listings. Translate `-Wp,-D`, `-Wp,-U` and `-Wp,-I` to the plain options. Leave out `-ftime-trace` and the profile options.

### Other observations

These have no scenario in the sample.

- **Per-import "verified" with incomplete registrations.** When any registration is unresolved, the run exits 2, but imports found in the known tables still say "verified". An unknown table could take precedence. Mark such imports in the JSON report, for example with a `provider_complete` flag.
- **Diagnostics.** The finding for an import that is called without its typed facade should name the calling function and its location. `MEMORY_ROLE` should name the helper and the reference that made the role unresolved (C14) or the expression that lost the type (C15, C16). `PROVIDER_DYNAMIC` for a loop should name the rejected statement (C13, C18). On the project each of these took a scratch build of the extractor to find.
- **Measurement objects.** Commands with `-emit-llvm`, GCC `-fwhole-program` or `ccac -BC` produce objects from which the checker cannot read its measurements. With `ccac -flto` or `-Hmake` the error says that the target must be a little-endian ILP32 ARC configuration, which is misleading.
- **`bool` results.** A wrapper that returns `bool` for an `i32` result stays unverified. This is correct. The finding could suggest returning `int32_t`.
- **Documentation.** The [evidence reference](test-tools/struct-layout-checker/doc/evidence.md) says that a change of a table is detected "including through getter aliases". State which alias shapes are followed until V7 is fixed. Its description of the loop recognizer should state the limits on the failure branch (C13) and on the row operand (C18). The [scope](#scope-and-limits) should mention that alignment is compared for equality (V16).
- **Tests.** The suite has 383 test functions and passes. Its fixtures share the short shapes of the earlier review. Add the sample's configurations as fixtures, each with its control, and add one fixture with a macro expansion of realistic size.

The following cases gave correct results: table rows with casts, designators, macros, duplicates and sentinel rows, signature strings from variables and concatenation, file-local names, a prototype that differs across files, the underscore alias, two callers with unknown order (`PROVIDER_ORDER`), unregister calls, two facades for one import, bitfields, unions and arrays, and `ccac` with and without `-Hnocopyr`. The [worked example](#worked-example) gives the documented results.

### How this review was checked

- Environment: x86-64 Linux, LLVM 18 for the extractor, wasi-sdk with Clang 21, host Clang 18 and GCC 13, and a licensed MetaWare `ccac`.
- `python3 -m pytest -q tests` gives 940 passed and 1 skipped in about three minutes. The skipped test needs an Arm cross compiler.
- The review sample prints 34 `REPRODUCED` and 10 `OK` lines with Clang 18 and `ccac`, and the same states with GCC as the native compiler. With a scratch patch of the extractor for C12–C15 it prints `FIXED` for exactly those items and nothing changes elsewhere. The patch is not part of this branch.
- The earlier samples were taken from the last commit that contained them and run against this commit.
- The project runs used unchanged release commands. Source workarounds and scratch patches were applied to copies outside both trees.
