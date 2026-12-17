# Review guide for the WAMR C import and layout checker

The sample’s `env.configure_device` import has the same Wasm signature in both builds. Compiling just the host with `-fshort-enums` shrinks [`device_report`](samples/wasm-host-struct-consistent/shared/struct_inconsistent.h) from 48 to 40 bytes on x86-64. The checker traces the import to the C types on both sides and identifies which fields moved.

## Review the four implementation commits

Branch `dev/c-struct-layout-checker` starts at `main` commit `e14f7458`. The four implementation commits change 52 files with 4,429 additions and one deletion. The fifth commit adds only this guide.

| Commit | What to review | How to check it |
| --- | --- | --- |
| `f1791ff3` | The [WASI-NN return type](core/iwasm/libraries/wasi-nn/include/wasi_nn_types.h) had a trailing semicolon that split six guest declarations. This independent fix is the only change under `core/`. | Compile the ephemeral header as C11 using the command below. |
| `c6c9e9f7` | Follow the [guest call](samples/wasm-host-struct-consistent/wasm-app/main.c) into the [native wrapper](samples/wasm-host-struct-consistent/src/native_impl.c). The standalone sample enables short enums by default. | The [sample scripts](samples/wasm-host-struct-consistent/README.md) reproduce three guest errors on x86-64 and seven on x86-32. The sensor record passes on both. |
| `7f0463b6` | [Clang](test-tools/struct-layout-checker/extractor/native.cpp) reads the registration tables and C declarations. The [memory analysis](test-tools/struct-layout-checker/extractor/memory.cpp) tracks pointer use in the wrappers. [LLVM](test-tools/struct-layout-checker/extractor/wasm.cpp) reads the linked module’s imports. | Run the extractor tests in `tests/test_native_ast.py` and `tests/test_imports.py`. All 22 passed independently at this commit. |
| `d5c8490d` | Follow [import resolution](test-tools/struct-layout-checker/utils/bindings.py), [signature checks](test-tools/struct-layout-checker/utils/signatures.py) and [memory checks](test-tools/struct-layout-checker/utils/contracts.py) into the [field comparison](test-tools/struct-layout-checker/utils/compare.py). | Run the full suite and the matching and mismatched builds below. The [CMake target](build-scripts/runtime_lib.cmake) is opt-in. |

From the repository root, inspect the implementation without the review guide and check the guest header.

```sh
git log --reverse --oneline e14f7458..d5c8490d
git diff --stat e14f7458..d5c8490d
/opt/wasi-sdk/bin/clang --target=wasm32-wasi -std=c11 -x c -fsyntax-only \
  core/iwasm/libraries/wasi-nn/include/wasi_ephemeral_nn.h
```

## Reproduce the layout difference

Start with the [native table](samples/wasm-host-struct-consistent/src/native_impl.c). Both `process_report` and `configure_device` use `(*~)i`, which describes a pointer, a byte length and an integer result. Only the C declarations reveal the layout of the data behind each pointer.

Follow the [tool setup](test-tools/struct-layout-checker/README.md) to build the extractor and install the test dependencies. Run the suite from the checker directory, then switch to the sample to build its host and guest. [prepare_sample.py](samples/wasm-host-struct-consistent/prepare_sample.py) starts with matching flags. The checker's only entry point is [main.py](test-tools/struct-layout-checker/main.py).

```sh
python3 -m pytest -q tests
cd ../../samples/wasm-host-struct-consistent
python3 prepare_sample.py
cmake --build cmake_build/checker --target check_wamr_api
```

The matching build verifies three imports and two records. Change the native enum width and rerun the checker directly to see its exit code.

```sh
python3 prepare_sample.py --short-enums
python3 ../../test-tools/struct-layout-checker/main.py check \
  --native-db cmake_build/checker --wasm cmake_build/checker/main.wasm
```

Expect exit code `1` for `env.configure_device`. The other two imports still pass. Rerun `prepare_sample.py` without the flag to restore the matching build.

| Measurement in bytes | wasm32 guest | x86-64 host with short enums |
| --- | ---: | ---: |
| Record size | 48 | 40 |
| Width of `status` | 4 | 1 |
| Offset of `channel` | 32 | 29 |
| Offset of `calibration` | 40 | 32 |

## Interpret the Linux results

All 120 tests passed locally on LLVM 18, the version used by the [Ubuntu checker job](.github/workflows/compilation_on_ubuntu.yml). The [Linux tests](test-tools/struct-layout-checker/tests/test_linux.py) exercise two different scopes.

- **Linked guest check.** The build exposes 262 providers. The guest imports four functions, `env.clock`, `env.pthread_self`, `wasi_snapshot_preview1.fd_read` and `wasi_snapshot_preview1.sock_get_reuse_addr`. All four pass. Inspect how `fd_read` translates the guest’s 32-bit `buf_offset` into a native pointer.
- **Native lint.** The [socket setters](core/iwasm/libraries/libc-wasi/libc_wasi_wrapper.c) take a 64-bit `size_t` where the registration specifies `i32`. Both `sock_set_recv_buf_size` and `sock_set_send_buf_size` appear under two WASI module names. The test expects exactly four findings and exit code `1`. Those mismatches remain open.

The checker assumes the current C sources and trusted Clang compilation databases belong to the linked module. Missing declarations and ambiguous registrations produce exit code `2` for incomplete coverage. Runtime plugins, buffer bounds and pointer lifetimes remain outside the check.
