cmake_minimum_required(VERSION 3.20)
project(wamr_api_extract LANGUAGES CXX)

# Use a single installation for the headers, libraries and builtin includes.
find_path(WAMR_LLVM_ROOT include/clang/Basic/Version.inc
  PATHS /usr/lib/llvm-21 /usr/lib/llvm-20 /usr/lib/llvm-19 /usr/lib/llvm-18
  DOC "Directory containing matching LLVM and Clang development files")
set(include_dir "${WAMR_LLVM_ROOT}/include")
file(STRINGS "${include_dir}/llvm/Config/llvm-config.h" llvm_version
  REGEX "^#define LLVM_VERSION_MAJOR (18|19|20|21)$")
string(REGEX REPLACE ".* " "" major "${llvm_version}")
file(STRINGS "${include_dir}/clang/Basic/Version.inc" clang_version
  REGEX "^#define CLANG_VERSION_MAJOR ${major}$")
if(NOT llvm_version OR NOT clang_version)
  message(FATAL_ERROR "Set WAMR_LLVM_ROOT to matching LLVM and Clang 18–21 development files")
endif()
find_library(WAMR_LLVM_LIBRARY NAMES LLVM LLVM-${major} PATHS "${WAMR_LLVM_ROOT}/lib" NO_DEFAULT_PATH REQUIRED)
find_library(WAMR_CLANG_LIBRARY NAMES clang-cpp clang-cpp${major} PATHS "${WAMR_LLVM_ROOT}/lib" NO_DEFAULT_PATH REQUIRED)
set(WAMR_CLANG_RESOURCE_DIR "${WAMR_LLVM_ROOT}/lib/clang/${major}" CACHE PATH "Clang builtin headers")

add_executable(wamr-api-extract main.cpp native.cpp registration_loop.cpp memory.cpp records.cpp wasm.cpp)
target_compile_features(wamr-api-extract PRIVATE cxx_std_17)
target_include_directories(wamr-api-extract PRIVATE "${include_dir}")
target_compile_definitions(wamr-api-extract PRIVATE WAMR_CLANG_RESOURCE_DIR="${WAMR_CLANG_RESOURCE_DIR}")
target_link_libraries(wamr-api-extract PRIVATE ${WAMR_CLANG_LIBRARY} ${WAMR_LLVM_LIBRARY})
