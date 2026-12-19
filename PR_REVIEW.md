# WAMR C import and layout checker

See the [build pipeline](#build-pipeline), [scans 13–15](#sequential-scans-13-to-15) and the [consolidated enhancement proposals](#potential-enhancements).

A C pointer passed to a wasm32 import appears as an `i32` in the linked module. That type tells the host nothing about the fields behind the pointer. The [checker](test-tools/struct-layout-checker/README.md) matches a linked wasm32 module to its C declarations and WAMR registrations, then asks the guest and native compilers to measure the records passed through those pointers.

In the [record layout sample](samples/wasm-host-struct-consistent/README.md), `env.configure_device` uses `(*~)i` for a converted pointer, a byte length and an integer result. Enabling `-fshort-enums` on the x86-64 host leaves that signature unchanged but changes how the host reads `device_report`.

| Measurement in bytes | wasm32 guest | x86-64 host with short enums |
| --- | ---: | ---: |
| Record size | 48 | 40 |
| Width of `status` | 4 | 1 |
| Offset of `channel` | 32 | 29 |
| Offset of `calibration` | 40 | 32 |

## Build pipeline

```mermaid
flowchart TD
    Guest[Guest build] --> Wasm[Linked wasm32 module]
    Guest --> GuestDB[Guest compilation database]
    Host[Native build] --> HostDB[Native compilation database]
    Wasm --> Imports[Read linked function imports]
    GuestDB --> GuestPP[Preprocess with guest compiler]
    HostDB --> HostPP[Preprocess with native compiler]
    GuestPP --> GuestC[Find guest declarations and typed wrappers]
    HostPP --> HostC[Resolve native registrations and wrappers]
    Imports --> Match[Match by module and import name]
    GuestC --> Match
    HostC --> Match
    Match --> ABI[Check signatures and pointer conversions]
    Match --> Probes[Compile temporary layout probes on both sides]
    Probes --> Compare[Compare records and fields]
    Compare --> Report[Text or JSON report and exit status]
    ABI --> Report
```

1. **Capture the build inputs.** Export compilation databases with `CMAKE_EXPORT_COMPILE_COMMANDS=ON`. Keep the sources, generated headers, compiler versions and configuration used for the linked application available. Use trusted databases because the checker runs their recorded commands.
2. **Discover declarations.** Each recorded build compiler selects its own headers and conditional declarations. Inputs already compiled as preprocessed C bypass expansion. The [Clang and LLVM helper](test-tools/struct-layout-checker/utils/extractor/) reads the imports that survived linking, C declarations, static `NativeSymbol` tables and wrapper bodies. A guest SDK can expose typed inline functions that forward to raw integer imports. The checker follows supported forwarding calls, registration getters and complete loops over immutable module tables.
3. **Check the call boundary.** The [API checks](test-tools/struct-layout-checker/utils/checks/) compare the linked Wasm parameter and result types with the guest declaration, registration signature and native wrapper. They account for the native execution environment argument, converted pointers, byte lengths and observed application-offset conversions.
4. **Measure shared records.** The [Python compiler modules](test-tools/struct-layout-checker/utils/compiler/) append constant expressions and initialized data to temporary source copies. Each build compiler emits an object. Python reads sizes, alignments, byte order, offsets, scalar widths, array extents, enum values and bitfield representations from the objects. Explicit LTO is disabled only for the probes. The probes need no linker, debug information, target hardware or emulator.
5. **Compare and report.** The [audit](test-tools/struct-layout-checker/utils/audit.py) compares nested fields, records the evidence for each import and keeps unrelated results when a record cannot be measured. Multiple applications in one invocation share native discovery and measurement while retaining separate guest configurations and reports.

## Choose a command

| Command | Inputs | Scope |
| --- | --- | --- |
| `check` | Linked Wasm, guest database and native database | Match linked imports, verify the C call boundary and compare reachable records. |
| `lint` | Native database | Check static native registrations and wrapper signatures without a guest. |
| `layout` | Linked Wasm, guest database and selected native source commands | Measure guest-named records without analyzing native registrations or wrapper behavior. |

Use `--guest-target` and `--native-target` to select CMake targets in a larger build. The native selection must include the definitions of the registration functions, getters, helpers and wrappers used by the application. Repeat `--guest-target` and `--wasm` in matching order for multiple apps. For records outside imported parameters, `layout --shared-header` selects named records defined in a guest header. An override such as `--native-source Message=src/messages.c` selects the native command for one record.

For example, this command checks two apps built in the same CMake tree against a single native build. Run it from the repository root with the corresponding build directories.

```sh
python3 test-tools/struct-layout-checker/main.py check \
  --native-db firmware/build --native-target runtime_lib \
  --guest-db apps/build --format json \
  --guest-target vision --wasm apps/build/vision.wasm \
  --guest-target sensor --wasm apps/build/sensor.wasm
```

## Run the sample

Follow the [build prerequisites](test-tools/struct-layout-checker/README.md#build-the-checker). These commands start at the repository root on x86-64 Linux with LLVM 18 and wasi-sdk installed.

```sh
cd test-tools/struct-layout-checker
cmake -S utils/extractor -B build -DWAMR_LLVM_ROOT=/usr/lib/llvm-18
cmake --build build --parallel 2
export PATH="/usr/lib/llvm-18/bin:$PATH"
cd ../../samples/wasm-host-struct-consistent
python3 prepare_sample.py --cc gcc
cmake --build cmake_build/checker --target check_wamr_layout check_wamr_api
```

The matching build verifies three imports and two record parameters. From the same sample directory, the following commands reproduce the four differences in the table above. The checker returns 1.

```sh
python3 prepare_sample.py --cc gcc --short-enums
python3 ../../test-tools/struct-layout-checker/main.py check \
  --native-db cmake_build/checker --wasm cmake_build/checker/main.wasm
```

The [embedded SDK sample](samples/wasm-api-check-findings/README.md) exercises typed wrappers, table-driven registration, bitfields, libc imports, release flags and intentional mismatches. Its runner checks each scenario's expected diagnostics and exit status.

## Integrate with CMake and CI

Enable `WAMR_CHECK_STRUCT_LAYOUT` to add the [CMake targets](build-scripts/runtime_lib.cmake). With no `WAMR_API_WASM`, `check_wamr_api` runs `lint`. Supplying a linked module switches it to `check`. Set `WAMR_API_GUEST_DB` when the guest commands are stored separately. Set `WAMR_API_LAYOUT_SOURCE` alongside the module to enable `check_wamr_layout`. Use `WAMR_API_DEPENDS` for build prerequisites and `WAMR_API_ARGS` for shared options. Each target appends its own list after the shared arguments. Put extra applications in `WAMR_API_CHECK_ARGS` and layout-only options such as `--shared-header` in `WAMR_API_LAYOUT_ARGS`. The [configuration example](test-tools/struct-layout-checker/README.md#cmake-integration) shows both targets in one build.

| Checker exit | Meaning |
| ---: | --- |
| 0 | The selected checks passed, including any explicit waivers. |
| 1 | At least one confirmed mismatch exists, even if other evidence is incomplete. |
| 2 | Input is invalid or evidence is incomplete, with no confirmed mismatch. |

Both CMake targets fail on either nonzero result. Use the CLI with `--format json` for per-import findings, field paths, expected and actual values, and coverage. Multi-app reports also include a `modules` array. [Waivers](test-tools/struct-layout-checker/utils/waivers.py) require an exact import, code, path and reason. Waived entries remain visible. A waiver cannot suppress a confirmed mismatch.

For `lint --format json`, the `providers` array shows the native wrapper, symbol table, signature, mode, location and status for each registration. Findings reference the same `provider_index` as the corresponding entry. The `imports` array is empty because this command has no guest input. Registration-wide findings still affect the exit code.

Use the `module.field` shorthand for simple waiver names. If either component contains a dot, keep the boundary explicit with `"import": {"module": "demo.port", "field": "read"}`. The checker rejects ambiguous strings and duplicate JSON keys.

## Scope and interpretation

- The checker supports C guests targeting wasm32. Native discovery supports Clang and compatible GCC builds. [Experimental MetaWare ARC support](test-tools/struct-layout-checker/README.md#metaware-arc-and-windows-build-paths) uses the recorded compiler for preprocessing and measurements and a compatible Clang data model for parsing.
- A separate native record definition can produce `PRIVATE_RECORD_COPY` even if its layout currently matches. The checker still compares the fields. The layout-only command cannot enumerate extra native fields that occupy padding.
- Union comparisons cover member layouts. Active member selection, buffer bounds, pointer lifetimes, dynamic plugins and the freshness of the supplied builds remain outside scope. Narrow integer parameters on unsupported calling conventions and ambiguous pointer roles stay unverified.

## Review of the squashed branch

The findings and counts below describe the baseline before the fixes. Each **Implemented** paragraph describes the checker’s current behavior.

This section reviews the six commits `e14f7458..e42620b1` against an earlier review of this checker. That review listed sixteen findings and ten enhancements, E1–E10. This review combined a code review of the extractor and the Python checks, the test suite, both existing samples and a run on a production firmware and its Wasm SDK. A [dummy SDK](samples/wasm-api-check-review/README.md) with neutral names reproduces every new item, so the items can be checked without access to that code base.

### Current results

The checker implements V1–V6, P1–P4 and C1–C11. The [review sample](samples/wasm-api-check-review/README.md) covers 17 regression scenarios and six controls with a host C compiler. Its optional `--ccac` run adds one regression and one control. The sample prints `FIXED` for each corrected scenario and `OK` for each control. The checker tests also cover items without a sample configuration, including union offsets, reference-feature waivers, getter counts, forwarding chains and CMake flags.

The sections below retain the original examples to explain each change. The application counts and timing in the baseline evaluation predate the fixes. Current checks on the public C examples do not establish outcomes or timings for another build.

### Baseline status of the earlier items

| Item | Status | Evidence |
| --- | --- | --- |
| E1. Generated, already preprocessed guest sources compiled with `-x c` | Fixed for `clang -E` output with line markers | On the firmware, 1,264 guest records were probed from message-ID logging sources. Output from `clang -E -P` still fails ([C7](#c7-generated-sources-without-line-markers)). |
| E2. Registration loops of the usual shape | Mostly fixed | Locals declared before the loop, an assigned count, a `count &&` guard, `goto`, `return 0` and `break` exits, and enum, `sizeof` and Zephyr `ARRAY_SIZE` bounds resolve, also under `ccac`. Unsafe variants stay dynamic. A logging macro in the failure branch and several harmless variants also stay dynamic ([C1](#c1-more-registration-loop-shapes)). |
| E3. WAMR forwarders recognized by meaning, not by path | Fixed | The checker ran from another WAMR checkout than the firmware's copy. A project forwarder called with constants resolves. Some variants do not ([C10](#c10-more-forwarder-shapes)). |
| E4. A `void *` parameter cast to a record | Fixed for explicit casts | The cast record is compared, and `PRIVATE_RECORD_COPY` names the copy. Implicit conversions ([C2](#c2-implicit-conversions-of-erased-pointers)) and scalar pointees ([C3](#c3-conversions-to-scalar-pointer-types)) are not followed. A cast whose result is passed on as `void *` is trusted ([V2](#v2-a-cast-is-trusted-when-its-result-is-passed-on-as-void-)). |
| E5. Unions | Fixed for named unions | 29 union cases and the firmware's event record pass. Anonymous unions stay unsupported ([C5](#c5-anonymous-unions)). |
| E6. Reviewed waivers | Fixed | One entry accepted the same embedded-address finding in all 19 apps. Unused, duplicate and malformed entries are reported. Findings without an import cannot be waived ([P4](#p4-feature_config-cannot-be-waived)). |
| E7. Exit 1 whenever a mismatch exists | Fixed | This also holds across modules and over waiver errors. |
| E8. Several apps in one run | Fixed | 19 apps took 2 min 5 s and 635 MB in one run. The earlier version needed about 70 s per app. Reports stay separate, and a broken app does not affect the others. |
| E9. Calls introduced by the compiler | Fixed | The `env.calloc` import that LTO creates from `malloc` and `memset` verifies against libc-builtin. |
| E10. Smaller items | Fixed, except as noted | A `_Bool` bitfield with a declared width other than 1 is rejected. The earlier example does not compile with Clang or GCC. Path maps match drive letters case-insensitively, keep `-D` values, map `-idirafter`, `-isysroot` and `-B`, and decode Windows quoting. Bitfield probes pass under `-Wconversion -Wsign-conversion -Werror`. `ccac` discovery accepts a `__CCAC__` without a value and isolates a failed wrapper measurement. `-save-stats` is dropped and `-save-temps` is rejected, but Clang's double-dash spellings pass through ([P3](#p3-clang-double-dash-side-outputs-leak-into-the-build-directory)). Helper validation is documented as representation evidence only. |
| Findings 1–16 | Fixed | LTO (1), the `ccac` route (2), the WASI socket signatures (3), target selection (4), facades with float arguments or a local result (5, 6), libc and variadic imports (7, 8), table-driven registration (9), release side outputs (11), bitfields and anonymous structs (12), helper evidence (13), the shared heap (14), duplicate raw declarations (15) and generated sources (16) work. Narrow integer parameters (10) stay unverified outside Linux x86-64, as documented. |

### Baseline evaluation on an embedded firmware and Wasm SDK

The guest side has 19 apps in one CMake tree, built with wasi-sdk, `-Oz -flto -fstack-usage` and message-ID logging. In that logging mode, a build step preprocesses each app source, replaces every log format string with a numeric ID and compiles the generated file with `-x c`. The native side is a Zephyr application built with MetaWare `ccac` for ARCv2 HS. Its compilation database was generated on Windows and used unchanged, with `--native-target` and `--native-path-map`. The local `ccac` is an older release than the one named in the database. The checker ran from this branch, not from the firmware's own copy of WAMR.

| Run | Result |
| --- | --- |
| `lint`, unchanged firmware | Exit 2 with 54 providers. The firmware's registration loop gives `PROVIDER_DYNAMIC`, because its failure branch logs through a macro ([C1](#c1-more-registration-loop-shapes)). |
| `check`, 19 apps, unchanged firmware | 42 of 287 imports verified. The other 245 are unverified because the registrations are incomplete. |
| `lint`, the loop's log statement removed or moved into a function | 160 providers. No signature mismatch. Eight narrow wrapper parameters stay unverified. |
| `check`, 19 apps in one run, same change | 218 imports verified, 22 mismatches and 47 unverified. 1,264 guest records probed and 38 record comparisons. |
| The same run with one waiver entry | 19 findings waived. Six apps exit 0. |
| One app built without message-ID logging | `MISSING_PROVIDER` for the log import. This is correct, because the guest and native configurations differ. `env.calloc` verifies. |
| One native service's wrappers rewritten with explicit casts | The four imports blocked by C2 are now compared. Three give more renamed-enumerator mismatches ([V5](#v5-renamed-enumerators-in-a-private-copy-give-a-false-mismatch)). One stops at anonymous unions ([C5](#c5-anonymous-unions)) and gets a path-spelling warning ([P2](#p2-the-same-header-reached-through-different-paths)). |

The 22 mismatches:

| Imports | Cause | Verdict |
| ---: | --- | --- |
| 6 | A wrapper casts a byte pointer to a private, unpacked copy of a packed shared record. The checker reports alignment 1 for the guest and 4 for the native copy. | Real. This is the defect from the earlier review, now measured instead of reported as a category mismatch. |
| 15 | Wrappers cast `void *` to a native service's copies of shared records. The enumerators use another prefix with the same values. One record also has two plain `char` arrays. | False for the enumerators ([V5](#v5-renamed-enumerators-in-a-private-copy-give-a-false-mismatch)). Correct but unhelpful for `char` ([P1](#p1-plain-char-signedness-needs-its-own-finding)). |
| 1 | An app declares an import by hand under the wrong module. | Real. The firmware's existing import check also catches it. |

The 47 unverified imports:

| Imports | Cause | Item |
| ---: | --- | --- |
| 19 | A record field holds a guest address that the native side forwards unchanged. | Intended. One waiver entry covers it. |
| 14 | A `void *` parameter converted implicitly to a record pointer. | [C2](#c2-implicit-conversions-of-erased-pointers) |
| 8 | Narrow native wrapper parameters. | Finding 10, a code change in the firmware |
| 5 | A pointer parameter that the production configuration does not use. | [C4](#c4-unused-pointer-parameters) |
| 1 | A `void *` parameter converted to a scalar pointer type. | [C3](#c3-conversions-to-scalar-pointer-types) |

### Reproductions and implemented changes

| ID | Severity | Summary | Sample |
| --- | --- | --- | --- |
| [V1](#v1-a-changed-getter-table-is-verified-against-the-original-wrapper) | Unsound | A table returned by a getter and changed before registration is verified against the original wrapper. | Yes |
| [V2](#v2-a-cast-is-trusted-when-its-result-is-passed-on-as-void-) | Unsound | A record cast is trusted when its result is passed on as `void *`. | Yes |
| [V3](#v3-registration-through-a-function-outside-the-database) | False mismatch | Registration through a function outside the database gives `MISSING_PROVIDER`. | Yes |
| [V4](#v4-a-native-selection-without-registrations-gives-exit-1) | False mismatch | A native selection without registrations gives `MISSING_PROVIDER` for every import. | Yes |
| [V5](#v5-renamed-enumerators-in-a-private-copy-give-a-false-mismatch) | False mismatch | Renamed enumerators in a private copy give `LAYOUT_ENUM`. | Yes |
| [V6](#v6-a-union-parameter-with-a-converted-member) | False mismatch, rare | A union parameter whose member the wrapper converts gives `LAYOUT_TYPE`. | No |
| [P1](#p1-plain-char-signedness-needs-its-own-finding) | Noise | Plain `char` signedness differs between wasm32 and Arm or ARC. | Yes |
| [P2](#p2-the-same-header-reached-through-different-paths) | Noise | The same header reached through `..` gives `PRIVATE_RECORD_COPY`. | Yes |
| [P3](#p3-clang-double-dash-side-outputs-leak-into-the-build-directory) | Side effect | Clang's `--save-temps` leaves probe files in the build directory. | Yes |
| [P4](#p4-feature_config-cannot-be-waived) | Blocks exit 0 | `FEATURE_CONFIG` on preprocessed native inputs cannot be waived. | No |
| [C1](#c1-more-registration-loop-shapes) | Blocks the firmware | A logging macro in the loop's failure branch disables the loop. | Yes |
| [C2](#c2-implicit-conversions-of-erased-pointers) | Coverage | Implicit `void *` conversions are not followed. | Yes |
| [C3](#c3-conversions-to-scalar-pointer-types) | Coverage | Conversions to scalar pointer types are not followed. | Yes |
| [C4](#c4-unused-pointer-parameters) | Coverage | An unused pointer parameter stays unverified. | Yes |
| [C5](#c5-anonymous-unions) | Coverage | Anonymous unions are not measured. | Yes |
| [C6](#c6-a-facade-that-passes-the-size-of-a-scalar-pointee) | Coverage | A facade that passes `sizeof` of a scalar pointee is not recognized. | Yes |
| [C7](#c7-generated-sources-without-line-markers) | Coverage | Generated sources without line markers fail every probe. | Yes |
| [C8](#c8-ccac-prints-its-banner-into-preprocessed-output) | Breaks `ccac` | `ccac -E` without `-Hnocopyr` prints a banner that Clang parses. | With `--ccac` |
| [C9](#c9-ccac-getter-counts-held-in-a-local) | Coverage, regression | A `ccac` getter that returns its count through a local is unresolved. | No |
| [C10](#c10-more-forwarder-shapes) | Coverage | Chained and some typed forwarders are not recognized. | No |
| [C11](#c11-cmake-targets-cannot-pass-the-options-a-firmware-needs) | Integration | The CMake targets cannot pass target, waiver or path-map options. | No |

Run the [review sample](samples/wasm-api-check-review/README.md) from the repository root. The runner prints `REPRODUCED` for baseline behavior and `FIXED` when the checker gives the expected result.

```sh
cd samples/wasm-api-check-review
python3 run.py --wasi-cc /opt/wasi-sdk/bin/clang --native-cc clang-18
```

#### V1. A changed getter table is verified against the original wrapper

```c
/* native/register_patch.c */
NativeSymbol *natives;
uint32_t count = get_port_natives(&natives);

/* Select an implementation at startup. Entry 1 is demo_app_port_get_name. */
natives[1].func_ptr = (void *)port_get_name_v2;   /* takes another record */
if (!wasm_runtime_register_natives("port", natives, count))
    return false;
```

The checker verifies `demo_app_port_get_name` against `port_get_name`, but WAMR calls `port_get_name_v2`. A write through a named table makes that table dynamic. A write through the pointer returned by a getter does not, because `touchedTable` and `tableName` in `native.cpp` ignore getter aliases. Two related paths are also missed:

- A defined helper that is not a forwarder can change the table it receives. `_registrations` in `bindings.py` looks up only named tables.
- `VisitCallExpr` returns for a call through a function pointer before it visits the arguments. A table passed to such a call is not marked, and a registration made through it is invisible. On its own, such a registration gives a false `MISSING_PROVIDER`.

**Implemented.** Writes through a getter result and escapes to unproved helpers invalidate the underlying `NativeSymbol` table, even when the getter is defined in another file. Calls through registration function pointers stay unresolved.

#### V2. A cast is trusted when its result is passed on as `void *`

```c
/* native/port.c */
int port_submit(wasm_exec_env_t exec_env, void *info, uint32_t size)
{
    if (!info || size != sizeof(demo_frame_info_t))
        return -1;
    return svc_store((const demo_frame_info_t *)info, size);   /* svc_store(const void *, uint32_t) */
}
```

The checker compares the guest record with `demo_frame_info_t` and verifies the import. The cast has no effect: `svc_store` receives `const void *` and reads the buffer with another layout. The same happens when a validating helper reads the pointer as another record, or when `memcpy` copies from the typed local into another record.

**Implemented.** A record cast followed by conversion to `void *`, a character pointer, another record pointer or an integer leaves the erased parameter unverified. A validation helper that also reads the pointee cannot justify an independent cast.

#### V3. Registration through a function outside the database

```c
/* native/register_extern.c: sdk_register_module comes from a prebuilt library. */
bool sdk_register_module(const char *name, NativeSymbol *natives, uint32_t count);

NativeSymbol *natives;
uint32_t count = get_port_natives(&natives);

if (!sdk_register_module("port", natives, count))
    return false;
```

With a named table, this gives `PROVIDER_UNRESOLVED`. With a table from a getter, the call is dropped without a finding, because `_registrations` in `bindings.py` checks only `call["table"]`. The registrations then count as complete, and every import of the module becomes `MISSING_PROVIDER`, exit 1.

**Implemented.** An external registration helper receiving a table or getter result produces `PROVIDER_UNRESOLVED`. Include its definition in the native selection to establish forwarding.

#### V4. A native selection without registrations gives exit 1

If the native selection contains no registration at all, every import becomes `MISSING_PROVIDER` and the run exits 1. Before this branch it exited 2. `_audit` in `audit.py` adds `NO_COVERAGE` "no static native providers", and `_check_module` does not count `NO_COVERAGE` as incomplete registrations. The usual cause is a wrong `--native-target` or a missing registration file, not a missing provider.

**Implemented.** A selection with zero providers gives `NO_COVERAGE` and leaves imports unverified (exit 2). `MISSING_PROVIDER` requires a complete registration set containing at least one provider.

#### V5. Renamed enumerators in a private copy give a false mismatch

```c
/* shared/port_types.h, included by the guest */
typedef enum { DEMO_PORT_SLOW = 0, DEMO_PORT_FAST = 1 } demo_port_speed_t;

/* native/svc_types.h, the native service's own copy */
typedef enum { SVC_PORT_SLOW = 0, SVC_PORT_FAST = 1 } svc_port_speed_t;
```

Since the checker follows casts to private copies (E4), it compares their enumerators by name. A copy that uses its own prefix always gives `LAYOUT_ENUM`, although the widths and values agree. On the firmware, this caused all 15 mismatches of one native service.

**Implemented.** Enum comparisons first match exact names. For separately named definitions, each side drops its longest common prefix ending in `_`. Equal suffix sets, values, widths and signedness verify. Different values still fail. Equal values with unpaired suffixes stay unverified.

#### V6. A union parameter with a converted member

```c
/* guest */
typedef union { uint32_t value; char *ptr; } demo_arg_t;
/* native */
typedef union { uint32_t value; uint32_t ptr; } demo_arg_t;
/* wrapper, registered as "(*)i" */
char *text = wasm_runtime_addr_app_to_native(inst, arg->ptr);
```

The same members in a struct verify, because the checker accepts a guest pointer field that the wrapper converts as an application offset. In a union they give `LAYOUT_TYPE`, because `compare.py` disables the offset rule for union members.

**Implemented.** A union member can represent a guest pointer as an unsigned 32-bit native offset when the wrapper explicitly converts that member. Active member selection remains unchecked.

#### P1. Plain `char` signedness needs its own finding

Plain `char` is signed on wasm32 and x86, and unsigned by default on Arm, AArch64 and ARC. A `char` array in a shared record therefore gives `LAYOUT_SIGNEDNESS` on those native targets, although both sides compile the same declaration. The finding is correct, because values above 127 differ. But it appears on every text field, gives no cause, and a waiver cannot accept a mismatch. On the firmware, it affected two name fields in five apps.

**Implemented.** `CHAR_SIGNEDNESS` reports plain `char` differences once per record definition pair in each app. Both scalars and arrays remain mismatches because values above 127 differ. For unsigned native `char`, use `-funsigned-char` in the guest, or share `unsigned char` or `uint8_t` fields. JSON lists additional imports under `also_affects`.

#### P2. The same header reached through different paths

`check_memory` in `contracts.py` decides that a record is a separate copy when the location strings differ. The same header reached as `app/../../sdk/include/types.h` on the native side and as `sdk/cmake/../include/types.h` on the guest side gives `PRIVATE_RECORD_COPY`. CMake often produces such paths. On the firmware, one wrapper rewritten with an explicit cast got this warning for the shared definition. The sample adds `-I native/../shared` before the usual include path.

**Implemented.** `PRIVATE_RECORD_COPY` compares resolved header paths in the mapped build directories and retains the source line and column. Symlinks and `..` components alone do not indicate a private copy.

#### P3. Clang double-dash side outputs leak into the build directory

`commands.py` drops `-save-stats` and rejects `-save-temps`, each with its `=` forms. Clang also accepts `--save-temps` and `--save-stats`. These spellings pass through, and the probe compiles leave `wamr_probe_<hex>.bc`, `.i`, `.s` or `.stats` in the build directory of the recorded command. GCC 15's `-fdiagnostics-set-output=` also passes through. It was not tested.

**Implemented.** Replay drops both single- and double-dash spellings of `save-temps` and `save-stats`, including `=` forms. Explicit diagnostic file destinations such as `-fdiagnostics-set-output=` are rejected before the compiler runs.

#### P4. `FEATURE_CONFIG` cannot be waived

A preprocessed native input loses WAMR's feature macros, and the checker adds one `FEATURE_CONFIG` finding without an import. Waivers require an import, so a native build that compiles generated `.i` files can never exit 0. This happens even when no registration uses an `r` (externref) signature, which `signatures.py` already checks for each registration.

**Implemented.** Lost preprocessor macros produce `FEATURE_CONFIG` only for registrations using `r`. The finding names the affected input and supports an exact import waiver. Conflicting macro definitions still produce a configuration error.

#### C1. More registration loop shapes

```c
#define DEMO_LOG_ERR(...)                          \
    do {                                           \
        if (demo_log_level >= 1)                   \
            demo_log_write(__func__, __VA_ARGS__); \
    } while (0)

for (uint32_t i = 0; i < MOD_NUM; i++) {
    const char *name = modules[i].name;

    count = modules[i].get_natives(&natives);
    if (count && !wasm_runtime_register_natives(name, natives, count)) {
        DEMO_LOG_ERR("cannot register %s", name);
        goto fail;
    }
}
```

Before the final exit, the loop matcher accepts only direct calls whose arguments are the module name or string literals. Logging macros, including Zephyr's `LOG_ERR`, expand to a statement block, so the whole loop gives `PROVIDER_DYNAMIC`. On the firmware, this one line hid 106 of the 160 providers. These shapes also stay dynamic:

- `return -1;` or `return;` as the exit;
- log arguments other than the name;
- the index declared before the loop;
- `modules[i].name` passed directly to the registration;
- `NativeSymbol *natives = NULL;` inside the loop;
- a `size_t` count, `== false`, or `i != MOD_NUM`;
- rows of `{name, table, count}` without a getter;
- a forwarder called inside the loop.

**Implemented.** Complete constant-table loops may use a predeclared index, `<` or `!=`, direct module names, a widened count, null-initialized table pointers, table/count rows or proved forwarding calls. A failed registration may run logging macros and leave by any return, break or forward cleanup jump. Mutated or escaped operands, jumps back into the loop and failure helpers that can register natives stay unverified.

The logging macro and direct logging controls in the review sample both expose all 11 providers.

#### C2. Implicit conversions of erased pointers

```c
int port_open(wasm_exec_env_t exec_env, void *cfg, uint32_t size)
{
    const demo_frame_info_t *info = cfg;   /* implicit conversion */
    ...
}

int port_read_info(wasm_exec_env_t exec_env, void *out, uint32_t size)
{
    ...
    return svc_read_info(out);             /* svc_read_info(demo_frame_info_t *) */
}
```

Only `VisitCStyleCastExpr` in `memory.cpp` records a cast. The two implicit forms above are idiomatic C and give `MEMORY_ROLE` "Erased native pointee has no single observed record type". With explicit casts (`-DDEMO_EXPLICIT_CASTS` in the sample), all three wrappers of this kind verify. On the firmware, this covered 14 unverified imports.

**Implemented.** Implicit `void *` conversions in local initializers and typed call arguments supply the same evidence as explicit record casts. Mixed pointees, reassigned locals and conversions that erase the type stay unverified.

#### C3. Conversions to scalar pointer types

A wrapper that receives `const void *` and passes it on as `const int16_t *` stays unverified, even with explicit casts. Record casts are limited to record pointees.

**Implemented.** A retained conversion to a scalar pointer supplies the native pointee type. The checker compares category, size, alignment, signedness and applicable enum values, using actual compiler measurements for `ccac`. An ambiguous byte cast alone supplies no wider type. A byte length cannot override a wider typed access.

#### C4. Unused pointer parameters

```c
int port_set_rate(wasm_exec_env_t exec_env, void *rate, uint32_t size)
{
#ifdef DEMO_PORT_HAS_RATE
    ...
#else
    return 0;
#endif
}
```

In the selected configuration, the native side does not access the memory, so there is no layout to compare. The checker reports `MEMORY_ROLE` unverified. On the firmware, this affected five imports.

**Implemented.** When a native pointer parameter has no references in the compiled wrapper, the checker verifies the call boundary and skips pointee comparison for that parameter. A text and JSON import note explains the absence of access. Even a null check or a `sizeof` reference prevents this exemption.

#### C5. Anonymous unions

```c
typedef struct {
    uint32_t kind;
    union {
        struct { uint8_t addr; uint8_t speed; } i2c;
        struct { uint32_t hz; uint8_t mode; } spi;
    };
} demo_bus_cfg_t;
```

The record gives `LAYOUT_UNSUPPORTED` "Promoted anonymous union members need independent union layout evidence". On the firmware, the records of two imports contain anonymous unions.

**Implemented.** For anonymous unions the compiler measures each promoted member through its enclosing record, including offsets, sizes and alignment for addressable members. Direct alternatives start together. Fields inside a struct alternative keep their individual offsets. The checker also compares nested layouts, following fields and total size. Missing group evidence or inconsistent starting offsets leave the record unverified.

#### C6. A facade that passes the size of a scalar pointee

```c
static inline int demo_app_port_set_gain(const uint32_t *gain)
{
    return (int)demo_port_set_gain((int32_t)(uintptr_t)gain, (int32_t)sizeof(*gain));
}
```

`records.cpp` accepts an extra `sizeof` argument only for a record pointee, so this facade is not recognized, and the checker falls back to the raw import.

**Implemented.** Typed guest facades may supply a trailing 32-bit `sizeof` for their last pointer’s complete, fixed-size object type. Variable-length, incomplete and mismatched types cannot establish a constant byte count.

#### C7. Generated sources without line markers

E1 detects preprocessed text by its `# 1 "` line markers. A generator that runs `clang -E -P`, or that emits `#line` directives, produces text without them. The probe then includes `stddef.h` a second time, and every record fails with `LAYOUT_EVIDENCE`. With two units of which one lacks markers, the false "conflicting guest C declarations" from the earlier review comes back. A native `-P` input also loses its feature macros without a `FEATURE_CONFIG` finding.

**Implemented.** Probes use `__builtin_offsetof` and target character expressions for every input. They append no system headers, including for `-E -P` output and sources containing `#line` directives. The native discovery step recognizes `.i` inputs even when compiled with `-x c`.

#### C8. `ccac` prints its banner into preprocessed output

```text
$ ccac -E demo.c
DesignWare ARC C/C++ Compiler W-2024.09 (build 002) (LLVM 17.0.7)
(c) Copyright 2013-2024 Synopsys Corporation
# 1 "demo.c"
```

Without `-Hnocopyr`, `ccac -E` writes its banner to standard output. Clang then parses the banner as C, and the run ends with `INPUT` "unknown type name 'DesignWare'". The firmware's commands contain `-Hnocopyr`, so the firmware run was not affected. With a stock driver, two of the three `ccac` scenarios of the [embedded SDK sample](samples/wasm-api-check-findings/README.md#test-metaware-ccac-manually) fail.

**Implemented.** The checker supplies `-Hnocopyr` for its own `ccac` preprocessing and macro queries. Recorded build flags and measurement commands remain unchanged.

#### C9. `ccac` getter counts held in a local

```c
uint32_t get_port_natives(NativeSymbol **natives)
{
    uint32_t n = sizeof(port_natives) / sizeof(port_natives[0]);

    *natives = port_natives;
    return n;
}
```

Under `ccac`, a count must not depend on the layout. The earlier version followed the local `n` to its initializer. This branch does not. It sets `count_needs_layout` and reports the getter as unresolved.

**Implemented.** A local getter count can be initialized or assigned once before use. Counts involving layout-dependent bounds, `_Generic`, `__builtin_choose_expr`, volatile reads, address escapes or multiple assignments remain unresolved for `ccac`.

#### C10. More forwarder shapes

These forwarder shapes are not recognized and give `PROVIDER_UNRESOLVED`:

- a forwarder that calls another forwarder;
- a module parameter typed `char *` instead of `const char *`, because the parameter types must match exactly;
- a forwarder that returns `void` and discards the result with a `(void)` cast.

**Implemented.** Registration forwarders may chain across selected files, add pointer qualifiers or discard the result in a void wrapper. Every hop must pass all three original operands unchanged. Cycles and missing definitions stay unresolved.

#### C11. CMake targets cannot pass the options a firmware needs

`check_wamr_api` and `check_wamr_layout` pass one `--wasm`, an optional `--guest-db` and the build directory as `--native-db`. The firmware run needed `--native-target`, one `--guest-target` per app, `--waivers`, `--native-path-map` and `--format json`. A firmware built on Windows also cannot run the Linux extractor in its own build.

**Implemented.** Both CMake targets append the list in `WAMR_API_ARGS`. Supply individual options and values as separate list elements. For a build hosted on Windows, use a Linux CI step with the matching compilers, build inputs and `--native-path-map`.

### Compiler and reporting details

- Tests that assemble WebAssembly text skip when `wat2wasm` is unavailable. Malformed binary tests still run.
- Set `WAMR_API_EXTRACTOR` to select a matching helper binary. It takes precedence over `PATH` and the local build.
- Every record probe uses `__builtin_classify_type` to distinguish structs from unions. The [compiler requirements](test-tools/struct-layout-checker/README.md#how-measurements-work) also describe the required field and array operations.
- Version 1 JSON keeps `imports` and `waived` arrays even when empty. Multiple apps have one `modules` entry per input even on native input errors. Each app counts reachable native records, while the top level counts shared work once. Unresolved native registrations affect every app. `layout` requires one module. Unexpected checker errors yield `INTERNAL_ERROR` and exit 2.
- Each extractor and compiler process has a 120-second timeout. Override it with `--timeout SECONDS` or set `WAMR_API_TIMEOUT`. The command-line value takes precedence and must be positive and finite.
- Probes declare their data before defining it to support Clang’s `-Wmissing-variable-declarations`. Diagnostic changes for enum bitfield initializers are confined to the generated code. Application warnings retain the recorded build policy.
- Windows path maps match complete directory components case-insensitively and preserve the original suffix, including when Unicode case folding changes the prefix length.

### Additional checks

#### Typed pointer use

Each inferred pointer conversion must reach a typed use. A null comparison or `sizeof` alone is insufficient. Passing the pointer through variadic arguments, erasing a pointer after arithmetic, or losing the type through a local alias leaves the import unverified.

#### Over-aligned bitfield records

Bitfield measurements place the record’s required padding before the leading marker. The payload therefore covers exactly the object bytes even when alignment exceeds 64 bytes.

#### Calls bypassing a facade

A typed facade describes a raw import only when every observed reference to that import is a direct call inside a recognized forwarding function. A direct bypass or an escaped function pointer leaves an erased pointer unverified. This conservative check includes callers in selected sources even when linking might discard them.

#### Macro shadowing in measurements

A macro defined after a declaration can replace the name of an enumerator or field in a later probe. Temporary probes undefine those identifiers after processing the original source, so they measure the declarations. Preprocessed compiler input already has its macros expanded.

#### Unknown field types

An unsupported field category such as an atomic integer gives `LAYOUT_UNSUPPORTED` instead of a type mismatch. Any independent size or offset difference still fails the comparison.

#### Registration count conversions

Registration counts retain the C conversions applied to direct constants, getter results and local variables. A getter’s count can fill a missing constant only when the same getter supplied the table and the count reached the call unchanged. A nonnegative signed count may be copied to an unsigned field of equal width if it fits the table. Narrowing and unrelated dynamic counts remain unverified.

#### Review runner and build artifacts

The [review sample](samples/wasm-api-check-review/README.md) checks that replay actually measures native records and detects new side files without removing existing build artifacts.

#### Getter output safety

The checker rejects volatile symbol tables, escaped or rewritten output parameters, ambiguous outputs, jumps and nonfinal returns in getters. These cases do not establish which entries reach registration.

#### Runtime initialization

`wasm_runtime_full_init` can supply a registration from a local `RuntimeInitArgs` or an unchanged alias. A known zero count means no registration. An unknown, reassigned or escaped initializer keeps provider discovery incomplete, even if the selection contains other static providers.

#### Parameter-specific embedded offsets

Embedded address evidence is scoped to the wrapper parameter and the full member path, including named nested unions. Converting `a->first.ptr` cannot establish a conversion for `a->second.ptr`, another argument with the same type or an unrelated local.

#### Registration storage and lookup order

[WAMR retains and sorts the supplied symbol array in place](core/iwasm/common/wasm_native.c). Suppose a table initially contains `z` and `a`. Registering both entries sorts them to `a` and `z`. A registration sharing the first entry can therefore refer to a different symbol than its initializer suggests. The checker reports `TABLE_DYNAMIC` for an unstable prefix and keeps independently established registrations. When different callers can provide the same lookup, including an underscore alias, the checker leaves the choice unresolved.

Module, symbol and signature names follow C string termination rules. The checker tracks writes and escapes to the storage behind names and signatures before binding providers. Mutable external storage, a missing terminator and volatile storage cannot establish a stable value.

#### Raw application offsets

A cast of the result of `wasm_runtime_addr_app_to_native` counts only if the offset preserves its full width, the pointer reaches a typed consumer and all observed conversions of that parameter agree. A discarded cast cannot justify a later read through an erased pointer. The [pointer tests](test-tools/struct-layout-checker/tests/checks/test_pointer_inference.py) cover narrowing, alias writes and conflicting uses.

#### Call boundaries and incomplete feature settings

Unknown reference settings leave the representation of `r` unverified. The checker continues checking signature syntax, numeric positions, the execution environment and unrelated import types. Multiple linked results also leave the parameter checks active. An explicit waiver for a lost macro therefore cannot accept a proven numeric mismatch.

On 32-bit x86, the [runtime trampoline](core/iwasm/common/arch/invokeNative_ia32.s) pushes arguments onto the stack. Nonzero `regparm` settings require a different convention and produce `WRAPPER_ABI`. On Linux x86-64, equal-width narrow arguments with different signedness or Boolean interpretation remain unverified because the checker cannot prove the values passed by the guest.

### Follow-up scans of `8af1eb5d`

Three independent reviews examined the same revision, including discovery, compiler replay, registrations, memory contracts, layouts, reports, samples and CI. The table distinguishes the original behavior from the checks now exercised by the regression suite. Two reviews independently reproduced the string case.

| Round | Reproduction | Current result and controls |
| --- | --- | --- |
| 4 and 5 | Register a wrapper taking `char *p` as `($)i`. Reading `*(unsigned *)p` passed even though `(*)i` reported a width difference. | The [linked tests](test-tools/struct-layout-checker/tests/integration/test_api_e2e.py) exercise `$`, `*` and `*~`. Byte reads pass. A proven wider scalar or incompatible record fails. Conflicting casts stay unverified. A string still needs a byte-compatible guest argument when the wrapper ignores it. |
| 4 | A Clang command with `-fproc-stat-report=FILE` appended probe statistics to the build’s report. A compilation-database fragment destination could also receive extra files. | [Replay tests](test-tools/struct-layout-checker/tests/compiler/test_commands.py) measure a real record and check both empty and populated output directories. They also cover a generated input compiled with `-x c` followed by `-x none`. The checker now honors the language at the source and rejects additional C inputs. |
| 5 | Casting `msg->ptr` to an unsigned byte before translation changed address `0x1234` to `0x34`, yet the checker reported the field as verified. | Raw parameters and embedded fields share the [full-width origin check](test-tools/struct-layout-checker/utils/extractor/memory.cpp). Narrow casts, unstable aliases, writes, conflicting uses and validation alone cannot establish an embedded translation. A range check followed by a full-width conversion passes. |
| 6 | Both declarations use an eight-byte record with its second field at offset four. The wrapper casts the pointer to a different record and reads a field at offset eight. The matching declarations originally hid this access. | The [pointer tests](test-tools/struct-layout-checker/tests/checks/test_pointer_inference.py) check direct casts, local aliases and one resolved helper, including helper definitions in another translation unit. Incompatible reinterpretations give `MEMORY_ROLE` and exit 2. Independent layout or length mismatches still give exit 1. Qualifier changes, ordinary byte copies and unrelated subobject addresses remain valid. |

The checker can identify the representation of an embedded address without proving that the pointed-to object has a compatible layout. It also cannot establish arbitrary indirect calls, runtime bounds, branch reachability or the contents of external services. The [enhancement list](#potential-enhancements) describes ways to extend that coverage.

### Sequential scans 7 to 9

Each review started independently after the previous reviewer finished. The reviewers covered build integration, compiler replay, C and Wasm extraction, registration and import matching, memory evidence, layout comparisons, diagnostics, waivers, tests and samples. The table gives the starting revision and a reproducible observation for each completed review.

| Round | Starting revision | Observation | Current behavior |
| --- | --- | --- | --- |
| 7 | `60b8e60f` | A compiler conditional chooses an `i64` wrapper for the build, but the extractor’s predefined macros choose `i32`. With `(i)i` the check passed. With `(I)I` it reported a mismatch. | The [recorded Clang driver](test-tools/struct-layout-checker/utils/compiler/clang.py) preprocesses guest and native sources. The extractor sees the selected declarations. The first signature fails and the second passes. The [driver tests](test-tools/struct-layout-checker/tests/compiler/test_commands.py) also check forced includes, feature settings, header locations and guest import attributes. |
| 8 | `286c75c4` | A wrapper passes a record through an intermediate helper to a reader that casts it to a larger record. Calling the reader directly produced an incomplete result. Adding a forwarding function caused a pass. | The [helper analysis](test-tools/struct-layout-checker/utils/checks/bindings.py) follows each pointer through uniquely resolved calls. Both forms give `MEMORY_ROLE` and exit 2. The [tests](test-tools/struct-layout-checker/tests/checks/test_pointer_inference.py) include argument permutations, cycles, helpers without an environment, runtime-prefixed names, separate translation units and differing header configurations. |
| 8 and 9 | `286c75c4` and `70a32824` | A `void` facade calls an imported `int raw(unsigned)` and ignores the return. The linked result is correctly `i32`, but the checker reported a `void` versus `i32` mismatch. | The [guest tests](test-tools/struct-layout-checker/tests/integration/test_sdk_guest.py) cover a bare call and an explicit `(void)` cast. Both keep the pointer’s layout and use the imported result for lowering. A linked `i64` result with a signature requiring `i32` still fails. Conflicting raw declarations stay unresolved. |

The compiler selection issue can also arise within one LLVM release series. In a linked wasm32 test, Clang 21.1.4 selected a guest `char *` declaration while Clang 21.1.8 selected `int *` from the same source. Both lower to `i32`. The original check passed against a native `int *`. Preprocessing with the guest build compiler exposed the width and alignment differences and produced exit 1.

Additional checks during these reviews found three related cases.

- **GCC signedness.** The [release tests](test-tools/struct-layout-checker/tests/integration/test_release_builds.py) compare a signed guest `char` with native builds using `-fno-signed-char`, `-funsigned-char` and later overrides. Equivalent flags now give the same verdict. Opposite signedness on a narrow parameter yields `WRAPPER_NARROW` and exit 2.
- **Offset precision.** An `unsigned _BitInt(17)` can occupy four bytes and still lose the upper 15 bits of a wasm32 address. [Incoming offsets](test-tools/struct-layout-checker/tests/checks/test_pointer_inference.py) and [returned offsets](test-tools/struct-layout-checker/tests/integration/test_libc_allocations.py) must retain at least 32 integer bits. A floating-point intermediate cannot prove this. [Bit-precise argument and result types](test-tools/struct-layout-checker/tests/compiler/test_native_ast.py) require an explicit ABI model and remain unverified.
- **Header selection.** The checker omits `-P` from replay so internal preprocessing retains source locations. A [header-only field difference](test-tools/struct-layout-checker/tests/integration/test_layout_scope.py) still gives exit 1. This cannot restore locations erased from an already generated input.

Helper traversal follows direct parameter mappings and uses a visited set for each original wrapper pointer. It can reject an incompatible access several calls away. Positive evidence for a buffer length still comes from the signature, the wrapper or one resolved helper. Missing definitions, indirect calls and arbitrary transformations limit what the checker can observe.

### Sequential scans 10 to 12

Three independent reviewers examined the same clean revision, `4c9860d0`, one after another. Each covered command replay, C and Wasm extraction, registration, signatures, memory evidence, layout measurement, reporting, waivers, tests, samples and build integration. Reviewing the same revision let the later reviewers reproduce findings independently. Rounds 11 and 12 both identified the scalar enum case.

| Round | Reproduction | Current behavior |
| --- | --- | --- |
| 10 | An old-style C definition declares a local `float x` but takes a promoted `double` from the caller. The checker accepted WAMR code `f` and rejected `F`. | The [extractor](test-tools/struct-layout-checker/utils/extractor/records.cpp) uses Clang’s promoted parameter type for the call. [Linked guest and lint tests](test-tools/struct-layout-checker/tests/integration/test_api_e2e.py) cover both signatures with GCC and Clang. A prototyped `float` still uses `f`. [Integer tests](test-tools/struct-layout-checker/tests/compiler/test_native_ast.py) also cover `unsigned short`, `char` and `_Bool`. |
| 11 | A C declaration named `named_api` with `__asm__("api")` links as `env.api`. Lookup by the C identifier lost the declaration. | [Guest tests](test-tools/struct-layout-checker/tests/integration/test_sdk_guest.py) exercise direct calls, typed facades and bypassing calls. An explicit `import_name` takes precedence over a label. The label takes precedence over the C identifier. An explicit `import_module` selects the module independently. |
| 12 | A record contains `char path[sizeof(__FILE__)]` and an unsigned field. The native compiler saw `native.c` and built a 16-byte record. The guest compiler saw an absolute path and built a 48-byte record. Replaying both absolute paths produced a false pass. | [Command replay](test-tools/struct-layout-checker/utils/compiler/commands.py) keeps the mapped source argument separately from the resolved file identity. [Linked and layout-only tests](test-tools/struct-layout-checker/tests/integration/test_release_builds.py) now find the width and offset changes. They cover `__FILE__`, `__BASE_FILE__`, relative paths and symlinks. [Header tests](test-tools/struct-layout-checker/tests/compiler/test_probe_driver.py) compare probe spellings with compiler output. |
| 11 and 12 | The guest sends `MODE_ON=1` while a native wrapper tests for `MODE_ON=2`. Both declarations use an `i32` slot. | The default check still verifies the calling representation. The optional [scalar enum check](test-tools/struct-layout-checker/utils/checks/compare.py) reports `SCALAR_ENUM` at the parameter or result and exits 1 for a proven value change. |

Follow-up testing found two additional ways to count calls incorrectly.

- A registration inside a local initializer can be guarded by a branch or loop. The [registration tests](test-tools/struct-layout-checker/tests/compiler/test_native_ast.py) distinguish a direct initializer from a conditional one. A positive-count guard must test the same count through lossless conversions. Negation or truncation leaves the registration incomplete.
- An unevaluated call cannot establish a provider or [embedded address conversion](test-tools/struct-layout-checker/tests/checks/test_pointer_inference.py). It also cannot bypass an otherwise valid guest facade. The checker distinguishes fixed-size `sizeof`, unselected generic associations and unevaluated builtin arguments from active calls, including evaluated variable-length array expressions. This does not prove reachability through arbitrary control flow.

#### Check scalar enum values

Add `--check-scalar-enums` to `check` when matching enumerator meanings are part of the API contract. In CMake append this flag to `WAMR_API_CHECK_ARGS` for a linked check. No option is needed for enum fields in shared records.

```sh
python3 test-tools/struct-layout-checker/main.py check \
  --native-db host --guest-db guest --wasm guest/app.wasm \
  --check-scalar-enums --format json
```

The extra comparison applies when both selected C types are enums at the same parameter or result position. It uses the field comparison rules for renamed prefixes. A proven value change gives exit 1. Equal value sets with names that cannot be paired give exit 2. Ordinary integers and mixed enum/integer pairs retain their standard ABI checks. The JSON import lists compared paths in `scalar_enums`. Each app reports their count in `coverage.scalar_enums_checked`.

### Sequential scans 13 to 15

Three fresh reviewers examined the same clean revision, `516d5668`, one after another. Each covered the CLI, compilation databases, compiler replay, C and Wasm extraction, registration, ABI checks, shared memory and layout comparisons, reports, waivers, samples, CMake and CI. Rounds 13 and 15 independently exposed different problems in anonymous aggregate handling.

| Round | Reproduction | Current behavior |
| --- | --- | --- |
| 13 | Reversing two anonymous unions inside a named union changed their traversal numbers. All four fields had the same names, types and offsets on both sides, yet the checker reported four membership mismatches. | The [comparison](test-tools/struct-layout-checker/utils/checks/compare.py) identifies each union and alternative by the names of the fields it contains. Reordering equivalent alternatives passes. Moving a field between groups remains a mismatch. JSON identifies the membership paths and the source fields when both declarations are available. |
| 13 | An assignment inside `sizeof(table[0].signature = "(I)i")` marked a static symbol table as modified. Removing the expression restored the provider. | The [registration tests](test-tools/struct-layout-checker/tests/compiler/test_native_ast.py) and [memory tests](test-tools/struct-layout-checker/tests/checks/test_pointer_inference.py) pair evaluated and unevaluated operations. The extractor visits the selected C expression before collecting writes, escapes, count changes, translations and pointer casts. Evaluated variable-length array bounds still count. |
| 14 | The guest declared an unsigned 16-bit count and the native record used an unsigned 32-bit count. Both ended in `unsigned char bytes[]`. Rejecting the whole probe left only an incomplete result. | [Linked and portable checks](test-tools/struct-layout-checker/tests/integration/test_layout_scope.py) measure the fixed fields, record size and alignment, tail offset and element type. A proven difference gives exit 1. The tail extent remains unverified even when all measured properties agree. |
| 15 | A union contains an anonymous struct with two integers and a 64-bit alternative. The two integers occupy offsets zero and four. Requiring all three fields to start together rejected this valid layout. | The [extractor](test-tools/struct-layout-checker/utils/extractor/records.cpp) retains the path from each promoted field through its enclosing alternatives. The [probe](test-tools/struct-layout-checker/utils/compiler/layouts.py) checks each alternative’s start, then compares every field offset. The [GCC and Clang fixtures](test-tools/struct-layout-checker/tests/integration/test_compiler_layouts.py) include nested groups, reordered alternatives, changed types and swapped fields. |

#### Example of a nested union

```c
struct Payload {
    union {
        struct { int a; int b; };
        long long both;
    };
};
```

On the tested targets, `a` and `both` start at zero, `b` starts at four and the enclosing record occupies eight bytes. Reordering the two alternatives preserves this layout. Swapping `a` and `b` changes the offsets associated with their names. These checks establish layout only. Runtime selection of the active member remains outside the check.

For a promoted embedded address, the guest and native names can differ. When one unmatched guest pointer corresponds to one translated native offset and all other names agree, the checker uses that pairing before sorting the alternatives. The [regressions](test-tools/struct-layout-checker/tests/integration/test_compiler_layouts.py) include names that sort on either side of a second field and controls without a translation.

#### Additional findings during verification

- **Local type names.** A wrapper declared an eight-byte local `struct Packet` with the same name as a four-byte file-scope record. An appended probe measured the outer type and accepted the wrapper. The [linked tests](test-tools/struct-layout-checker/tests/integration/test_api_e2e.py) now require incomplete evidence for out-of-scope tags and typedefs. The [vendor adapter tests](test-tools/struct-layout-checker/tests/integration/test_ccac.py) cover local scalar aliases and enum names.
- **Signature initialization.** C zero-initializes omitted symbol signature fields. The checker now treats positional and designated omissions like an explicit null signature. A linked scalar call can still be checked. Native lint alone reports `MISSING_SIGNATURE`.
- **Unknown signatures and waivers.** A nonconstant signature remains `SIGNATURE_UNRESOLVED`. The checker still verifies the execution environment, arity and independent numeric parameter and result slots. The [waiver tests](test-tools/struct-layout-checker/tests/integration/test_waivers.py) confirm that accepting the unknown signature cannot turn a proven width or result mismatch into a pass.

#### Reading partial results

`records_checked` counts completed parameter layout comparisons, including comparisons that found mismatches. A record with an unknown tail extent can produce a confirmed mismatch and still contribute zero completed comparisons. Read the findings alongside `guest_records_probed`, `native_records_probed` and the exit code. In `layout`, `NO_COVERAGE` means no complete shared record comparison was available. An independent mismatch still takes precedence.

### Pipeline integration

1. Export the release guest and native compilation databases. Preserve generated sources, headers, toolchains and the linked Wasm artifacts for the selected configuration.
2. Select the native target containing registrations, definitions, helpers and wrappers. Use `--native-path-map` to relocate native inputs or compiler paths on a Linux CI worker.
3. Pair each app’s `--guest-target` with its `--wasm` and request `--format json`. Native discovery and measurements are shared across the selected apps.
4. Keep reviewed import exceptions in the waiver file. Confirmed mismatches remain active. Both CMake targets fail on either nonzero checker exit.
5. Interpret exit 1 as a confirmed mismatch and exit 2 as incomplete evidence. Check the coverage and field paths before removing any application-specific assertions.

### Reproduce the checks

Build the matching extractor using the [checker instructions](test-tools/struct-layout-checker/README.md#build-the-checker). Run the following commands from the repository root with the toolchain on `PATH`.

```sh
python3 -m pytest -q test-tools/struct-layout-checker/tests
python3 samples/wasm-api-check-findings/run.py --native-cc clang-18
python3 samples/wasm-api-check-review/run.py --native-cc clang-18
```

The [embedded SDK sample](samples/wasm-api-check-findings/README.md) checks 11 standard scenarios, including deliberate mismatches. The [review sample](samples/wasm-api-check-review/README.md) distinguishes baseline and corrected outcomes. Its runner exits 1 on `CHANGED`, while the integration test also rejects a return to baseline behavior. Both runners accept `--ccac` for testing a licensed compiler. The test driver exercises the command interface and ILP32 measurements without establishing the behavior of a particular ARC release.


## Potential enhancements

This list consolidates the proposals from all fifteen scans. The first table describes implemented improvements. The remaining tables cover open proposals and how to test them. Related suggestions share a row when the same tests can establish their behavior.

### Improvements already implemented

| Area | Current behavior | Regression coverage |
| --- | --- | --- |
| Shared offset analysis | Raw parameters and embedded members use the same full-width source tracking. The extractor distinguishes range validation, translation, field writes and incomplete conversions. | Direct and aliased offsets, nested unions, separate parameters, narrowing, conflicting conversions, validation-only and validation followed by translation. |
| Consistent pointer checks | `*`, `*~` and `$` retain incompatible typed accesses. The wrapper’s declared type remains independently checked when a cast or a chain of direct helpers changes how the bytes are read. | Compiled scalar and record reads, ambiguous casts, byte-only controls, reordered and recursive helper arguments with and without an environment, and different definitions compiled from the same header. |
| Build compiler selection | The compiler recorded for each source controls preprocessing. The GCC adapter keeps both positive and negated plain-character options in order. | Driver-specific definitions, different Clang versions, forced headers, shared-header selection, generated inputs, signed and unsigned builds. |
| Guest result handling | Typed facade parameters describe shared memory while the raw imported result determines call lowering. | Implicit and explicit discards, incompatible linked results, conflicting declarations and changed pointer arguments. |
| Scalar enum semantics | `check --check-scalar-enums` compares enumerators for matching enum parameters and return types. | Equivalent renamed constants, changed values, uncertain names, ordinary integer arguments and mixed reports where a mismatch takes precedence. |
| C calling conventions and import names | Old-style definitions use promoted call types. Explicit import names and assembly labels identify linked declarations and their uses. | Promoted integers and floating-point parameters, prototyped controls, explicit module names, labels, typed facades and raw bypasses. |
| Registration and call evidence | Local initializers retain their guards. Registration, string and memory visitors exclude unevaluated operations. Omitted signature fields use C zero initialization. Independent numeric checks survive signature waivers. | Conditional and direct initializers, transformed counts, selected and unselected assignments and casts, compiler builtins, variable-length arrays and unknown signatures beside numeric mismatches. |
| Nested anonymous aggregates | Preserve each field’s enclosing unions and alternatives. Compare group membership independently of source order, follow one unambiguous translated field rename and report the two membership paths on disagreement. | Matching, reordered and changed anonymous unions and nested structs across GCC and Clang. Controls include changed grouping, adjacent fields, explicit casts and missing translations. |
| Partial layout measurements | Keep provable header and element differences visible even when an array extent is unknown. Reject measurements that would resolve a local declaration to a different file-scope type. | Fixed-prefix differences, changed element signedness and matching flexible records. Same-name record tags, typedefs and local scalar names have independent negative tests. |
| Source spelling | Preprocessing and measurement retain the mapped source token, quoted include directory and original file identity for probes. | Equivalent and different path lengths, symlinked inputs, relative and absolute source names, filename macros and sibling headers. |
| Replay safety | The driver filters known statistics and compilation-database outputs, preserves the input’s language selection and rejects additional C inputs. | Empty and populated report directories, existing artifacts, suffixless generated inputs, joined and separate `-x` switches, forced includes and trailing language resets. |
| CMake target selection | `WAMR_API_ARGS` remains common. `WAMR_API_CHECK_ARGS` and `WAMR_API_LAYOUT_ARGS` let the two targets coexist with different inputs. | Generated command boundaries and paths with spaces, plus a two-app API check alongside a single-app shared-header check. |
| Native lint and waivers | JSON lint results identify each provider and its verdict. Exact waivers distinguish module and field boundaries. | Verified, mismatched and waived providers, ambiguous dotted names across apps, invalid and unused rules, and confirmed mismatches. |

### Highest priority for release builds

| Proposal | What it would add | How to validate it |
| --- | --- | --- |
| Licensed ARC compiler and hardware CI | Run matching and deliberately incompatible release builds with an installed MetaWare compiler. Keep simulated driver results separate. | Run both SDK samples, then exercise representative registrations and wrappers on the target. Record the compiler release, target settings and any skipped hardware checks. |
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
| Dedicated SDK smoke checks | Make the two SDK runners individually visible in CI alongside the existing pytest integration coverage and CMake sample. Separate Clang, GCC, simulated driver and optional licensed compiler results. | Require the expected diagnostics and exit status for every intentional defect. Reusing a build must preserve unrelated artifacts. Do not count a skipped compiler as a pass. |
| Strict standalone review runner | Offer an opt-in mode that fails when a fixed case returns to `REPRODUCED`. Preserve the current comparison mode for historical branches. | Force one fixed scenario back to baseline. The strict run should fail, while the default run should identify the baseline. Both must fail on `CHANGED`. |
| Registration discovery diagnostics | Report discovered and rejected tables separately from wrapper and layout coverage. Include the caller, getter, count and reasons such as escapes, mutable metadata, changing sort prefixes and ambiguous aliases. | Check complete and partial selections and missing external forwarders. An unresolved registration must not be counted as a proved missing provider. |
| Waiver match details | Show the rule identity and every affected app, import or lint provider index in a structured summary. Retain the original finding, reason and waiver scope. | Test one rule across two apps, repeated provider names, warnings beside mismatches, invalid rules and unused entries. A waiver must never change a confirmed mismatch to a pass. |
| App-specific waiver selection | Let a rule optionally select a particular guest target or module artifact. Preserve the existing invocation-wide meaning of a rule without a selector. | Use the same module, field, code and path in two apps. Waive one app and check that the other remains incomplete. Reject ambiguous selectors, unused rules and any attempt to waive a mismatch. |
| Text lint inventory | Offer a detailed text view of native providers with index, module, field, table, wrapper, signature, location and status. Keep the concise summary available for CI. | Compare every text entry with the JSON provider inventory, including verified, waived and duplicate entries. |
| Layout coverage totals | Count verified, mismatched, incomplete and skipped imports and record comparisons separately. Distinguish shared-header roots from records reached through imports. | Combine a scalar-only import, a missing declaration, matching and mismatched records, an unmeasurable record and an extra header. Reconcile the totals with the individual JSON entries. |
| Multi-app CMake selection | Accept paired lists of application modules and guest targets directly in CMake. Track each artifact as a build dependency while keeping `layout` scoped to one module. The existing CLI and `WAMR_API_CHECK_ARGS` already accept explicit pairs. | Configure two apps with different flags and paths containing spaces. Verify ordering, rebuild dependencies, missing files and rejection of unequal list lengths. |
| Invocation time budget | Add an optional deadline shared across compiler processes, extractor calls, probe retries and multiple apps. Keep the per-process limit available. | Run slow commands concurrently and force a probe retry. Preserve completed findings, report unfinished work and ensure a confirmed mismatch still determines the exit status. |
| Compilation database diagnostics | Identify the database, entry index, source, unsupported compiler launcher and offending option or property. Distinguish missing fields, malformed argument vectors, option operands resembling source files and ambiguous multiple inputs. | Feed missing directories, non-string arguments, compiler launchers, incomplete option pairs, forced includes and multiple sources. Require a stable JSON input error and exit 2 for unsupported entries. Keep valid operands paired with their options. |
| Compiler launchers and response files | Support recognized `ccache` and `sccache` launchers and expand trusted response files using the build driver’s quoting and path conventions. Apply the normal option checks to the expanded command. | Compare with direct commands for spaced paths, quoted definitions, nested files, missing inputs, cycles, multiple sources and output flags. Unsupported or ambiguous expansions should give an input error before compiler execution. |
