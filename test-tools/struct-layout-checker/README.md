# WAMR C import and layout checker

Check a linked wasm32 module against the C sources for its guest and WAMR host. The checker matches function imports to static `NativeSymbol` registrations, checks the signature and C wrapper, then compares the types and layouts of shared data. Each build's C compiler measures its own record layouts. These checks need no annotations in application code, debug information, emulator or execution on target hardware.

**Default scope.** `check` compares the declared interface. It still resolves WAMR registrations and typed guest facades. Native wrapper casts, copies, validation calls, unused arguments and helpers do not change that verdict. Run `check --implementation` separately for the previous implementation-aware behavior. See the [scope decision and comparison](doc/v1-scope.md).

The [illustrated implementation guide](doc/implementation.md) covers [design decisions](doc/implementation.md#how-the-checker-evolved), [arguments and results](doc/implementation.md#arguments-and-results), [pointer cases](doc/implementation.md#pointer-cases) and the [six-module Linux sample](doc/implementation.md#why-25-imports-remain-unverified). The offline guides include diagrams in [English](doc/wamr-checker-guide.html) and [简体中文](doc/wamr-checker-guide.zh-CN.html).

Use the [component diagrams](doc/wamr-checker-guide.html#component-diagrams) to follow a linked import through provider lookup and compiler measurements. The [figure index](doc/diagrams/prompts.md) includes all eleven PNGs, their prompts and technical review notes. For offline use, keep the [diagrams](doc/diagrams/) folder beside the HTML files. Both languages use the same English figures.

**Native API audit** · [English](doc/wamr-native-api-audit.html) · [简体中文](doc/wamr-native-api-audit.zh-CN.html). Inspect the guest source, Call ABI, Data Layout, loader status and diagnostics for each of the 262 Linux pthread registrations. Additional build configurations have separate results.

Use [the CMake targets](#cmake-integration) in a build, run the [CLI](#check-a-build) on existing artifacts or consult the [evidence rules](doc/evidence.md) for a diagnostic. The only Python entry point is `main.py`. It uses the standard library and can run from any directory.

## Build the checker

On x86-64 Linux, use Python 3.10+, CMake 3.20+, a C++17 compiler for the Clang helper and matching Clang and LLVM 18–21 development files. On Ubuntu 24.04 the LLVM packages are `clang-18 llvm-18-dev libclang-18-dev libclang-cpp18-dev`. Start at the repository root.

```sh
cd test-tools/struct-layout-checker
cmake -S utils/extractor -B build -DWAMR_LLVM_ROOT=/usr/lib/llvm-18
cmake --build build --parallel 2
export PATH="/usr/lib/llvm-18/bin:$PATH"
```

The [record layout sample](../../samples/wasm-host-struct-consistent/README.md#check-the-api-during-the-build) shows how to build a matching guest and host, then introduce a layout mismatch.

Set `WAMR_API_EXTRACTOR` to the absolute path of a matching `wamr-api-extract` binary to select a specific build. Otherwise the checker searches `PATH` before trying its local `build/wamr-api-extract`. Rebuild the helper after changing the extractor sources. This release requires the extractor that distinguishes declaration discovery from wrapper-use analysis.

## Check a build

The CLI examples use paths relative to the checker directory. Use trusted compilation databases from the same build as the linked module. The checker runs the recorded compiler and reads the current C files. Rebuild after changing sources, headers or flags. Select one command per C source for a single target. A directory means its `compile_commands.json`. The default guest database is `guest_commands.json` beside the host database.

```sh
python3 main.py check --native-db host --wasm host/app.wasm
python3 main.py check --native-db host --guest-db guest --wasm guest/app.wasm --format json > interface.json
python3 main.py check --implementation --native-db host --guest-db guest --wasm guest/app.wasm --format json > implementation.json
python3 main.py lint --native-db host
```

Each invocation produces one report and one exit code. JSON marks the root and every app with `scope` equal to `interface` or `implementation`. The text report labels the selected check. The implementation-aware pass can expose an incompatible private copy or establish a pointee hidden by `void *`. It can also skip a proved unused pointer. Keep the interface gate active and run a second CI step if both results are required. Use separate baseline and waiver files for the two steps.

| Example | `check` | `check --implementation` |
| --- | --- | --- |
| Matching typed records, wrapper copies into a conflicting layout | Declared record verified | Can report a measured mismatch |
| Typed guest, erased native pointer | Unverified memory role | May compare a uniquely inferred record |
| Both declare bytes with a valid `*~` | Byte contract verified | Also examines the uses of those bytes |
| Embedded guest pointer and unsigned 32-bit offset | Translation unverified | May establish conversion in the selected code |

`check` covers the linked function imports. `lint` checks all static registrations against native wrappers without a guest. The recorded compiler preprocesses each C input so its headers, predefined macros and conditional declarations reach the Clang helper. The helper must understand the expanded C and target options. Guest discovery requires Clang 18–21. The checker accepts C sources, generated `.i` files and explicit `-x c` inputs. It reads already preprocessed inputs directly and avoids including expanded headers twice. A C++ command in the selection makes the check incomplete.

`lint --format json` includes a `providers` array. Each entry names the module, symbol, table, mode, wrapper, signature, source location and native check status. `provider_index` connects each wrapper finding to its entry. The coverage totals refer to these registrations. An empty `imports` array is expected because lint has no guest. Registration-wide findings can still make the whole selection incomplete.

By default, exit code `1` means at least one confirmed mismatch, even if other findings are incomplete. Exit code `2` means invalid input or incomplete evidence without a confirmed mismatch. Exit code `0` means the selected scope passed. Both CMake targets fail on either nonzero status. When registration discovery is incomplete, an unresolved lookup cannot prove that a provider is missing.

Every `check` import and provider alternative has two evidence fields. **Call ABI** (`call_abi`) covers the linked slots, declarations, registration and native address representation. **Data Layout** (`data_layout`) covers the types and layout of data accessed through those arguments. Each can be `verified`, `mismatch` or `unverified`. Data Layout can also be `not_applicable` for a scalar-only call or a returned guest address with no object to compare. Each per-import finding carries the corresponding `level`. The two fields preserve the evidence before statements, waivers and baseline policy. Continue to use the overall status and exit code for gating.

Report consumers should read `data_layout` on imports and alternatives and use the same value for a finding’s `level`. Existing baselines remain usable. The WebAssembly threads option `--shared-memory` is unrelated to this check.

A raw guest import can match the Call ABI while a pointer hidden behind an integer leaves Data Layout unverified. The checker still exits 2 in that case. An incompatible declared layout still causes exit 1 even when the Call ABI is verified.

In a check report, the per-import `provider_complete` flag states whether lookup is complete for that module. A discovery finding with a known `registration_module` affects only imports from that module. An unknown module or an opaque table consumer can affect every import. The run can still exit 2 when some individual imports verify. Incomplete imports retain comparisons against the known provider as unverified findings with `candidate_provider` and `candidate_status`. They identify the table, wrapper and original result without establishing which provider is used. Independent guest lowering findings retain their status.

### Reviewed exceptions

Pass `--waivers FILE` to review intentional unverified findings or warnings. Match the exact `module.field`, code and parameter path in a JSON array. Include a nonempty reason. For example, an application that forwards a guest pointer unchanged can use this entry after confirming who owns and reads the buffer.

```json
[{"import":"msg.demo_msg_post","code":"LAYOUT_POINTER","path":"param[0].data","reason":"The receiver reads the guest address unchanged"}]
```

When either name contains a dot, specify the import as an object, for example `"import": {"module": "demo.port", "field": "read"}`. A string containing multiple dots is ambiguous and is rejected. Duplicate JSON keys are rejected as well.

Accepted findings retain their original status and reason in the JSON `waived` array and appear as `WAIVED` in text. An import accepted only by waiver has status `waived`. Confirmed mismatches and findings without an import remain active. Malformed, duplicate and unused entries cause an incomplete result. Exit 1 still wins if a mismatch is present.

### Reviewed registrations and build gates

Pass `--registration-statements FILE` to `lint` or `check` when a reviewed registration call cannot be resolved. The file contains a JSON array. Each entry requires `source`, `module`, `table` and a nonempty `reason`, and may include `line`, `column`, `count`, `mode` and `table_source`. Paths resolve relative to the statement file. An entry must select one unresolved registration and cannot replace proved evidence or a dynamic table. Unused or ambiguous entries keep the run incomplete.

```json
[{"source":"native/register.c","module":"port","table":"port_natives","reason":"Reviewed the setup branch and table selected by this call"}]
```

Use the reported call site, with one-based `line` and optional `column` to distinguish calls in one file. `table_source` selects a translation unit if the same table name occurs more than once. The checker uses the known count or, if the count is unknown, the entire array. Supply a positive `count` for a reviewed prefix, for example to exclude a terminator. `mode` accepts `normal` and `raw`. An opaque helper defaults to `normal`. A statement cannot change a known operand. Overlapping statements and statements for calls that now resolve produce `REGISTRATION_UNUSED`.

A loop can have several reviewed entries at one call when the checker recovers distinct modules and operands from an immutable row array. Supply one statement per module. For a helper that runs a setup step and then forwards its three parameters unchanged, select the invocation or the registration inside the helper. A missing statement keeps the corresponding registration incomplete.

A passing import or provider that relies on a statement has status `stated`. A single binding carries `registration_statement` detail. For mutually exclusive branches, the import's `alternatives` array shows the wrapper, statement and measurements for each branch. A mismatch on any proved alternative fails the check. Missing or ambiguous alternatives remain unverified. Its registration was reviewed by the statement's author. Confirmed wrapper and layout differences remain active. Statements and waivers cannot accept a confirmed mismatch.

Pass `--baseline FILE` in any mode to compare the result after waivers with a stored version 1 JSON report. The scope must match. Earlier check reports without a scope belong to `implementation`. Generate and review a fresh interface baseline when migrating. Apps are identified by the supplied `wasm` path and `guest_target`. Findings from added apps are new and those from removed apps are resolved, even when crossing between single-app and multi-app reports. Findings retain their complete detail and gain `baseline_status`. The report's `baseline` object counts new, changed, unchanged and resolved findings and retains the ordinary exit status as `original_exit_code`. Only new or changed active findings affect the comparison exit status, with 1 for mismatches and 2 for other findings, including warnings. Input and policy errors remain failures even when present in the baseline. Review and store an ordinary JSON report before using it as a gate.

For example, save an ordinary report, review its findings and use the approved report as the baseline on subsequent builds. Keep the baseline file separate from the new report.

```sh
python3 main.py check --native-db host --guest-db guest --wasm guest/app.wasm --format json > review.json
python3 main.py check --native-db host --guest-db guest --wasm guest/app.wasm --baseline review.json --format json > current.json
```

Use consistent Wasm paths and target names across checkouts. Moving source files or inserting lines leaves an otherwise identical finding unchanged. Measured values, import identity, member paths and diagnostic content still matter. Loss of a previously reported module and symbol in `lint` produces `BASELINE_PROVIDER_LOST`. An invalid baseline gives exit 2 and preserves the ordinary verdict in `original_exit_code`. A comparison can pass with known mismatches, so inspect the report before adopting it as a gate.

JSON reports include `compilers.native` and `compilers.guest` arrays. Each entry records `recorded_executable`, `executable`, `resolved_executable`, `version`, `mapped` and `targets`. A failed identity query includes `version_error`. Inspect these fields when path mapping replaces a compiler. A baseline permits known findings while they are repaired. It does not establish compatibility or replace the compiler release used by the build.

The report identifies the checker sources in `toolchain.checker.version` and each executed extractor in `toolchain.extractors[].build` by SHA-256 digest. A change in checker, extractor, compiler version or target, or missing provenance in an older report, produces a single `NOTE` during comparison. Add `--strict-toolchain` with `--baseline FILE` to make this an active `TOOLCHAIN_CHANGED` finding. The comparison uses the full compiler version output. It ignores executable path fields. New mismatches within the selected scope fail the comparison regardless of `--strict-toolchain`. For example, the [V12 and V20 private copies](../../PR_REVIEW.md#fourth-review-fixes) are checked only with `--implementation`.

### CMake integration

For CMake, enable `WAMR_CHECK_STRUCT_LAYOUT` to add the explicit `check_wamr_api` target. It runs lint unless `WAMR_API_WASM` names a linked module. Use `WAMR_API_GUEST_DB` for a separate guest database and `WAMR_API_DEPENDS` for build prerequisites. Setting both `WAMR_API_WASM` and `WAMR_API_LAYOUT_SOURCE` adds the separate `check_wamr_layout` target described below.

For a linked guest, `check_wamr_api` uses the declared interface by default. To select the optional analysis in a separate CMake configuration, pass `-DWAMR_API_CHECK_ARGS=--implementation`. The option applies only to `check`.

Both targets append `WAMR_API_ARGS` as a CMake list. Set `WAMR_API_CHECK_ARGS` for arguments specific to `check_wamr_api` and `WAMR_API_LAYOUT_ARGS` for `check_wamr_layout`. Each target appends its own arguments after the shared list. Supply options valid for `lint` when the API target has no linked module.

For example, use these CMake options to check two apps and measure a shared header for the first app only. The layout target accepts one module. Include the build prerequisites of any additional modules in `WAMR_API_DEPENDS`.

```sh
-DWAMR_API_WASM=/work/one.wasm \
-DWAMR_API_LAYOUT_SOURCE=/work/types.c \
-DWAMR_API_ARGS='--native-target;runtime_lib;--format;json' \
-DWAMR_API_CHECK_ARGS='--guest-target;one;--guest-target;two;--wasm;/work/two.wasm' \
-DWAMR_API_LAYOUT_ARGS='--guest-target;one;--shared-header;/work/shared types.h'
```

For a Windows build, stage the linked Wasm, both databases, sources and generated headers on a Linux CI worker. Install the matching compilers and checker there, retain usable guest commands and map native source, build and compiler paths with `--native-path-map`. Run the CLI separately after the build.

Include registration call sites and every forwarder definition in the selected database. The WAMR sources can live in a different checkout. Dynamic plugin contents, buffer bounds, pointer lifetimes and source freshness remain outside this check.

## Check an embedded SDK

Point the checker at the guest build directory and the linked app. Use `--guest-target` to select the exact `CMakeFiles/<target>.dir/` component in the object output path. `--native-target` applies the same filter on the host side. Include all registration, getter, helper and wrapper sources needed by the application. A target containing just the executable's sources can omit library registrations.

```sh
python3 main.py check --guest-db apps/build --guest-target camera \
  --wasm apps/build/camera.wasm --native-db firmware/build --format json
```

### Check multiple apps together

Repeat `--guest-target` and `--wasm` in matching order to check several apps from the same guest database. Each app keeps its own declarations and flags. The checker analyzes the native database once and measures the combined native record set once per source, with no persistent cache. Use one invocation per native configuration.

```sh
python3 main.py check --native-db firmware/build --native-target runtime_lib \
  --guest-db apps/build --guest-target vision --wasm apps/build/vision.wasm \
  --guest-target sensor --wasm apps/build/sensor.wasm --format json
```

The JSON `modules` array contains one report per app in argument order. The top level reports shared native coverage, invocation-wide waiver errors and the overall exit code. A missing guest module leaves other reports intact. A mismatch in any app returns 1. A waiver must match at least one eligible finding across the invocation and applies to every exact match.

Version 1 JSON keeps `imports` and `waived` arrays even when empty. Multiple apps have one `modules` entry per input even on native input errors. Each app counts reachable native records, while the top level counts shared work once. An unresolved registration affects imports of its known module across apps, or every import when its module is unknown. `layout` requires one module. Unexpected checker errors yield `INTERNAL_ERROR` and exit 2.

Each extractor and compiler process has a 120-second timeout. Override it with `--timeout SECONDS` or set `WAMR_API_TIMEOUT`. The command-line value takes precedence and must be positive and finite.

### Release flags and SDK conventions

Use the release configuration, including the logging mode. By default the checker drops side outputs such as stack usage, split DWARF and coverage files. Temporary probes disable explicit `-flto` and GCC `-fwhole-program` and remove `-emit-llvm` and `ccac -BC` so the compiler emits readable measurement objects. `ccac -flto` preprocessing remains unsupported and gives a specific input diagnostic. Keep the build's own object files and linked module unchanged.

When optimization introduces a libc call such as `env.calloc`, `check` can use a matching external declaration from a guest system header even if no source calls it. This fallback requires an exact match in the registered libc-builtin table. Ordinary import declarations and typed facades take priority. `layout` cannot establish native provider identity and does not use this fallback.

### Pointer and facade evidence

In both scopes, v1 requires a native **unsigned 32-bit integer** for a wasm32 data pointer returned to the guest or carried in an explicit integer argument. The compiler's underlying type decides whether `uint32_t`, `uint32` or another typedef qualifies. A signed `int32_t` is a mismatch (`ADDRESS_ABI`), even though both fit an `i32` slot. A `*` or `$` parameter instead requires a converted native pointer. Function-table indices are separate.

For `void *malloc(size_t)` with `(i)i`, an unsigned 32-bit native result satisfies the default representation check. The checker leaves allocation behavior unchecked. For an argument such as `Packet *` passed as `i`, a native `uint32_t` satisfies the address rule but supplies no native record for comparison. The memory contract stays unverified. A typed guest forwarder can recover a pointee erased by a raw import. The checker does not infer types from arbitrary SDK code. See [pointer evidence](doc/evidence.md#pointer-evidence).

#### Optional implementation evidence

With `--implementation`, the checker also tracks aliases, direct helper calls and full-width offset conversions. A native pointer conversion must reach a consistent typed use to establish an inferred type.

With byte or void declarations on both sides, copying into scalar storage contributes no record layout. An unchanged length paired with the pointer by `*~`, a whole-array `sizeof` or an exact element count times `sizeof` can establish a complete copy. The checker compares a typed parameter and a separately copied record independently. A prefix can match a unique leading member through nested records. A copy and a cast of the same record retain the alignment requirement of direct access. Equal-size, equally aligned float and integer storage in a byte copy gives `LAYOUT_COPY_REPRESENTATION` for review.

Pointer-value logging requires a printf format attribute, a literal `%p` conversion for that argument or a selected body that only forwards its `va_list`. Printing or comparing an integer address is a value use. A visible helper that converts that argument back to a pointer can make the import unverified, including through a fixed parameter, a variadic argument or a helper in another selected C file. Unproved pointer uses remain unresolved.

A unique inferred record still gets a layout comparison when other evidence is incomplete. Root alignment fails when the native requirement exceeds the guest guarantee. Private copies with only renamed fields or compatible enum differences stay unverified. An unsigned 32-bit field representing an embedded guest pointer needs observed translation for verification. See the [measurement rules](doc/evidence.md#compiler-measurements).

### Scalar enums

In either scope, use `check --check-scalar-enums` to compare values when both sides declare an enum at the same parameter or result position. For example, `DEMO_ON=1` versus `SVC_ON=2` gives `SCALAR_ENUM` and exit 1 even though both fit in an `i32` slot. JSON lists the compared paths in `scalar_enums` and counts them in `coverage.scalar_enums_checked`. In CMake add this flag to `WAMR_API_CHECK_ARGS`.

### Registration evidence

A tested nonzero status counts as failure by convention, including a positive value propagated by `if (status != 0) return status;`. Code where positive values mean success needs review before relying on this convention.

The checker resolves static registrations, runtime initializers, getters, direct forwarders and complete loops over immutable tables. Include all relevant definitions in the selected build. An unknown registration, table mutation or ambiguous lookup order can leave provider discovery incomplete. See [registration and lookup](doc/evidence.md#registration-and-lookup) and [calling conventions](doc/evidence.md#guest-and-native-calling-conventions).

Selected const table readers may inspect fields, follow unchanged local row aliases or walk their local pointer without making a table dynamic. Recognized `bsearch` calls read their arrays, and writes through the result invalidate the array. Getter calls through a constant global row array resolve to the getter column. Pointer-type checks conservatively reject mutable escapes of `NativeSymbol` and `RuntimeInitArgs`, including through wrappers with unknown callees. Table and count operands need a constant, named table or automatic local with one unambiguous value reaching the call. Compound count assignments remain unknown. Initialization and registration checks may leave through a proved failure result or cleanup path. Jumps confined to a loop or switch that ends before registration do not make it conditional. Earlier successful returns and other paths that can skip registration leave it conditional.

Registration helpers can log and clean up failures. Bare-count guards, calls in the first operand of `? :` or logical expressions, and `do ... while (0)` macros preserve unconditional execution. Complete array loops may use an unchanged local row pointer, trace statements through `do ... while (0)` macros and skips for empty getter results. Large failure macros are walked without a recursion depth limit. A constant getter result is treated as status only with a count output parameter. General loops, sentinel walks and ambiguous control flow remain unverified.

An initialized local or static `RuntimeInitArgs` contributes no registrations when its registration fields are never written in the selection and helper uses are proved not to change or escape them. A private static initializer carrying a table requires all field writes to be confined to the one setup function before the call. A repeated-setup flag may justify a successful early return only when the same function checks it before and sets it after registration. A direct cast through an integer that preserves all pointer bits can retain a record type. Narrowing remains unresolved.

The [review sample](../../samples/wasm-api-check-review/README.md) uses `--implementation` for historical linked checks and exercises V7–V18, C12–C19, P5 and P6. A complete run should print 32 `FIXED` and 10 `OK` lines, plus two `FIXED` lines with licensed `ccac`. The optional `-m32` configuration may be skipped. Add `--followup` for the 34 follow-up scenarios, which should report 21 `FIXED` and 13 `OK` on a supported host. P7 uses a stand-in driver unless `--ccac` selects the licensed compiler. Add `--third` for the 35 third-review scenarios, which should print 22 `FIXED` and 13 `OK` lines. Add `--fourth` for 16 `FIXED` and 13 `OK` lines. Integration tests exercise all four sets and reject `CHANGED`. The [review](../../PR_REVIEW.md#fourth-review-fixes) summarizes the regression tests and historical results.

### Preprocessed sources and compiler options

Replay removes Clang process-statistics reports and compilation-database fragments, including their output destinations. Source language selection uses the `-x` setting in effect at the recorded input. A later `-x none` cannot change that input during replay. Use one source per entry. Commands listing additional C or C++ sources are rejected.

Replay removes dependency, trace and profile-generation outputs, including `-Wp,-MD,file` and `-Wp,-MMD,file`. It expands supported `-Wp,-D`, `-Wp,-U` and `-Wp,-I` options and drops reviewed assembler-only switches. For `ccac`, ordinary target `-H` options pass through. Dependency-only options `-Humake`, `-Hmake`, `-Hdepend=` and `-Hmakeof=` are stripped. Known assembly, temporary-file and batch outputs, including `-Hbatchnotmp`, are rejected. The checker also rejects `-Hnoobj`, which prevents the compiler from producing measurement objects. An empty macro query identifies the failed replay and the drop override. Disposable probes remove LLVM or bytecode output settings and disable explicit LTO and whole-program internalization. `ccac -flto` preprocessing remains unsupported.

Use `--replay-keep=OPTION` or `--replay-drop=OPTION` for an option you have reviewed. Each occurrence matches one complete token from the recorded command before path mapping. For example, `--replay-keep=-Wa,-I.` retains an assembler switch the checker would normally omit. Overrides take precedence over built-in replay filtering and apply to native and guest discovery and measurements for one invocation. Dropping an option can change the measured configuration. Keeping an option allows its compiler side effects, including outputs that the filter would reject, so inspect its meaning and operands first. Known paired switches consume their operand together. One option cannot be both kept and dropped. The keep override rejects checker-owned output and compilation options, including `-o`, `--output`, `-c`, `-S`, `-E`, `-fsyntax-only`, dependency options such as `-MD`, `-MF` and `-Wp,-MD,file`, compilation database outputs and serialized diagnostics.

Probes use `__builtin_offsetof` and target character expressions for every input. They append no system headers, including for `-E -P` output and sources containing `#line` directives. The native discovery step recognizes `.i` inputs even when compiled with `-x c`.

Native preprocessed inputs can lose WAMR feature macros. Only registrations with reference-dependent `r` signatures receive a `FEATURE_CONFIG` finding for lost macros. The finding names the preprocessed inputs and accepts an exact import waiver. Conflicting macro definitions still produce a configuration error. Prefer the original native C commands when available. Both single- and double-dash `save-temps` and `save-stats` options are stripped. Explicit diagnostic output destinations and unreviewed vendor listing switches are rejected.

### MetaWare ARC and Windows build paths

Experimental `ccac` support targets little-endian ILP32 ARC. The checker runs `ccac -E` and `-dM` with `-Hnocopyr` to suppress the banner, adds declarations for the ARC intrinsics and asks Clang to analyze the preprocessed C using an Arm ILP32 target. A host stand-in defining `__i386__` uses the matching x86 parser so its system headers can include x86-specific floating types. It measures native wrapper scalar types, scalar pointees and record layouts by compiling the original source with `ccac`. Supported counts include integer literals, layout-independent enum constants, array lengths computed by dividing the array size by its element size and locals that hold such a value through a single assignment before use. Layout-dependent enum initializers and unknown bounds remain unresolved. This cannot prove the ARC calling convention or resolve arbitrary wrapper control flow.

A failed scalar measurement, including a parameter with an unnameable enum type, gives `WRAPPER_EVIDENCE` for the affected wrapper. Other wrappers still get measured. A `__CCAC__` macro without a value is sufficient to identify the compiler when its target settings also match.

For a Windows database replayed on Linux or WSL, explicitly map the source tree, toolchain paths and compiler executable to matching local files. The longest matching prefix wins. Windows drive prefixes match case-insensitively. POSIX paths retain case sensitivity. Mapping covers `-idirafter`, `-isysroot` and `-B` and preserves macro definitions and escapes. The database stays unchanged.

```sh
python3 main.py check --guest-db apps/build --guest-target camera \
  --wasm apps/build/camera.wasm --native-db firmware/build \
  --native-path-map 'C:/work=/mnt/c/work' \
  --native-path-map 'D:/mw/bin/ccac.exe=/opt/mw/bin/ccac'
```

Prefer entries with an `arguments` array. Use direct compiler invocations and absolute local paths. Check that any files referenced by build macros, generated headers or environment variables are available. The checker does not expand response files or rewrite macro values.

The ARC integration tests exercise the driver interface using a restricted 32-bit compiler. To validate a licensed toolchain, run `check` with the database produced by that toolchain, the linked guest module and the matching guest commands. Confirm the target configuration, selected registrations and measured layouts in the JSON report.

## Check shared layouts with a cross compiler

Use `layout` when Clang cannot parse the native build. Select a native C file that sees the shared types under the settings used by the application. Omit `--native-source` if the native database has a single C command.

```sh
python3 main.py layout --native-db host --native-source src/native_impl.c \
  --guest-db guest --wasm guest/app.wasm --format json
```

Python follows typed record pointers from the linked guest imports into nested records and arrays. The native source must expose the same type, field and enumerator names. Pairing renamed enum constants requires `check`, which discovers both definitions. No field list is required. Imports without a typed record parameter are skipped. No complete comparison ordinarily gives exit code `2`. A confirmed mismatch in a partial comparison still gives exit code `1`.

To cover records used outside import parameters, supply `--shared-header` with a physical header included by the guest. Each named record defined there is checked for each selected guest translation unit. Repeat `--native-source TYPE=FILE` when a top-level record needs a different native command. Nested members use the command for their containing record.

```sh
python3 main.py layout --guest-db apps/build --guest-target camera \
  --wasm apps/build/camera.wasm --native-db firmware/build \
  --shared-header sdk/messages.h --native-source src/vision.c \
  --native-source Message=src/messages.c
```

The JSON report lists these additional comparisons under `shared_records`. An unsupported record produces a local finding and leaves other comparisons in the report. A confirmed mismatch anywhere in that report gives exit code `1`.

The report covers the guest-selected fields. It cannot detect extra native fields that fit in padding, distinguish an enum from its compatible integer type, or establish which wrapper uses the types. Use `check` for native registration, signature and pointer-conversion checks.

### How measurements work

Use the compilation database for the host you deploy. An API built only for a 32-bit host can have different results in a 64-bit build. Check each supported configuration separately. The [socket getter comparison](doc/implementation.md#why-the-target-changes-the-answer) uses the same guest with two GCC targets.

A one-sided byte member filling an exact gap is `LAYOUT_PADDING` unverified in the default scope. Matching implicit gaps remain compatible. Only `check --implementation` can recognize conventional, unreferenced padding such as `_pad[3]` as equivalent to the gap. See [explicit padding](doc/evidence.md#compiler-measurements).

For both `check` and `layout`, Python appends constant expressions to temporary copies of the relevant C sources. It runs the recorded compilers in their build directories with the original target flags, defines and include paths. The probes compile to temporary objects. Python reads sizes, alignments, offsets, array lengths, scalar types, enum values and byte order directly from the objects. The JSON coverage counts include nested records in `guest_records_probed` and `native_records_probed`. `records_checked` counts complete parameter layout comparisons, including comparisons that found mismatches. A partial comparison can establish a mismatch without adding to that count.

A flexible array member has no fixed extent. The checker measures the record size and alignment, fixed fields, tail offset and element representation. If these agree, the unknown extent still leaves the comparison incomplete. A proven difference in the fixed part or element type takes precedence and gives exit 1.

`layout` skips native compiler version and target queries. It needs a driver that supports `-iquote`, `-c` and `-o`, with ordinary object data, eight-bit bytes and 64-bit `unsigned long long`. Every record probe uses `__builtin_classify_type` and `_Alignof`. Field measurements require `__builtin_offsetof` and `_Generic`. Arrays and nested or promoted members also use `__typeof__`, and arrays require `__builtin_types_compatible_p`. Named bitfields use initialized objects to measure occupied bits and bit order. Anonymous structs use the promoted member names. Flexible arrays remain unverified.

The [measurement reference](doc/evidence.md#compiler-measurements) explains enum pairing, bitfield masks, anonymous unions and signedness. A union comparison checks layout only. Runtime selection of the active member remains outside the checker.

Use direct compiler commands with explicit arguments. The checker strips standard output and dependency paths and rejects response files and several options with side effects. Unsupported fields, compiler errors and missing or ambiguous object data yield an incomplete check.

Source selection uses resolved paths. Preprocessing and measurement keep the compiler’s source argument after any requested path mapping, including relative names and symlinks. This preserves `__FILE__` and quoted header lookup. GCC probes use `-fmacro-prefix-map` for the temporary input so `__BASE_FILE__` also follows the recorded name. Avoid contracts that depend on filenames when relocating a build, using custom prefix maps or working with a vendor compiler whose filename macros have different rules.

## Run the tests

Build the extractor as above and install wasi-sdk 29 at `/opt/wasi-sdk`, WABT and multilib. Install `gcc-arm-none-eabi` and `binutils-arm-none-eabi` to run the Arm GCC cross-compile test. With `wat2wasm`, GCC and host Clang on `PATH`, run these commands in a Python virtual environment.

```sh
python3 -m pip install -r requirements.txt
python3 -m pytest -q tests
```

To run one part of the suite, pass its directory to pytest, for example `python3 -m pytest -q tests/compiler`.

Tests that assemble WebAssembly text skip when `wat2wasm` is unavailable. Malformed binary tests still run.

The compiler tests run repeated probes in populated build directories. They check that measurements succeed and that existing build artifacts keep their original contents. Integration tests exercise the CLI against linked guests, the Linux runtime and cross-compiled objects.

## Directory layout

| Path | Purpose |
| --- | --- |
| [main.py](main.py) | Run `check`, `layout` or `lint`. |
| [utils/audit.py](utils/audit.py) | Match imports and coordinate the checks. |
| [utils/compiler/](utils/compiler/) | Read build commands, discover declarations and measure layouts. |
| [utils/extractor/](utils/extractor/) | C++ helper for Clang declarations and LLVM Wasm imports. |
| [utils/checks/](utils/checks/) | Resolve registrations and compare signatures, memory use and fields. |
| [utils/reporting/](utils/reporting/) | Aggregate findings, apply exact waivers and render text or JSON. |
| [tests/compiler/](tests/compiler/) | Exercise compiler discovery and compile-only measurements. |
| [tests/checks/](tests/checks/) | Check registration, signature, pointer and layout rules. |
| [tests/integration/](tests/integration/) | Run the CLI against linked apps and Linux runtime builds. |
| [tests/fixtures/](tests/fixtures/) | C inputs for the runtime and calling convention tests. |
| [requirements.txt](requirements.txt) | Python dependencies for running the tests. |
