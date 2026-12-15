# SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
# See test-tools/struct-layout-checker/README.md for the profile format.
set(_wamr_checker "${CMAKE_CURRENT_LIST_DIR}/../test-tools/struct-layout-checker/main.py")

# The guest build captures evidence immediately after linking. The target
# always reruns so the checker can detect changed headers or stale evidence.
function(wamr_add_api_check)
  cmake_parse_arguments(API "" "PROFILE;WASM" "DEPENDS" ${ARGN})
  if(NOT API_PROFILE)
    message(FATAL_ERROR "Set WAMR_API_PROFILE to a checker profile")
  endif()
  find_package(Python3 REQUIRED COMPONENTS Interpreter)
  set(command lint --profile "${API_PROFILE}")
  if(API_WASM)
    set(command check --profile "${API_PROFILE}" --wasm "${API_WASM}")
    list(APPEND API_DEPENDS "${API_WASM}")
  endif()
  add_custom_target(check_wamr_api
    COMMAND "${Python3_EXECUTABLE}" "${_wamr_checker}" ${command}
    DEPENDS "${API_PROFILE}" ${API_DEPENDS}
    VERBATIM)
endfunction()

# Optional configure-time probe for shared C headers only.
function(check_wasm_struct_layout)
  cmake_parse_arguments(CHK "VERBOSE;FATAL_ON_MISMATCH"
    "SOURCE;NATIVE_CC;NATIVE_FLAGS;WASI_SDK" "INCLUDE_DIRS;SOURCES" ${ARGN})
  set(level WARNING)
  if(CHK_FATAL_ON_MISMATCH)
    set(level FATAL_ERROR)
  endif()
  find_package(Python3 QUIET COMPONENTS Interpreter)
  if(NOT Python3_FOUND)
    message(${level} "The struct layout probe needs Python 3")
    return()
  endif()
  if(NOT CHK_NATIVE_CC)
    set(CHK_NATIVE_CC "${CMAKE_C_COMPILER}")
  endif()
  if(NOT CHK_WASI_SDK)
    find_path(CHK_WASI_SDK bin/clang HINTS ENV WASI_SDK_DIR
      PATHS /opt/wasi-sdk /opt/wasi-sdk-29.0-x86_64-linux /opt/wasi-sdk-25.0-x86_64-linux
      NO_DEFAULT_PATH)
  endif()
  if(WAMR_BUILD_TARGET STREQUAL "X86_32" AND CMAKE_SIZEOF_VOID_P EQUAL 8)
    string(APPEND CHK_NATIVE_FLAGS " -m32")
  endif()
  set(args source --source ${CHK_SOURCE} ${CHK_SOURCES} --native-cc "${CHK_NATIVE_CC}"
      --wasi-sdk "${CHK_WASI_SDK}" "--native-flags=${CHK_NATIVE_FLAGS}")
  foreach(dir IN LISTS CHK_INCLUDE_DIRS)
    list(APPEND args --include-dir "${dir}")
  endforeach()
  if(CHK_VERBOSE)
    list(APPEND args --verbose)
  else()
    list(APPEND args --quiet)
  endif()
  execute_process(COMMAND "${Python3_EXECUTABLE}" "${_wamr_checker}" ${args}
    RESULT_VARIABLE rc OUTPUT_VARIABLE out ERROR_VARIABLE err TIMEOUT 120)
  if("${rc}" STREQUAL "0")
    message(STATUS "${out}")
  else()
    message(${level} "Struct layout probe failed (exit ${rc})\n${out}\n${err}")
  endif()
endfunction()
