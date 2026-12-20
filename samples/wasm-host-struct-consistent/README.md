# Wasm and native record layouts

This sample passes records from a wasm32 guest to WAMR native functions. `struct_consistent.h` uses fixed-width fields and explicit eight-byte alignment. Its `sensor_report` occupies 48 bytes on the tested x86-64 and x86-32 hosts. `struct_inconsistent.h` leaves alignment and enum representation to the compiler. Native `-fshort-enums` is enabled by default, while the guest uses SDK defaults.

```mermaid
flowchart LR
    G[Wasm guest writes record] -->|offset and byte length| W[WAMR converts pointer]
    W --> H[Host copies supplied bytes into native record]
    H --> R[Compare sizes and field values]
```

The guest imports `process_report`, `configure_device` and `print_int` from the host's `env` module. The registration signature `(*~)i` means a converted pointer, the following 32-bit byte length, and a 32-bit result. WAMR validates that memory range before entry. The sample additionally limits each copy to the supplied length and zero-fills the rest of the native record. Pointer conversion preserves bytes and does not rearrange fields.

## Directory layout

Use [build.sh](build.sh) and [run.sh](run.sh) for the runtime example, or [prepare_sample.py](prepare_sample.py) for the build-time checker. The Python build logic lives in [utils/](utils/). [src/](src/) contains the native host and its registration table. Both workflows use the [same guest build](wasm-app/build.sh) and compile the record definitions in [shared/](shared/).

## Run the example

Install CMake 3.14+, a native C compiler and wasi-sdk at `/opt/wasi-sdk` or set `WASI_SDK_PATH`. x86-32 additionally needs 32-bit compiler and libc development support, such as `gcc-multilib` on Ubuntu. No Python packages are required.

```sh
./build.sh --target X86_64
./run.sh --expect-mismatch
./build.sh --target X86_32
./run.sh --expect-mismatch
```

The scripts locate the sample directory themselves. Native build trees are `cmake_build/X86_64/` and `cmake_build/X86_32/`, and runnable files go in `out/`. A build without `--target` uses `cmake_build/auto/`. Existing output directories are retained. For a separate native build, use CMake's `-S` and `-B` options and run `struct_check -f /path/to/main.wasm`.

| GCC host with default short enums | Guest record size | Native record size | Guest errors |
| --- | --- | --- | --- |
| x86-64 | 48 | 40 | 3 |
| x86-32 | 48 | 32 | 7 |

`process_report` passes on both hosts. In `configure_device`, the one-byte native enum moves `channel` and `calibration` on x86-64. x86-32 also aligns `uint64_t` and `double` to four bytes, shrinking the nested record and moving six fields. Its seventh error is the record-size mismatch. Exact misplaced values can vary with the build.

The host prints `run() returned: 0 (PASS)` for agreement or a nonzero guest error count with `FAIL`. A successfully executed guest leaves process exit status zero, and `run.sh` checks the printed result. Host initialization, load and call errors return a failing process status.

To build matching natural layouts on x86-64, configure its CMake build tree with `-DWAMR_SAMPLE_SHORT_ENUMS=OFF`, rebuild, and run without `--expect-mismatch`. x86-32 still differs in natural alignment without short enums. Explicit packing alone cannot guarantee equal scalar widths, pointer meaning or byte order.

## Check the API during the build

Follow the [checker setup](../../test-tools/struct-layout-checker/README.md#build-the-checker) and put host Clang on `PATH`. Use wasi-sdk 29 at `/opt/wasi-sdk`, set `WASI_SDK_PATH` or pass `--wasi-sdk PATH`. Run from the sample directory.

```sh
python3 prepare_sample.py
cmake --build cmake_build/checker --target check_wamr_layout check_wamr_api
```

The [build helper](utils/build.py) writes the host and guest compilation databases and `main.wasm` to `cmake_build/checker/`. It defaults to Clang. Use `python3 prepare_sample.py --cc gcc` to build the host with GCC. Both CMake targets accept the [shared `WAMR_API_ARGS` list](../../test-tools/struct-layout-checker/README.md#cmake-integration). Use `WAMR_API_CHECK_ARGS` for the API target alone and `WAMR_API_LAYOUT_ARGS` for the layout target alone.

`check_wamr_layout` uses the two build compilers to measure shared records without running the guest or host. The checker discovers `sensor_report` and `device_report` from guest imports and probes them in [native_impl.c](src/native_impl.c). It skips the scalar-only `print_int` import. `check_wamr_api` also verifies registrations and wrapper declarations for all three imports. Both checks pass on the default x86-64 build.

In [main.c](src/main.c), `main` handles help and invalid arguments before calling `run_module`. This puts registration on every successful path through runtime setup. A successful help exit inside the setup function would leave the checker unable to establish registration.

To see the effect of a one-byte native enum, run the checker directly.

```sh
python3 prepare_sample.py --cc gcc --short-enums
python3 ../../test-tools/struct-layout-checker/main.py check \
  --native-db cmake_build/checker --wasm cmake_build/checker/main.wasm
```

Expect exit code `1` and differences for `env.configure_device`. On x86-64, the record shrinks from 48 to 40 bytes and the checker reports the changed width of `status` and offsets of `channel` and `calibration`. Run `python3 prepare_sample.py` again to restore the matching build.
