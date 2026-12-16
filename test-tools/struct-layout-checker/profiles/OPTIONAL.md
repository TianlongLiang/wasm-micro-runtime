# Optional Linux configurations

These profiles check native registrations and wrapper prototypes in separate builds. Guest and memory compatibility remain unverified.

| Profile | Feature | Expected rows |
| --- | --- | --- |
| [Shared heap](linux-optional-shared-heap.json) | `WAMR_BUILD_SHARED_HEAP` | 2 |
| [Emscripten libc](linux-optional-libc-emcc.json) | `WAMR_BUILD_LIBC_EMCC` | 30 |
| [WASI threads](linux-optional-wasi-threads.json) | `WAMR_BUILD_LIB_WASI_THREADS` | 1 |
| [WASI-NN](linux-optional-wasi-nn.json) | `WAMR_BUILD_WASI_NN` and `WAMR_BUILD_WASI_NN_ONNX` | 7 |

After [setup](../README.md), run from the checker directory.

```sh
python3 tests/fixtures/optional_profiles.py --all
python3 main.py lint --profile profiles/linux-optional-libc-emcc.json
```

The script configures one feature per build and writes `build/optional/PROFILE/report.json`. Inspect `inventory_agrees`, `wrapper_status` and `findings`. Only `--refresh-inventory` rewrites the expected inventories. Review those diffs before accepting them.

For WASI-NN, point `ONNXRUNTIME_ROOT` at a Linux x86-64 SDK containing `include/onnxruntime_c_api.h` and `lib/libonnxruntime.so`. CI uses version 1.22.0. A missing SDK yields `DEPENDENCY_UNAVAILABLE` and zero coverage. Other inference backends and lib-rats require separate configurations.
