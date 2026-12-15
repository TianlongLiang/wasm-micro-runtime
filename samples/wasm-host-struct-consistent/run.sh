#!/bin/bash
# Copyright (C) 2019 Intel Corporation. All rights reserved.
# SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
set -euo pipefail
sample_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
expect_mismatch=false
if [[ $# -gt 0 ]]; then
    [[ $# -eq 1 && "$1" == --expect-mismatch ]] || {
        echo "Usage: $0 [--expect-mismatch]" >&2; exit 1;
    }
    expect_mismatch=true
fi
output="$("$sample_dir/out/struct_check" -f "$sample_dir/out/wasm-app/main.wasm")"
printf '%s\n' "$output"
[[ "$output" =~ run\(\)\ returned:\ ([0-9]+) ]] || {
    echo "Missing guest result" >&2; exit 1;
}
result="${BASH_REMATCH[1]}"
if [[ "$expect_mismatch" == true ]]; then
    [[ "$result" != 0 ]] || { echo "Expected a layout mismatch" >&2; exit 1; }
    echo "OK: mismatch detected as expected (returned $result)"
else
    [[ "$result" == 0 ]] || { echo "Unexpected guest errors: $result" >&2; exit 1; }
fi
