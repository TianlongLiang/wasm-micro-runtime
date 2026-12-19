# Reproduce the checker review items

This dummy SDK exercises the sample cases from the [checker review](../../PR_REVIEW.md#review-of-the-squashed-branch). One guest application calls a native "port" module through typed facades. The native library is compiled in several configurations, and each configuration models one pattern found in a real embedded code base. The runner builds everything, runs the [checker](../../test-tools/struct-layout-checker/README.md) and compares each result with the behavior described in the review. No application code runs.

| Path | Purpose |
| --- | --- |
| [run.py](run.py) | Command-line entry point. |
| [utils/scenarios.py](utils/scenarios.py) | Configurations, current results and expected results after a fix. |
| [shared/port_types.h](shared/port_types.h) | Records that both sides include. |
| [guest/include/port_api.h](guest/include/port_api.h) | Raw Wasm imports and typed facades. |
| [guest/apps/app_port.c](guest/apps/app_port.c) | The guest application. |
| [native/port.c](native/port.c) | One native wrapper per item, each marked with its ID. |
| [native/svc_types.h](native/svc_types.h) | A native service with its own copies of the shared types. |
| [native/register_*.c](native/) | Registration styles: direct calls, a table-driven loop, a changed getter table and an external helper. |

## Run

Build the checker as described in its [README](../../test-tools/struct-layout-checker/README.md#build-the-checker). Install wasi-sdk and a host Clang 18–21. Run the following commands from the repository root.

```sh
cd samples/wasm-api-check-review
python3 run.py --wasi-cc /opt/wasi-sdk/bin/clang --native-cc clang-18
```

Add `--ccac /path/to/ccac` to include C8, which needs a licensed MetaWare compiler. Add `-v` to print every checker report.

Each line starts with a state from the table below.

| State | Meaning |
| --- | --- |
| `REPRODUCED` | The checker still behaves as described in the review. |
| `FIXED` | The checker now gives the expected result after a fix. |
| `OK` | A control case behaves as expected. Controls show the pattern that the checker already handles. |
| `CHANGED` | The result matches neither. Inspect it with `-v` and update the review or the scenario. |

The script returns 1 only if a line says `CHANGED`. A build or input error returns 2. A successful run prints 17 `FIXED` and six `OK` lines. With `--ccac`, expect 18 `FIXED` and seven `OK` lines.

## Items

| ID | Configuration | Baseline result | Expected result |
| --- | --- | --- | --- |
| V1 | [register_patch.c](native/register_patch.c) replaces one entry of the table returned by a getter before registering it. | `demo_app_port_get_name` is verified against the original wrapper. | `TABLE_DYNAMIC` leaves the affected import unverified. |
| V2 | `port_submit` casts to a record and passes the result on as `const void *`. The service reads it with another layout. | Verified against the cast type. | `MEMORY_ROLE` stays unverified because the next parameter erases the type. |
| V3 | [register_extern.c](native/register_extern.c) registers through a helper that is not in the database. | `MISSING_PROVIDER`, exit 1. | `PROVIDER_UNRESOLVED` for both the unresolved helper and the affected import, exit 2. |
| V4 | The native selection contains no registration at all. | `MISSING_PROVIDER` for every import, exit 1. | `NO_COVERAGE` and `PROVIDER_UNRESOLVED`, exit 2. |
| V5 | `port_configure` casts to the service's copy of the record, whose enumerators use another prefix with the same values. | `LAYOUT_ENUM` mismatch. | Matching suffixes and values verify, with the `PRIVATE_RECORD_COPY` warning only. |
| P1 | The native library is built with `-funsigned-char`, as on Arm and ARC targets. The shared record has a `char` array. | `LAYOUT_SIGNEDNESS` mismatch with no hint at the cause. | One `CHAR_SIGNEDNESS` mismatch per record with guidance on compiler flags and explicit byte types. |
| P2 | The native compiler finds the shared header through `native/../shared`. | `PRIVATE_RECORD_COPY` warning for the same definition. | No warning. |
| P3 | The native commands use `--save-temps`. | Clang left `wamr_probe_*` files in the native build directory. | Native records are measured without new probe files. Existing artifacts are preserved. |
| C1 | [register_loop.c](native/register_loop.c) logs through a macro that expands to `do { ... } while (0)`. | `PROVIDER_DYNAMIC`, no providers. | 11 providers, as with the plain call in the control. |
| C2 | Wrappers convert `void *` to a record pointer implicitly: in a local's initializer or in a call argument. | `MEMORY_ROLE` unverified. | Verified, as with the explicit casts in the control (`-DDEMO_EXPLICIT_CASTS`). |
| C3 | `port_map_points` converts `void *` to `int16_t *`. | `MEMORY_ROLE` unverified, even with explicit casts. | Verified as an `int16_t` array. |
| C4 | `port_set_rate` ignores its pointer in this configuration. | `MEMORY_ROLE` unverified. | Verified with an import note explaining that the native side does not access the pointee. |
| C5 | `demo_bus_cfg_t` contains an anonymous union. | `LAYOUT_UNSUPPORTED`. | Verified with offset, alignment, enclosing size and recursive member checks. |
| C6 | The facade of `demo_app_port_set_gain` passes `sizeof(*gain)` for a `uint32_t` pointee. | The facade is not recognized. `MEMORY_ROLE` unverified. | Verified. |
| C7 | A build step runs `clang -E -P` and compiles the result with `-x c`. | Every guest record probe fails with `LAYOUT_EVIDENCE`. | Verified, as with line markers in the control. |
| C8 | The `ccac` commands lack `-Hnocopyr`. | `INPUT`: Clang parses the compiler banner in the preprocessed text. | Lint passes, as with `-Hnocopyr` in the control. |

The [review](../../PR_REVIEW.md#review-of-the-squashed-branch) explains the baseline behavior and the current checks. It also lists items without a scenario here.
