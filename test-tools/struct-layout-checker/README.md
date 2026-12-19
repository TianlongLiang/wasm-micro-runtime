# WAMR C import and layout checker

Check a linked wasm32 module against the C sources for its guest and WAMR host. The checker matches function imports to static `NativeSymbol` registrations, checks the signature and C wrapper, then compares the types and layouts of shared data. Each build's C compiler measures its own record layouts. These checks need no annotations in application code, debug information, emulator or execution on target hardware.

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

The only Python entry point is `main.py`. It uses the standard library and can run from any directory. The examples below use paths relative to the checker directory.

## Build the checker

On x86-64 Linux, use Python 3.10+, CMake 3.20+, a C++17 compiler for the Clang helper and matching Clang and LLVM 18–21 development files. On Ubuntu 24.04 the LLVM packages are `clang-18 llvm-18-dev libclang-18-dev libclang-cpp18-dev`. Start at the repository root.

```sh
cd test-tools/struct-layout-checker
cmake -S utils/extractor -B build -DWAMR_LLVM_ROOT=/usr/lib/llvm-18
cmake --build build --parallel 2
export PATH="/usr/lib/llvm-18/bin:$PATH"
```

The [record layout sample](../../samples/wasm-host-struct-consistent/README.md#check-the-api-during-the-build) shows how to build a matching guest and host, then introduce a layout mismatch.

Set `WAMR_API_EXTRACTOR` to the absolute path of a matching `wamr-api-extract` binary to select a specific build. Otherwise the checker searches `PATH` before trying its local `build/wamr-api-extract`. Rebuild the helper after changing the extractor sources.

## Check a build

Use trusted compilation databases from the same build as the linked module. The checker runs the recorded compiler and reads the current C files. Rebuild after changing sources, headers or flags. Select one command per C source for a single target. A directory means its `compile_commands.json`. The default guest database is `guest_commands.json` beside the host database.

```sh
python3 main.py check --native-db host --wasm host/app.wasm
python3 main.py check --native-db host --guest-db guest --wasm guest/app.wasm --format json
python3 main.py lint --native-db host
```

`check` covers the linked function imports. `lint` checks all static registrations against native wrappers without a guest. The recorded compiler preprocesses each C input so its headers, predefined macros and conditional declarations reach the Clang helper. The helper must understand the expanded C and target options. Guest discovery requires Clang 18–21. The checker accepts C sources, generated `.i` files and explicit `-x c` inputs. It reads already preprocessed inputs directly and avoids including expanded headers twice. A C++ command in the selection makes the check incomplete.

`lint --format json` includes a `providers` array. Each entry names the module, symbol, table, mode, wrapper, signature, source location and native check status. `provider_index` connects each wrapper finding to its entry. The coverage totals refer to these registrations. An empty `imports` array is expected because lint has no guest. Registration-wide findings can still make the whole selection incomplete.

Exit code `1` means at least one confirmed mismatch, even if other findings are incomplete. Exit code `2` means invalid input or incomplete evidence without a confirmed mismatch. Exit code `0` means the selected scope passed. Both CMake targets fail on either nonzero status. When registration discovery is incomplete, an unresolved lookup cannot prove that a provider is missing.

### Reviewed exceptions

Pass `--waivers FILE` to review intentional unverified findings or warnings. Match the exact `module.field`, code and parameter path in a JSON array. Include a nonempty reason. For example, an application that forwards a guest pointer unchanged can use this entry after confirming who owns and reads the buffer.

```json
[{"import":"msg.demo_msg_post","code":"LAYOUT_POINTER","path":"param[0].data","reason":"The receiver reads the guest address unchanged"}]
```

When either name contains a dot, specify the import as an object, for example `"import": {"module": "demo.port", "field": "read"}`. A string containing multiple dots is ambiguous and is rejected. Duplicate JSON keys are rejected as well.

Accepted findings retain their original status and reason in the JSON `waived` array and appear as `WAIVED` in text. An import accepted only by waiver has status `waived`. Confirmed mismatches and findings without an import remain active. Malformed, duplicate and unused entries cause an incomplete result. Exit 1 still wins if a mismatch is present.

### CMake integration

For CMake, enable `WAMR_CHECK_STRUCT_LAYOUT` to add the explicit `check_wamr_api` target. It runs lint unless `WAMR_API_WASM` names a linked module. Use `WAMR_API_GUEST_DB` for a separate guest database and `WAMR_API_DEPENDS` for build prerequisites. Setting both `WAMR_API_WASM` and `WAMR_API_LAYOUT_SOURCE` adds the separate `check_wamr_layout` target described below.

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

Version 1 JSON keeps `imports` and `waived` arrays even when empty. Multiple apps have one `modules` entry per input even on native input errors. Each app counts reachable native records, while the top level counts shared work once. Unresolved native registrations affect every app. `layout` requires one module. Unexpected checker errors yield `INTERNAL_ERROR` and exit 2.

Each extractor and compiler process has a 120-second timeout. Override it with `--timeout SECONDS` or set `WAMR_API_TIMEOUT`. The command-line value takes precedence and must be positive and finite.

### Release flags and SDK conventions

Use the release configuration, including the logging mode. The checker drops side outputs such as stack usage, split DWARF and coverage files. It disables explicit `-flto` only for temporary probes so the compiler emits readable objects. Keep the build's own object files and linked module unchanged.

When optimization introduces a libc call such as `env.calloc`, `check` can use a matching external declaration from a guest system header even if no source calls it. This fallback requires an exact match in the registered libc-builtin table. Ordinary import declarations and typed facades take priority. `layout` cannot establish native provider identity and does not use this fallback.

### Pointer and facade evidence

Layout probes are appended at file scope. A wrapper-local record cannot be measured there, even if a file-scope tag or typedef has the same name. The checker reports incomplete layout evidence for that record. The `ccac` scalar probe also rejects local enum tags and typedefs that are out of scope.

For a guest declaration such as `extern int send(int) __asm__("api");`, the linked import is `env.api`. An explicit `import_module` changes the module and `import_name` overrides the assembly label. The same lookup applies to direct declarations, typed forwarding calls and raw uses that bypass a facade.

The checker uses the calling types for old-style C function definitions. For example, an old-style parameter declared as `float` receives a `double` at the call boundary and needs WAMR argument code `F`. A prototyped `float` parameter needs `f`. The wrapper body still uses its declared type.

Use `check --check-scalar-enums` to compare enumerator values when both the selected guest declaration and the native wrapper declare an enum at the same parameter or result position. For example, `DEMO_ON=1` versus `SVC_ON=2` gives `SCALAR_ENUM` and exit 1 even though both fit in an `i32` slot. The checker pairs names using the same rules as enum fields. Equal value sets with names that cannot be paired give exit 2. Ordinary integer positions and enum-to-integer pairs retain the standard ABI checks. JSON lists the compared paths under each import’s `scalar_enums` and counts them in `coverage.scalar_enums_checked`. Set `WAMR_API_CHECK_ARGS` to include `--check-scalar-enums` for a linked CMake check.

`PRIVATE_RECORD_COPY` compares resolved header paths in the mapped build directories and retains the source line and column. Symlinks and `..` components alone do not indicate a private copy.

When a native pointer parameter has no references in the compiled wrapper, the checker verifies the call boundary and skips pointee comparison for that parameter. The text report explains why, and the JSON import includes the same explanation in `notes`. Even a null check or a `sizeof` reference prevents this exemption.

An incompatible reinterpretation of a typed native parameter gives `MEMORY_ROLE` and keeps the import unverified. The checker follows local aliases and chains of uniquely resolved direct calls, including helpers without an execution-environment argument. It tracks each parameter separately through reordered and recursive calls and checks for different record definitions across translation units. It still compares the declared record, so an independent layout mismatch takes precedence. Normal byte copies, qualifying casts and reads of a subobject do not by themselves change the declared pointee. This analysis cannot follow arbitrary pointer arithmetic, indirect calls or bodies outside the selected build.

Each inferred pointer conversion must reach a typed use. A null comparison or `sizeof` alone is insufficient. Passing the pointer through variadic arguments, erasing a pointer after arithmetic, or losing the type through a local alias leaves the import unverified.

The `$` signature checks a string argument before the wrapper runs, so it requires guest and native byte pointers even for an unused parameter. For `$`, `*` and `*~`, retained casts to wider scalars or records still require a compatible pointee. Conflicting typed uses remain unverified.

A retained conversion to a scalar pointer supplies the native pointee type. The checker compares category, size, alignment, signedness and applicable enum values, using actual compiler measurements for `ccac`. An ambiguous byte cast alone supplies no wider type. A byte length cannot override a wider typed access.

For raw integer offsets, the checker follows full-width conversions to `wasm_runtime_addr_app_to_native` and unchanged local aliases. The converted pointer must reach a typed use. A discarded cast, narrowing, conflicting pointees or an extra untyped conversion of the same offset leaves it unverified.

A typed facade describes a raw import only when every observed reference to that import is a direct call inside a recognized forwarding function. A direct bypass or an escaped function pointer leaves an erased pointer unverified. This conservative check includes callers in selected sources even when linking might discard them.

A wrapper can take a `void *` or byte pointer and cast it to a single record type. The checker follows explicit casts, implicit `void *` conversions in local initializers and typed call arguments, and unchanged typed locals. It then measures the record. A separate definition triggers `PRIVATE_RECORD_COPY`, a nonfatal warning. Waiving the warning leaves every layout check active. Conflicting casts, reassigned aliases and unexplained pointer uses remain unverified. A conversion back to `void *`, to a different pointee or to an integer invalidates the cast evidence. A validation helper that also reads the pointee cannot justify an independent cast. A typed guest facade may supply a trailing 32-bit `sizeof` argument for its final pointee when it has a complete, fixed-size object type.

The checker recognizes direct typed forwarding calls, including float and double arguments and a local result returned unchanged. A facade may discard a result with a bare call or an explicit `(void)` cast. The checker compares the original import’s result type with the linked Wasm result and keeps the facade’s typed pointer arguments for layout checks. A raw i32 import behind a pointer conversion needs a typed facade to verify the pointee. For wasm32 C variadic imports the final argument buffer requires a converted byte pointer. This checks the call shape only, leaving format strings and individual variadic values outside the check.

Missing native feature settings and unsupported GC references leave the native representation of `r` unverified. Signature syntax, numeric arguments, the execution environment and linked parameter types are still checked. Waiving `FEATURE_CONFIG` cannot hide those mismatches. Multiple linked results leave result lowering unverified while parameter checks continue.

### Registration evidence

C initializes an omitted `NativeSymbol.signature` to a null pointer. A linked check can use the direct scalar ABI in that case. An expression whose value is unknown gives `SIGNATURE_UNRESOLVED`. The checker still checks the environment, arity and independent numeric slots, so a waiver for the unknown signature cannot suppress a proven mismatch.

Registrations in local initializers inherit the surrounding branch or loop. A count guard must test the value passed to WAMR through conversions that preserve the count. Negation and narrowing cannot establish a positive count.

Calls inside fixed-size `sizeof` operands, unselected `_Generic` or `__builtin_choose_expr` branches, and unevaluated builtin arguments cannot establish a registration, an address translation or a bypass of a guest facade. Variable-length array bounds can still evaluate calls. General branch reachability is outside this check.

Writes through a getter result and escapes to unproved helpers invalidate the underlying `NativeSymbol` table, even when the getter is defined in another file. Calls through registration function pointers stay unresolved.

The checker can follow a full walk over a constant table, including a count assigned to an existing local and guards such as `count && !register(...)`. The index may be declared before the loop, and the condition can use `<` or `!=`. Direct module names, null-initialized table pointers, widened unsigned counts, table/count rows and proved forwarding calls are supported. Failure paths may use logging macros and leave by any return, break or forward cleanup jump. They must preserve registration operands, avoid labels and avoid calling other registration functions directly or through selected helpers. Partial loops, modified operands and unknown getters remain unverified.

Module names, symbol names and signatures are C strings, so their values end at the first zero byte. Unterminated or volatile arrays, writable external storage, observed writes and escapes through unproved readers leave the affected registration or signature unresolved. Use string literals or local constant arrays to make the metadata stable.

Registration counts retain the C conversions applied to direct constants, getter results and local variables. A getter’s count can fill a missing constant only when the same getter supplied the table and the count reached the call unchanged. A nonnegative signed count may be copied to an unsigned field of equal width if it fits the table. Narrowing and unrelated dynamic counts remain unverified.

The checker rejects volatile symbol tables, escaped or rewritten output parameters, ambiguous outputs, jumps and nonfinal returns in getters. These cases do not establish which entries reach registration.

Registration forwarders may chain across selected files, add pointer qualifiers or discard the result in a void wrapper. Every hop must pass all three original operands unchanged. Cycles and missing definitions stay unresolved.

An external registration helper receiving a table or getter result produces `PROVIDER_UNRESOLVED`. Include its definition in the native selection to establish forwarding.

`wasm_runtime_full_init` can supply a registration from a local `RuntimeInitArgs` or an unchanged alias. A known zero count means no registration. An unknown, reassigned or escaped initializer keeps provider discovery incomplete, even if the selection contains other static providers.

WAMR sorts the registered prefix of each symbol array in place. When different registrations share storage, the checker leaves a shorter view unverified if sorting a larger prefix can change its membership. A stable prefix remains checkable. Conflicting exact or underscore-alias matches in different callers have no assumed precedence.

A selection with zero providers gives `NO_COVERAGE` and leaves imports unverified (exit 2). `MISSING_PROVIDER` requires a complete registration set containing at least one provider.

On 32-bit x86, a nonzero `regparm` attribute or `-mregparm` default changes the argument locations expected by the wrapper. This gives `WRAPPER_ABI` and leaves the native call unverified. An explicit `regparm(0)` restores stack arguments for that wrapper.

Keep native scalar parameters for `i` slots 32 bits wide for portable wrappers. Narrow arguments remain unverified outside the supported Linux x86-64 calling convention. Even there, a guest and wrapper with different narrow signedness or Boolean interpretation need review because the checker cannot prove their runtime value range.

A helper call can establish the representation of a buffer even in a dead branch or when its result is ignored. The checker does not prove that validation runs or succeeds before use.

### Preprocessed sources and compiler options

Replay removes Clang process-statistics reports and compilation-database fragments, including their output destinations. Source language selection uses the `-x` setting in effect at the recorded input. A later `-x none` cannot change that input during replay. Use one source per entry. Commands listing additional C or C++ sources are rejected.

Probes use `__builtin_offsetof` and target character expressions for every input. They append no system headers, including for `-E -P` output and sources containing `#line` directives. The native discovery step recognizes `.i` inputs even when compiled with `-x c`.

Native preprocessed inputs can lose WAMR feature macros. Only registrations with reference-dependent `r` signatures receive a `FEATURE_CONFIG` finding for lost macros. The finding names the preprocessed inputs and accepts an exact import waiver. Conflicting macro definitions still produce a configuration error. Prefer the original native C commands when available. Both single- and double-dash `save-temps` and `save-stats` options are stripped. Explicit diagnostic output destinations are rejected. Vendor listing options remain untested, so use private build outputs when validating a new toolchain.

### MetaWare ARC and Windows build paths

Experimental `ccac` support targets little-endian ILP32 ARC. The checker runs `ccac -E` and `-dM` with `-Hnocopyr` to suppress the banner, adds declarations for the ARC intrinsics and asks Clang to analyze the preprocessed C using an Arm ILP32 target. It measures native wrapper scalar types, scalar pointees and record layouts by compiling the original source with `ccac`. Supported counts include integer literals, layout-independent enum constants, array lengths computed by dividing the array size by its element size and locals that hold such a value through a single assignment before use. Layout-dependent enum initializers and unknown bounds remain unresolved. This cannot prove the ARC calling convention or resolve arbitrary wrapper control flow.

A failed scalar measurement, including a parameter with an unnameable enum type, gives `WRAPPER_EVIDENCE` for the affected wrapper. Other wrappers still get measured. A `__CCAC__` macro without a value is sufficient to identify the compiler when its target settings also match.

For a Windows database replayed on Linux or WSL, explicitly map the source tree, toolchain paths and compiler executable to matching local files. The longest matching prefix wins. Windows drive prefixes match case-insensitively. POSIX paths retain case sensitivity. Mapping covers `-idirafter`, `-isysroot` and `-B` and preserves macro definitions and escapes. The database stays unchanged.

```sh
python3 main.py check --guest-db apps/build --guest-target camera \
  --wasm apps/build/camera.wasm --native-db firmware/build \
  --native-path-map 'C:/work=/mnt/c/work' \
  --native-path-map 'D:/mw/bin/ccac.exe=/opt/mw/bin/ccac'
```

Prefer entries with an `arguments` array. Use direct compiler invocations and absolute local paths. Check that any files referenced by build macros, generated headers or environment variables are available. The checker does not expand response files or rewrite macro values.

Windows path maps match complete directory components case-insensitively and preserve the original suffix, including when Unicode case folding changes the prefix length.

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

Probes declare their data before defining it to support Clang’s `-Wmissing-variable-declarations`. Diagnostic changes for enum bitfield initializers are confined to the generated code. Application warnings retain the recorded build policy.

### How measurements work

For both `check` and `layout`, Python appends constant expressions to temporary copies of the relevant C sources. It runs the recorded compilers in their build directories with the original target flags, defines and include paths. The probes compile to temporary objects. Python reads sizes, alignments, offsets, array lengths, scalar types, enum values and byte order directly from the objects. The JSON coverage counts include nested records in `guest_records_probed` and `native_records_probed`. `records_checked` counts complete parameter layout comparisons, including comparisons that found mismatches. A partial comparison can establish a mismatch without adding to that count.

A flexible array member has no fixed extent. The checker measures the record size and alignment, fixed fields, tail offset and element representation. If these agree, the unknown extent still leaves the comparison incomplete. A proven difference in the fixed part or element type takes precedence and gives exit 1.

`layout` skips native compiler version and target queries. It needs a driver that supports `-iquote`, `-c` and `-o`, with ordinary object data, eight-bit bytes and 64-bit `unsigned long long`. Every record probe uses `__builtin_classify_type` and `_Alignof`. Field measurements require `__builtin_offsetof` and `_Generic`. Arrays and nested or promoted members also use `__typeof__`, and arrays require `__builtin_types_compatible_p`. Named bitfields use initialized objects to measure occupied bits and bit order. Anonymous structs use the promoted member names. Flexible arrays remain unverified.

Bitfield measurements place the record’s required padding before the leading marker. The payload therefore covers exactly the object bytes even when alignment exceeds 64 bytes.

The checker rejects nonstandard Boolean bitfield widths. Conversion diagnostics are relaxed only inside generated bitfield initializers, preserving `-Werror` on application code.

`CHAR_SIGNEDNESS` reports plain `char` differences once per record definition pair in each app. Both scalars and arrays remain mismatches because values above 127 differ. For unsigned native `char`, use `-funsigned-char` in the guest, or share `unsigned char` or `uint8_t` fields. JSON lists additional imports under `also_affects`.

A macro defined after a declaration can replace the name of an enumerator or field in a later probe. Temporary probes undefine those identifiers after processing the original source, so they measure the declarations. Preprocessed compiler input already has its macros expanded.

An unsupported field category such as an atomic integer gives `LAYOUT_UNSUPPORTED` instead of a type mismatch. Any independent size or offset difference still fails the comparison.

Bit-precise C integers such as `_BitInt(17)` can occupy four bytes while preserving only 17 bits. The checker leaves their calling convention unverified. An address passed through a narrowing integer or a floating-point conversion cannot establish a full-width Wasm offset, including on a wrapper’s return path.

Enum comparisons first match exact names. For separately named definitions, each side drops its longest common prefix ending in `_`. Equal suffix sets, values, widths and signedness verify. Different values still fail. Equal values with unpaired suffixes stay unverified.

Embedded address evidence is scoped to the wrapper parameter and the full member path, including named nested unions. Converting `a->first.ptr` cannot establish a conversion for `a->second.ptr`, another argument with the same type or an unrelated local.

An embedded offset needs an observed full-width translation of the original member. Range validation alone, a narrowed intermediate, an ambiguous assignment or a write to the field leaves `LAYOUT_POINTER` unverified. Validation followed by a consistent full-width translation is supported.

A union member can represent a guest pointer as an unsigned 32-bit native offset when the wrapper explicitly converts that member. Active member selection remains unchecked.

For anonymous unions the compiler measures each promoted member through its enclosing record, including offsets, sizes and alignment for addressable members. The direct alternatives of a union start together. Fields inside a struct alternative keep their individual offsets. The checker pairs anonymous groups by their member names at each nesting level, so reordering alternatives is allowed. A membership mismatch includes the two group paths and field locations in JSON when both declarations are available. Missing group evidence or inconsistent starting offsets leave the record unverified.

A promoted pointer can have a different native offset name when the wrapper translates it and all other names agree. For example, `addr` can correspond to `addr_offset`. This rule cannot infer a pairing for multiple renamed members. Type, size, alignment and translation checks still apply.

Union payloads are checked for layout only. The probes use `__builtin_classify_type` to distinguish unions from structs. Members are matched by name and compared recursively, so reordering a union alone is harmless. `check` compares both member lists. `layout` can check only the guest-declared names. See `union_layout_only` and `union_member_coverage` on the record in JSON output. The checker does not prove which member is active.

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

## How the extractor works

Python coordinates compiler replay, probes, comparisons and reports. The [Clang and LLVM helper](utils/extractor/) evaluates full-width enum values and registration counts, maps nested C initializers to their fields, and reads import types from the linked module. The [native declaration tests](tests/compiler/test_native_ast.py) and [linked guest tests](tests/integration/test_api_e2e.py) cover constants wider than 64 bits and initializers with omitted braces.
