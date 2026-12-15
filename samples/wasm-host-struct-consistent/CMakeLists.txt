# Copyright (C) 2019 Intel Corporation.  All rights reserved.
# SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception

cmake_minimum_required(VERSION 3.14)

include(CheckPIESupported)

project(wasm_host_struct_consistent C ASM)

string(TOLOWER ${CMAKE_HOST_SYSTEM_NAME} WAMR_BUILD_PLATFORM)
if(APPLE)
  add_definitions(-DBH_PLATFORM_DARWIN)
endif()

set(CMAKE_SHARED_LIBRARY_LINK_C_FLAGS "")
set(CMAKE_SHARED_LIBRARY_LINK_CXX_FLAGS "")

if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE Release)
endif()

set(WAMR_BUILD_INTERP 1)
set(WAMR_BUILD_AOT 1)
set(WAMR_BUILD_JIT 0)
set(WAMR_BUILD_LIBC_BUILTIN 1)
if(NOT MSVC)
  set(WAMR_BUILD_LIBC_WASI 1)
endif()

set(WAMR_ROOT_DIR ${CMAKE_CURRENT_LIST_DIR}/../..)
include(${WAMR_ROOT_DIR}/build-scripts/runtime_lib.cmake)

add_library(vmlib ${WAMR_RUNTIME_LIB_SOURCE})

# Preserve the runtime mismatch demo. The checker also builds a matching case.
option(WAMR_SAMPLE_SHORT_ENUMS "Deliberately change the native enum ABI" ON)

include(${SHARED_DIR}/utils/uncommon/shared_uncommon.cmake)

add_executable(struct_check src/main.c src/native_impl.c ${UNCOMMON_SHARED_SOURCE})

target_include_directories(struct_check PRIVATE shared)
if(WAMR_SAMPLE_SHORT_ENUMS)
  target_compile_options(struct_check PRIVATE -fshort-enums)
endif()

check_pie_supported()
set_target_properties(struct_check PROPERTIES POSITION_INDEPENDENT_CODE ON)

if(APPLE)
  target_link_libraries(struct_check vmlib -lm -ldl -lpthread)
else()
  target_link_libraries(struct_check vmlib -lm -ldl -lpthread -lrt)
endif()
