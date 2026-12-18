"""GCC controls preprocessing while Clang discovers declarations and registrations."""
import shutil

import pytest

from utils.compiler import gcc
from ..paths import ROOT


def discover(source, flags=()):
    return gcc.discover(shutil.which('gcc'), source, list(flags), source.parent)


def test_gcc_preprocessing_controls_native_registration(tmp_path):
    source = tmp_path / 'native.c'
    source.write_text('''
#define _GNU_SOURCE 1
#include <stdint.h>
#include <stdlib.h>
#include <math.h>
typedef struct NativeSymbol {const char *symbol; void *func_ptr;
 const char *signature; void *attachment;} NativeSymbol;
#ifdef __clang__
#error native GCC configuration was not preserved
#endif
struct R { char tag; uint64_t value; };
static int api(void *env, struct R *p) { return p->tag; }
static NativeSymbol symbols[] = {{"api", api, "(*)i", 0}};
extern int wasm_runtime_register_natives(const char *, NativeSymbol *, unsigned);
void reg(void) {wasm_runtime_register_natives("gcc", symbols, 1);}
''')
    unit = discover(source)
    assert unit['source'] == str(source)
    assert unit['tables'][0]['rows'][0]['function'] == 'api'
    assert unit['registration_calls'][0]['module'] == 'gcc'
    record = next(r for r in unit['records'] if r['name'] == 'R')
    assert record['location'].startswith(str(source) + ':')
    assert record['fields'][1]['offset'] == 8


@pytest.mark.parametrize('flags,size,enumsize', [([], 24, 4), (['-m32'], 16, 4),
                                              (['-fshort-enums'], 24, 1)])
def test_gcc_abi_flags_survive_discovery(tmp_path, flags, size, enumsize):
    source = tmp_path / 'abi.c'
    source.write_text('enum E {VALUE=1}; struct R {char tag;long long n;enum E e;};')
    unit = discover(source, flags)
    record = next(r for r in unit['records'] if r['name'] == 'R')
    assert record['size'] == size
    assert record['fields'][2]['type']['size'] == enumsize
    assert unit['target'].startswith('i386' if '-m32' in flags else 'x86_64')


def test_gcc_final_feature_macros_and_function_like_values(tmp_path):
    source = tmp_path / 'features.c'
    source.write_text('''
#undef WASM_ENABLE_REF_TYPES
#define WASM_ENABLE_REF_TYPES (0U)
#define WASM_ENABLE_GC WASM_ENABLE_REF_TYPES
#define WASM_ENABLE_STRINGREF (1 + 1)
#define WAMR_BUILD_GC(x) 1
int api(void);
''')
    unit = discover(source, ['-DWASM_ENABLE_REF_TYPES=1'])
    assert unit['feature_macros'] == {'WASM_ENABLE_REF_TYPES': 0, 'WASM_ENABLE_GC': 0,
                                      'WASM_ENABLE_STRINGREF': None, 'WAMR_BUILD_GC': None}


def test_gcc_parse_errors_reject_partial_facts(tmp_path):
    source = tmp_path / 'broken.c'
    source.write_text('struct Broken { missing_type field; };')
    with pytest.raises(ValueError):
        discover(source)


def test_gcc_sample_native_registration(tmp_path):
    sample = ROOT / 'samples/wasm-host-struct-consistent'
    source = sample / 'src/native_impl.c'
    unit = discover(source, ['-I' + str(ROOT / 'core/iwasm/include'),
                             '-I' + str(sample / 'shared')])
    assert len(unit['tables'][0]['rows']) == 3
    assert any(r['name'] == 'device_report' for r in unit['records'])


def test_gcc_deallocator_annotations_do_not_change_literal_symbol_names(tmp_path):
    source = tmp_path / 'annotations.c'
    source.write_text('''
#include <stdlib.h>
typedef struct NativeSymbol {const char *symbol; void *func_ptr;
 const char *signature; void *attachment;} NativeSymbol;
static int api(void *env) { return 0; }
static NativeSymbol symbols[] = {{"__attribute__((__malloc__(free, 1)))", api, "()i", 0}};
''')
    unit = discover(source)
    assert unit['tables'][0]['rows'][0]['name'] == '__attribute__((__malloc__(free, 1)))'


def test_gcc_c11_reference_counting(tmp_path):
    source = tmp_path / 'atomic.c'
    source.write_text("#include <stdatomic.h>\natomic_uint count;\n"
                      "void add(void) { atomic_init(&count, 0); atomic_fetch_add(&count, 1); }\n"
                      "int release(void) { return atomic_fetch_sub(&count, 1); }\n")
    unit = discover(source)
    assert {"add", "release"} <= {f["name"] for f in unit["functions"] if f["defined"]}
