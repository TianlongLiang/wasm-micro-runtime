# WAMR C import and layout checker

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
    GuestDB --> GuestC[Find guest declarations and typed wrappers]
    HostDB --> HostC[Resolve native registrations and wrappers]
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
2. **Discover declarations.** The [Clang and LLVM helper](test-tools/struct-layout-checker/utils/extractor/) reads the imports that survived linking, C declarations, static `NativeSymbol` tables and wrapper bodies. A guest SDK can expose typed inline functions that forward to raw integer imports. The checker follows supported forwarding calls, registration getters and complete loops over immutable module tables.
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

Enable `WAMR_CHECK_STRUCT_LAYOUT` to add the [CMake targets](build-scripts/runtime_lib.cmake). With no `WAMR_API_WASM`, `check_wamr_api` runs `lint`. Supplying a linked module switches it to `check`. Set `WAMR_API_GUEST_DB` when the guest commands are stored separately. Set `WAMR_API_LAYOUT_SOURCE` alongside the module to enable `check_wamr_layout`. Use `WAMR_API_DEPENDS` for build prerequisites.

| Checker exit | Meaning |
| ---: | --- |
| 0 | The selected checks passed, including any explicit waivers. |
| 1 | At least one confirmed mismatch exists, even if other evidence is incomplete. |
| 2 | Input is invalid or evidence is incomplete, with no confirmed mismatch. |

Both CMake targets fail on either nonzero result. Use the CLI with `--format json` for per-import findings, field paths, expected and actual values, and coverage. Multi-app reports also include a `modules` array. [Waivers](test-tools/struct-layout-checker/utils/waivers.py) require an exact import, code, path and reason. Waived entries remain visible. A waiver cannot suppress a confirmed mismatch.

## Scope and interpretation

- The checker supports C guests targeting wasm32. Native discovery supports Clang and compatible GCC builds. [Experimental MetaWare ARC support](test-tools/struct-layout-checker/README.md#metaware-arc-and-windows-build-paths) uses the recorded compiler for preprocessing and measurements and a compatible Clang data model for parsing.
- A separate native record definition can produce `PRIVATE_RECORD_COPY` even if its layout currently matches. The checker still compares the fields. The layout-only command cannot enumerate extra native fields that occupy padding.
- Union comparisons cover member layouts. Active member selection, buffer bounds, pointer lifetimes, dynamic plugins and the freshness of the supplied builds remain outside scope. Narrow integer parameters on unsupported calling conventions and ambiguous pointer roles stay unverified.
