# WAMR C import and layout checker

Check a linked wasm32 module against the C sources for its guest and WAMR host.
The checker matches function imports to static `NativeSymbol` registrations,
checks the signature and C wrapper, then compares the types and layouts of
shared data. Clang reads each side with its own target and build flags.

## Directory layout

| Path | Purpose |
| --- | --- |
| [main.py](main.py) | Run `check` or `lint`. |
| [utils/](utils/) | Python implementation for extraction, checking and reports. |
| [extractor/](extractor/) | C++ helper built with Clang and LLVM. |
| [tests/](tests/) | Test cases, shared helpers and C fixtures. |
| [requirements.txt](requirements.txt) | Python dependencies for running the tests. |

The CLI uses the Python standard library and can run from any directory.
The examples below use paths relative to the checker directory.

## Build the checker

On x86-64 Linux, use Python 3, CMake 3.20+, a C++17 compiler for the Clang
helper and matching Clang and LLVM 18–21 development files.
On Ubuntu 24.04 the LLVM packages are `clang-18 llvm-18-dev
libclang-18-dev libclang-cpp18-dev`. Start at the repository root.

```sh
cd test-tools/struct-layout-checker
cmake -S extractor -B build/extractor -DWAMR_LLVM_ROOT=/usr/lib/llvm-18
cmake --build build/extractor --parallel 2
export PATH="/usr/lib/llvm-18/bin:$PATH"
```

The [record layout sample](../../samples/wasm-host-struct-consistent/README.md#check-the-api-during-the-build)
shows how to build a matching guest and host, then introduce a layout mismatch.

## Check a build

Use trusted Clang compilation databases from the same build as the linked module.
The checker runs the recorded compiler and reads the current C files. Rebuild
after changing sources, headers or flags. Each database must have one command
per `.c` file for a single target. A directory means its `compile_commands.json`.
The default guest database is `guest_commands.json` beside the host database.

```sh
python3 main.py check --native-db host --wasm host/app.wasm
python3 main.py check --native-db host --guest-db guest --wasm guest/app.wasm --format json
python3 main.py lint --native-db host
```

`check` covers the linked function imports. `lint` checks all static registrations
against native wrappers without a guest. Exit code `0` means verified, `1` means
a mismatch and `2` means an incomplete check or invalid input. Incomplete checks
take precedence. Missing C declarations, ambiguous registrations, raw argument
unpacking and unresolved pointer roles cannot pass.

For CMake, enable `WAMR_CHECK_STRUCT_LAYOUT` to add the explicit `check_wamr_api`
target. It runs lint unless `WAMR_API_WASM` names a linked module. Use
`WAMR_API_GUEST_DB` for a separate guest database and `WAMR_API_DEPENDS` for
build prerequisites.

The checker covers static registrations in the supplied sources. It cannot
determine runtime plugin contents, prove buffer bounds or verify that a module
was rebuilt from those sources.

## Run the tests

Build the extractor as above and install wasi-sdk 29 at `/opt/wasi-sdk`,
WABT and multilib. With `wat2wasm` and host Clang on `PATH`, run these
commands in a Python virtual environment.

```sh
python3 -m pip install -r requirements.txt
python3 -m pytest -q tests
```
