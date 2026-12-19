# Validate the checker against an embedded SDK

This example SDK combines typed guest wrappers, packed records and table-driven native registrations. The runner builds each guest and native library, runs the checker and compares the JSON report with the expected result. It runs no application code on the host or target.

| Path | Purpose |
| --- | --- |
| [run.py](run.py) | Command-line entry point. |
| [utils/](utils/) | Build inputs and validate JSON reports. |
| [shared/demo_types.h](shared/demo_types.h) | Shared packed records, including a bitfield record. |
| [guest/include/demo_api.h](guest/include/demo_api.h) | Raw Wasm imports and typed inline facades. |
| [guest/apps/](guest/apps/) | Guest applications for individual scenarios. |
| [native/](native/) | Native libraries, buffer validation helper and registration styles. |

The [review sample](../wasm-api-check-review/README.md) exercises additional pointer, enum, registration and generated-source cases. Both samples use the same [extractor selection rules](../../test-tools/struct-layout-checker/README.md#build-the-checker).

## Run the scenarios

Build the checker using its [setup instructions](../../test-tools/struct-layout-checker/README.md#build-the-checker). Install wasi-sdk and a host Clang 18–21. The 32-bit scenario also requires multilib development headers.

```sh
cd samples/wasm-api-check-findings
python3 run.py --wasi-cc /opt/wasi-sdk/bin/clang --native-cc clang-18
```

Each scenario prints `PASS` when the checker reports exactly the expected exit status and findings. The script itself returns zero only when every scenario passes. Expected mismatches and incomplete checks are successful scenarios when they report the specific problems below.

Use `-v` to inspect the JSON reports, or `--format json` for machine-readable results. `--build PATH` selects a build directory and accepts relative paths. Existing files are retained. Repeating a run rebuilds the scenario inputs.

| Scenario | Expected checker result |
| --- | --- |
| Main application | Exit 1 for `LAYOUT_ALIGNMENT` at `param[0].align`. The separate `PRIVATE_RECORD_COPY` warning identifies the mirror of `demo_job_t`. The other six imports verify. |
| Table registration | Exit 0 with eight providers from an immutable module/getter table. |
| Direct registration | Exit 0 with the same eight providers. |
| 32-bit native | Exit 2 for `sensor_set_gain` because its narrow parameter needs a supported calling-convention rule. |
| Different guest/native configuration | Exit 1 for the missing logging provider and the private mirror. |
| Bitfield record | Exit 0 with both the bitfield record and ordinary record checked. |
| Duplicate raw import | Exit 2 for the absent typed pointer facade. Equivalent declarations resolve without an ambiguity error. |
| libc import | Exit 0 for shared layouts. `calloc` has no shared record parameter and is skipped. |
| `-fstack-usage` guest | The same mirror mismatch as the main application. |
| `-flto` guest | The same mirror mismatch as the main application. |
| `-flto` native | The same mirror mismatch as the main application. |

The checker follows the byte-pointer cast in [vision.c](native/vision.c) and compares the record definitions. The packed guest record has alignment 1. The private copy has alignment 8 on Linux x86-64. `PRIVATE_RECORD_COPY` alone does not fail a run. The measured alignment mismatch does.

## Test MetaWare ccac manually

Pass `--ccac /path/to/ccac` or set `CCAC` to add ARC checks. The layout scenario measures `demo_rect_t` with ccac and wasi-sdk and expects exit 0. The native table-registration check expects eight providers and exit 2 for the narrow `sensor_set_gain` parameter. The main application has five verified imports, the same unverified narrow parameter and the mirror mismatch. The confirmed mismatch takes precedence, so the main check returns 1. The extra scenarios require a licensed compiler.

The [pytest integration test](../../test-tools/struct-layout-checker/tests/integration/test_findings_sample.py) runs the standard scenarios twice, checks their JSON results and confirms that existing files in the build directory survive both runs.
