#!/bin/bash
# Copyright (C) 2019 Intel Corporation. All rights reserved.
# SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
set -euo pipefail
sample_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
target=""
if [[ $# -gt 0 ]]; then
    [[ $# -eq 2 && "$1" == --target && "$2" =~ ^X86_(32|64)$ ]] || {
        echo "Usage: $0 [--target X86_32|X86_64]" >&2; exit 1;
    }
    target="$2"
fi
build_dir="$sample_dir/cmake_build/${target:-auto}"
out_dir="$sample_dir/out"
cmake_args=(-S "$sample_dir" -B "$build_dir" -DCMAKE_BUILD_TYPE=Debug)
[[ -z "$target" ]] || cmake_args+=("-DWAMR_BUILD_TARGET=$target")
cmake "${cmake_args[@]}"
cmake --build "$build_dir" --target struct_check --parallel 2
mkdir -p "$out_dir/wasm-app"
cp "$build_dir/struct_check" "$out_dir/"
"${WASI_SDK_PATH:-/opt/wasi-sdk}/bin/clang" --target=wasm32 -O2 \
    -I"$sample_dir/shared" -z stack-size=4096 \
    -Wl,--initial-memory=65536 -Wl,--export=run \
    -Wl,--export=__heap_base,--export=__data_end \
    -Wl,--no-entry -Wl,--allow-undefined -nostdlib \
    "$sample_dir/wasm-app/main.c" -o "$out_dir/wasm-app/main.wasm"
