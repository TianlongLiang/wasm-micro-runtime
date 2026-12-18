#!/bin/bash
# Copyright (C) 2019 Intel Corporation. All rights reserved.
# SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
set -euo pipefail

guest_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
out="${1:?Usage: build.sh OUTPUT_DIR [clang options...]}"
shift
sdk="${WASI_SDK_PATH:-/opt/wasi-sdk}/bin"
mkdir -p "$out"
"$sdk/clang" --target=wasm32 -O2 -I"$guest_dir/../shared" \
    -resource-dir="$("$sdk/clang" -print-resource-dir)" "$@" \
    -c "$guest_dir/main.c" -o "$out/main.o"
"$sdk/wasm-ld" --no-entry --allow-undefined -z stack-size=4096 \
    --initial-memory=65536 --export=run --export=__heap_base --export=__data_end \
    "$out/main.o" -o "$out/main.wasm"
