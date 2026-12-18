# WAMR C and Wasm compiler support

The [C++ helper](utils/extractor/) uses Clang to read C declarations, registration tables and wrapper bodies. LLVM reads the imports of a linked Wasm module. The [Python compiler modules](utils/compiler/) replay the compiler commands, generate temporary layout probes and read their results from object files. Probes require no target execution or debug information.

## Build the checker

On x86-64 Linux, use Python 3.10+, CMake 3.20+, a C++17 compiler for the Clang
helper and matching Clang and LLVM 18–21 development files.
On Ubuntu 24.04 the LLVM packages are `clang-18 llvm-18-dev
libclang-18-dev libclang-cpp18-dev`. Start at the repository root.

```sh
cd test-tools/struct-layout-checker
cmake -S utils/extractor -B build -DWAMR_LLVM_ROOT=/usr/lib/llvm-18
cmake --build build --parallel 2
export PATH="/usr/lib/llvm-18/bin:$PATH"
```

## Run the tests

Build the extractor as above and install wasi-sdk 29 at `/opt/wasi-sdk`,
WABT and multilib. Install `gcc-arm-none-eabi` and `binutils-arm-none-eabi`
to run the Arm GCC cross-compile test. With `wat2wasm`, GCC and host Clang on `PATH`, run these
commands in a Python virtual environment.

```sh
python3 -m pip install -r requirements.txt
python3 -m pytest -q tests
```
