# WAMR C import and layout checker

The [checker](test-tools/struct-layout-checker/README.md) tests whether a linked wasm32 module and its WAMR host agree on the C interface they share. A guest record pointer becomes an `i32` offset in Wasm. WAMR can translate that offset to a native address, but the wrapper still reads the bytes according to the native compiler’s layout. The checker verifies both the call boundary and the data representation.

[Build pipeline](#build-pipeline) · [Running the checker](#running-the-checker) · [Reading results](#reading-results) · [Scope and limits](#scope-and-limits) · [Potential enhancements](#potential-enhancements)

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
    B --> M[Identify shared memory and reachable records]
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

The checker removes known output and dependency options and rejects unsupported commands with side effects. An explicit LTO setting is disabled only when a disposable probe needs an object containing data. The application keeps its release flags, objects and linked Wasm.

### 2. Discover imports and providers

The [Wasm reader](test-tools/struct-layout-checker/utils/extractor/wasm.cpp) reads the linked module’s function imports and their parameter and result types. This includes imports introduced by optimization. The [guest resolver](test-tools/struct-layout-checker/utils/checks/guest.py) matches the module and field to C declarations. An explicit Wasm import name takes precedence over an assembly label, followed by the C identifier.

A guest SDK may expose a typed function that forwards a record pointer as an integer offset. The checker retains the typed parameters when the observed uses establish that forwarding relationship. It checks the original import’s result even if the typed function discards it. For a matching WAMR libc-builtin registration, a system-header declaration can supply an optimizer-introduced import such as `env.calloc`.

The [native extractor](test-tools/struct-layout-checker/utils/extractor/native.cpp) finds `NativeSymbol` arrays, registration calls, runtime initializers, getters and forwarding functions. The [loop recognizer](test-tools/struct-layout-checker/utils/extractor/registration_loop.cpp) checks the iteration bounds, operand assignments, failure paths and table rows before publishing any registration from a loop. The [provider resolver](test-tools/struct-layout-checker/utils/checks/bindings.py) accounts for file-local names, known registration order, underscore aliases and WAMR’s in-place sorting of tables. Unresolved counts, mutations, escapes or ambiguous lookup order can leave registration incomplete.

### 3. Check the call and identify shared memory

[Signature checks](test-tools/struct-layout-checker/utils/checks/signatures.py) compare the lowered guest declaration, linked Wasm type, registration signature and native wrapper. The native execution environment occupies the first wrapper parameter. For example, `(*~)i` describes a converted pointer, a following byte length and a 32-bit integer result. A missing or empty signature permits direct scalar checks using the linked type. An unresolved signature leaves independent numeric and environment checks active.

[Memory analysis](test-tools/struct-layout-checker/utils/extractor/memory.cpp) tracks pointer conversions, aliases and typed uses. The [contract checks](test-tools/struct-layout-checker/utils/checks/contracts.py) distinguish records, scalar pointees, byte buffers, unused parameters and application offsets. A wrapper using an erased pointer must establish a consistent type before the checker can infer a record. A narrower conversion or conflicting use leaves the relevant evidence incomplete. Directly mapped helper arguments can expose an incompatible access across translation units.

### 4. Measure and compare records

The [measurement coordinator](test-tools/struct-layout-checker/utils/compiler/batches.py) keeps compiler results separate from the original declarations. Each app uses its own guest measurements and a shared set of native measurements.

The [probe generator](test-tools/struct-layout-checker/utils/compiler/probe.py) appends expressions and initialized objects to temporary copies of selected translation units. Each compiler produces an object for its own target. The checker reads marked data from those objects, batches records by source and splits failed batches so one unsupported type does not hide unrelated comparisons.

The [layout comparison](test-tools/struct-layout-checker/utils/checks/compare.py) checks record size, alignment, byte order, field names and offsets, scalar representations, array extents, enum values and bitfield masks. It recurses into nested records. Union alternatives are matched by name and membership. Struct fields inside a union keep their own offsets.

For a flexible array, the compiler can still measure the fixed part, tail offset and element type. The runtime length remains unknown. File-scope probes cannot name a wrapper-local type, even if a global type has the same name.

## Running the checker

Follow the [build instructions](test-tools/struct-layout-checker/README.md#build-the-checker) for Python 3.10+, CMake 3.20+, a C++17 compiler and matching LLVM and Clang 18–21 development files. The Python CLI uses the standard library. The commands below start at the repository root.

| Command | Inputs | Coverage |
| --- | --- | --- |
| `lint` | Native compilation database | Check all discovered static registrations and wrappers. No linked guest is required. |
| `check` | Native and guest databases plus linked Wasm | Resolve the linked function imports, check the ABI and compare reachable memory types. |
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

Both CMake targets fail on either nonzero status. In JSON, each linked import has a verdict. Findings include a code, a parameter or result path and the available evidence. A multi-app report has a `modules` entry per app. Native lint returns a `providers` inventory, including the registration table, wrapper, signature and location.

`records_checked` counts complete parameter layout comparisons, including comparisons that found differences. A partial comparison can prove a mismatch while contributing zero completed records. Check the actual findings alongside `guest_records_probed` and `native_records_probed`.

[Waivers](test-tools/struct-layout-checker/utils/reporting/waivers.py) require an exact import, finding code, path and reason. Accepted warnings and unverified findings stay visible. A waiver cannot suppress a confirmed mismatch. Invalid, duplicate or unused rules leave the check incomplete.

## Scope and limits

- The source model covers C and linked wasm32 modules. The extractor is a separate program. The application build does not load a compiler plugin.
- Guest discovery requires Clang 18–21. Native discovery supports compatible Clang and GCC builds and experimental little-endian ILP32 MetaWare ARC builds. For `ccac`, the recorded compiler preprocesses and measures the source. Clang uses a substitute ILP32 target for parsing. This cannot establish the ARC calling convention.
- [Portable layout mode](test-tools/struct-layout-checker/README.md#check-shared-layouts-with-a-cross-compiler) requires compatible C expressions and compile-only object output. It checks the guest-selected names. It cannot prove which wrapper uses a type or detect all extra native fields hidden in padding.
- Static analysis cannot prove runtime bounds, lifetime, active union selection, arbitrary control flow, plugin contents or whether the current files produced the linked artifact. Raw argument unpacking and unsupported ABI features remain unverified.

## Code and tests

The [implementation](test-tools/struct-layout-checker/) keeps `main.py` as its CLI. [Audit orchestration](test-tools/struct-layout-checker/utils/audit.py), [compiler adapters](test-tools/struct-layout-checker/utils/compiler/), [extraction](test-tools/struct-layout-checker/utils/extractor/), [checks](test-tools/struct-layout-checker/utils/checks/) and [reporting](test-tools/struct-layout-checker/utils/reporting/) live under `utils/`. The [tests](test-tools/struct-layout-checker/tests/) contain the compiler, rule and integration suites and their fixtures.

The [WASI socket setters](core/iwasm/libraries/libc-wasi/libc_wasi_wrapper.c) take 32-bit buffer sizes to match the registered Wasm arguments on both 32-bit and 64-bit hosts. The [WASI-NN type header](core/iwasm/libraries/wasi-nn/include/wasi_nn_types.h) defines the prefixed error type as a type name usable in guest function declarations. The integration suite compiles the guest headers and checks the linked imports.

The [evidence reference](test-tools/struct-layout-checker/doc/evidence.md) describes which expressions can establish a registration, pointer role or field layout. The guest and native adapters use the same Clang AST action with the selected compiler’s preprocessing and target settings.

Follow [the test setup](test-tools/struct-layout-checker/README.md#run-the-tests), then run `python3 -m pytest -q tests` from `test-tools/struct-layout-checker/`. The runtime example has [separate build and run instructions](samples/wasm-host-struct-consistent/README.md#run-the-example).

## Potential enhancements

These proposals describe possible extensions to the current implementation. Each includes a way to verify the change.

### Highest priority for release builds

| Proposal | What it would add | How to validate it |
| --- | --- | --- |
| Licensed ARC compiler and hardware CI | Run matching and deliberately incompatible release builds with an installed MetaWare compiler. Keep simulated driver results separate. | Build the guest with wasi-sdk and the native host with the licensed ARC toolchain. Exercise representative registrations and wrappers on the target. Record the compiler release, target settings and any skipped hardware checks. |
| Build provenance and drift detection | Include compiler versions, target triples, extractor build identity and schema version in JSON. An optional build manifest could also record normalized commands, selected targets, databases, generated headers, dependencies and linked Wasm fingerprints. | Require deterministic output for identical inputs. Switch to a stale extractor or change one header, command flag, target, compiler or module. Compare with a manifest captured at build time to distinguish stale artifacts from current sources. |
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
| Strict regression mode | Support automated comparisons with saved results from an earlier version. Allow developers to inspect changed verdicts and let CI fail when a previously passing case regresses. | Introduce a known regression in a fixture. Verify that comparison mode identifies it, strict mode fails and both modes flag unexpected diagnostics. |
| Registration discovery diagnostics | Report discovered and rejected tables separately from wrapper and layout coverage. Include the caller, getter, count and reasons such as escapes, mutable metadata, changing sort prefixes and ambiguous aliases. | Check complete and partial selections and missing external forwarders. An unresolved registration must not be counted as a proved missing provider. |
| Waiver match details | Show the rule identity and every affected app, import or lint provider index in a structured summary. Retain the original finding, reason and waiver scope. | Test one rule across two apps, repeated provider names, warnings beside mismatches, invalid rules and unused entries. A waiver must never change a confirmed mismatch to a pass. |
| App-specific waiver selection | Let a rule optionally select a particular guest target or module artifact. Preserve the existing invocation-wide meaning of a rule without a selector. | Use the same module, field, code and path in two apps. Waive one app and check that the other remains incomplete. Reject ambiguous selectors, unused rules and any attempt to waive a mismatch. |
| Text lint inventory | Offer a detailed text view of native providers with index, module, field, table, wrapper, signature, location and status. Keep the concise summary available for CI. | Compare every text entry with the JSON provider inventory, including verified, waived and duplicate entries. |
| Layout coverage totals | Count verified, mismatched, incomplete and skipped imports and record comparisons separately. Distinguish shared-header roots from records reached through imports. | Combine a scalar-only import, a missing declaration, matching and mismatched records, an unmeasurable record and an extra header. Reconcile the totals with the individual JSON entries. |
| Multi-app CMake selection | Accept paired lists of application modules and guest targets directly in CMake. Track each artifact as a build dependency while keeping `layout` scoped to one module. The existing CLI and `WAMR_API_CHECK_ARGS` already accept explicit pairs. | Configure two apps with different flags and paths containing spaces. Verify ordering, rebuild dependencies, missing files and rejection of unequal list lengths. |
| Invocation time budget | Add an optional deadline shared across compiler processes, extractor calls, probe retries and multiple apps. Keep the per-process limit available. | Run slow commands concurrently and force a probe retry. Preserve completed findings, report unfinished work and ensure a confirmed mismatch still determines the exit status. |
| Compilation database diagnostics | Extend the existing database and entry diagnostics for malformed fields to identify unsupported launchers, problematic option operands and ambiguous multiple inputs by source and option. | Feed missing directories, non-string arguments, compiler launchers, incomplete option pairs, forced includes and multiple sources. Require a stable JSON input error and exit 2 for unsupported entries. Keep valid operands paired with their options. |
| Compiler launchers and response files | Support recognized `ccache` and `sccache` launchers and expand trusted response files using the build driver’s quoting and path conventions. Apply the normal option checks to the expanded command. | Compare with direct commands for spaced paths, quoted definitions, nested files, missing inputs, cycles, multiple sources and output flags. Unsupported or ambiguous expansions should give an input error before compiler execution. |
