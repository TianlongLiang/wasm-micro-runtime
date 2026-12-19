# Reproduce the checker review items

This dummy SDK exercises the items from the [checker review](../../PR_REVIEW.md#review-of-the-squashed-branch). Guest applications call a native "port" module through typed facades. The native library is compiled in several configurations, and each configuration models one pattern found in a real embedded code base. The runner builds everything, runs the [checker](../../test-tools/struct-layout-checker/README.md) and compares each result with the behavior described in the review. The checker is a build-time static analysis tool, so no application code runs. All names are invented for this sample.

| Path | Purpose |
| --- | --- |
| [run.py](run.py) | Command-line entry point. |
| [utils/scenarios.py](utils/scenarios.py) | Configurations, current results and expected results after a fix. |
| [utils/build.py](utils/build.py) | Compiles both sides and writes the compilation databases. |
| [shared/port_types.h](shared/port_types.h) | Records that both sides include. [port_item.h](shared/port_item.h) is a template header that it includes twice. |
| [guest/include/port_api.h](guest/include/port_api.h) | Raw Wasm imports and typed facades. |
| [guest/apps/app_port.c](guest/apps/app_port.c) | A guest that calls all 16 imports. [app_name.c](guest/apps/app_name.c) imports one function for the registration items. |
| [native/port.c](native/port.c) | One native wrapper per item, each marked with its ID. |
| [native/helper.c](native/helper.c) | The buffer check helper and the native service. |
| [native/svc_types.h](native/svc_types.h) | The service's own copies of the shared types. |
| [native/svc_wide.c](native/svc_wide.c) | A service file built with another definition of a shared record. |
| [native/register_*.c](native/) | One registration style per file. [register_direct.c](native/register_direct.c) is the plain form. |

## Run

Build the checker as described in its [README](../../test-tools/struct-layout-checker/README.md#build-the-checker). Install wasi-sdk and a host Clang 18–21 or GCC. Run the following commands from the repository root.

```sh
cd samples/wasm-api-check-review
python3 run.py --wasi-cc /opt/wasi-sdk/bin/clang --native-cc clang-18
```

Add `--ccac /path/to/ccac` to include the two scenarios that need a licensed MetaWare compiler. Add `-v` to print every checker report. Use `--build DIR` to select another build directory. Set `WAMR_API_EXTRACTOR` to test another extractor build.

Each line starts with a state from the table below.

| State | Meaning |
| --- | --- |
| `REPRODUCED` | The checker still behaves as described in the review. |
| `FIXED` | The checker now gives the expected result after a fix. |
| `OK` | A control case behaves as expected. Controls show the nearest form that the checker already handles. |
| `SKIPPED` | The native compiler cannot build this configuration. Only the `-m32` scenario is optional. |
| `CHANGED` | The result matches neither. Inspect it with `-v` and update the review or the scenario. |

The script returns 1 only if a line says `CHANGED`. A build or input error returns 2. At the historical reviewed commit `f510a3d56`, a run prints 32 `REPRODUCED` and 10 `OK` lines, or 34 `REPRODUCED` and 10 `OK` with `--ccac`. A complete run after the fixes is expected to print 32 `FIXED` and 10 `OK`, or 34 `FIXED` and 10 `OK` with licensed `ccac`. An unavailable optional `-m32` configuration can print `SKIPPED`. The historical review used Clang 18 and GCC 13 and obtained the same states. V14 needs a native target whose `long` is 64 bits wide.

The [checker integration tests](../../test-tools/struct-layout-checker/tests/integration/test_review_sample.py) run all host scenarios and fail on either `REPRODUCED` or `CHANGED`. A second fixture combines C12, C13 and C14 with a 256-term macro and requires the alignment mismatch to remain visible alongside all 17 providers.

## Items

IDs continue the numbering of the earlier review. V items are wrong verdicts, C items are coverage gaps and P items concern the replay of build commands. `MEMORY_ROLE` is the checker's code for a pointer parameter whose C type it could not determine.

The table preserves the historical failures alongside the acceptance criteria. The [current evidence rules](../../test-tools/struct-layout-checker/doc/evidence.md) describe the fixes and remaining limits. In particular, selected const readers preserve tables, pointer-type checks reject mutable escapes, operands require one unambiguous reaching value and earlier successful exits make registration conditional. A failed registration may return false or jump to cleanup. Initialization checks may share a proved failure label. Registration helpers may log failures, count guards may test truth, and immutable local row pointers and harmless trace statements are accepted in complete array loops. A getter's constant status return is ignored only with a count output parameter.

Pointer-value logging, braced field reads, unique local assignments and recognized clearing calls preserve typed evidence. Typed byte copies and helper definitions can reveal incompatible layouts. A unique record cast retains independent layout checks when its role is unresolved. Anonymous record identities include their enclosing declaration, and root alignment fails only when the native requirement is greater. The private-copy exceptions in V17 stay unverified and accept waivers. An unproved embedded offset in V18 gives `LAYOUT_POINTER`.

Incomplete registrations set each linked import's JSON `provider_complete` flag to false and defer provider-specific ABI and layout verdicts, including for a known table. Guest facade bypass findings name the caller and source position. Boolean native results against Wasm `i32` remain unverified and suggest `int32_t`. Replay removes known dependency, trace and profiling outputs and accepts reviewed assembler-only options. Unknown forwarded switches and unreviewed `ccac -H` options are rejected. Disposable probes preserve readable objects under LLVM output, LTO and whole-program flags. `ccac -flto` preprocessing remains unsupported. Licensed-toolchain checks and validation on the original embedded build remain separate from this sample.

| ID | Configuration | Result at reviewed commit | Required result after fixes |
| --- | --- | --- | --- |
| V7 | [register_entry.c](native/register_entry.c) replaces one entry of a getter's table through `NativeSymbol *entry = &natives[0]`. | `demo_app_port_get_name` is verified against the original wrapper. | Unverified, as with the indexed write in the control. |
| V8 | [register_count.c](native/register_count.c) computes a count and then excludes the terminator row with `count -= 1`. | The checker uses 1 as the count. The import is verified against the earlier table. | The later table provides the import. The result is a mismatch as in the control, or unverified. |
| V9 | [register_select.c](native/register_select.c) calls a two-output getter and then calls another one conditionally. | Verified against the table of the conditional call. | Unverified. |
| V10 | [register_global.c](native/register_global.c) keeps the table and count in file-scope variables that another function assigns. | Verified against the assigned table. | Unverified. |
| V11 | [register_early.c](native/register_early.c) returns between two registrations of the same name. | Verified against the second table. | Unverified. |
| V12 | `port_push` copies its typed parameter into a record with another layout with `memcpy`. | Verified. | A mismatch or unverified. |
| V13 | `port_report` passes a `void *` to a typed helper. [svc_wide.c](native/svc_wide.c) is compiled with a wider definition of the record. | Verified against the wrapper's definition. | Unverified. |
| V14 | [port_item.h](shared/port_item.h) is included twice with another element type. Both expansions contain an unnamed record at the same location. The guest `long` has 4 bytes and the native one has 8. | `demo_app_port_read_total` is verified. | A layout mismatch. |
| V15 | [register_wrapped.c](native/register_wrapped.c) registers through a wrapper around a function that is not in the database. | `MISSING_PROVIDER`, exit 1. | `PROVIDER_UNRESOLVED`, exit 2. |
| V16 | `port_read_frame` uses a packed private copy with the same size and offsets. `port_get_time` takes a `uint64_t *` on a native target that aligns it to 4 (`-m32`, `ccac`). | `LAYOUT_ALIGNMENT` mismatch, guest 4 or 8 and native 1 or 4. | Verified. The guest alignment also satisfies the lower native one. |
| V17 | `port_configure`, `port_set_mode` and `port_set_window` use private copies with a count sentinel in the enum, a 32-bit integer in place of the enum and other field names. | `LAYOUT_ENUM`, `LAYOUT_TYPE` and `LAYOUT_FIELD` mismatches, exit 1. | No mismatch. A warning or an unverified result that a waiver can accept. |
| V18 | `port_send` receives a record with an embedded guest pointer. The native record stores a 32-bit offset, and a helper translates it. | `LAYOUT_TYPE` mismatch. | No mismatch. Verified as in the control, where the wrapper translates the offset, or `LAYOUT_POINTER` unverified. |
| C12 | [register_lookup.c](native/register_lookup.c) also passes each getter's table to a function that searches it for a name. | `TABLE_DYNAMIC` for both tables, no providers. | Lint passes with 17 providers. |
| C13 | [register_loop.c](native/register_loop.c) logs a failure through a macro that checks its format string with 128 terms. | `PROVIDER_DYNAMIC`, no providers. | Lint passes, as with the short macro in the control. |
| C14 | `port_enqueue` and `port_apply_ops` check their buffer with a helper that prints the pointer with `%p` in its error message. | `MEMORY_ROLE` unverified. The alignment difference of `port_enqueue` is not reported. | The difference is reported, and the record array is verified, as in the controls. |
| C15 | `port_setup` reads fields of the typed pointer in a braced initializer. | `MEMORY_ROLE` unverified. | Verified, as with the assignments in the control. |
| C16 | `port_get_stats` assigns the typed pointer after the checks. `port_read_stats` clears the record with `memset`. | `MEMORY_ROLE` unverified. | Verified, as in the controls. |
| C17 | [register_helper.c](native/register_helper.c) registers through a helper that logs the failure, tests the count for truth, converts the result with `? :` or wraps the call in a statement macro. | `PROVIDER_UNRESOLVED` or `PROVIDER_DYNAMIC`. | Lint passes. |
| C18 | The loop names the row first, or logs a trace line before the call. | `PROVIDER_DYNAMIC`, no providers. | Lint passes. |
| C19 | [register_getter.c](native/register_getter.c) uses a getter that returns a status code, or one local pointer for two named tables. | `PROVIDER_UNRESOLVED`. | Verified. |
| P5 | The native commands contain `--write-user-dependencies -MF deps.d`, or `-Humake` with `ccac`. | The replay writes dependency files into the build directory. | No new files. |
| P6 | The native commands contain `-Wa,--fatal-warnings`. | `INPUT`, exit 2. | Lint passes. |

The [review](../../PR_REVIEW.md#review-of-the-squashed-branch) explains the cause of each item and proposes a fix. It also lists items without a scenario here.
