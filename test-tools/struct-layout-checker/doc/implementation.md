# How WAMR checks a C import across two builds

A Wasm function signature can tell you that an argument is an `i32`. It cannot tell you whether the caller passed a number, an address of a four-byte result, or the first element of an array. The default `check` compares the **declared interface** using C declarations, WAMR registrations and compiler measurements. A second invocation with `--implementation` also examines how the selected native code uses those values. Each run produces an independent report and exit code. See [the scope decision](v1-scope.md) for migration examples.

**Linux native lint verified all 262 registrations with pthreads enabled.** The linked guest with 48 socket extensions has 39 verified imports, zero mismatches and nine unverified imports on both x86-64 host compilers. The two buffer-size getters now return four-byte results. Only the optional check accepts the host's explicit padding in the address hints. Both checks leave the enum comparisons unresolved. [See the measurements](#what-the-linux-runs-showed).

This guide describes the split between declaration and implementation checks introduced after `fb29997d`. It covers a C guest targeting wasm32 and a C host. Use the [command guide](../README.md) for setup, the [evidence reference](evidence.md) for detailed rules and the [review history](../../../PR_REVIEW.md) for the original reproductions.

[Build overview](#build-overview) · [From commands to C facts](#from-commands-to-c-facts) · [Guest imports](#guest-imports) · [Native registrations](#native-registrations) · [Arguments and results](#arguments-and-results) · [Pointer cases](#pointer-cases) · [Layout measurement](#layout-measurement) · [Reports and gates](#reports-and-gates) · [Linux results](#what-the-linux-runs-showed) · [Past failures](#why-the-reviews-kept-finding-problems) · [Reproduction](#reproduce-the-linux-checks)

## Build overview

```mermaid
flowchart TB
    G["Guest C and SDK headers"] --> GB["Guest build<br/>wasm32 compile and link"]
    H["Host C and WAMR wrappers"] --> HB["Host build<br/>native compile and link"]
    GB --> GD["Guest sources<br/>and compile commands"]
    GB --> W["Linked app.wasm"]
    HB --> BIN["iwasm or host app"]
    HB --> HD["Native sources<br/>and compile commands"]
    GD --> I["Resolve typed imports"]
    W --> I
    HD --> P["Resolve providers"]
    I --> C["Check call types<br/>and measured layouts"]
    P --> C
    C --> R["Report and exit status"]
    W -.-> RUN["WAMR loads the module later"]
    BIN -.-> RUN
    classDef analysis fill:#dff3ed,stroke:#28715a,color:#123f32
    classDef runtime fill:#f0e9fc,stroke:#8269a9,color:#38255d
    class I,P,C,R analysis
    class RUN runtime
```

The solid arrows show build and analysis inputs. The checker stages are green. The dotted arrows show a separate runtime step. The checker reads the linked guest module, but it does not inspect the linked host executable, load a Wasm instance or run application code. A compilation database records **how to compile each source file**. Both original source trees, generated headers, flags and toolchains must correspond to the artifacts being assessed.

| Command | Inputs and unit of work | What a clean result establishes |
| --- | --- | --- |
| `lint` | Native compilation database. One entry per recovered registration row. | The selected registrations, signatures and native wrapper declarations pass the native checks. There is no guest argument or memory comparison. |
| `check` | Native and guest databases plus one or more linked Wasm modules. One verdict per linked function import. | The linked call, guest declaration, resolved provider and supported declared memory contracts agree for the selected builds. Native wrapper implementation usage is unchecked. |
| `check --implementation` | The same inputs in an independent invocation. | The earlier implementation-aware rules apply to casts, copies, helper chains, translated offsets and unused parameters. A different verdict from the interface run is possible in either direction. |
| `layout` | One linked module, guest database and selected native compilation commands. Optional `--shared-header` roots. | Guest-selected record expressions compile and compare under both builds. Imports without record roots can be skipped. Native registration and wrapper checks are outside this mode. |

[`main.py`](../main.py) parses the command. [`utils/audit.py`](../utils/audit.py) coordinates discovery, measurement, comparison and policy. [`wamr-api-extract`](../utils/extractor/main.cpp) is a C++17 helper with a `wasm` reader, `guest-declarations` and `native-declarations` modes for default C discovery, and `guest` and `native` modes for full observations. Rebuild it before running either scope. Python reads its versioned JSON facts. The analyzed application code is C. The [CMake targets](../README.md#cmake-integration) invoke the same CLI. `check_wamr_api` runs `lint` or `check` depending on whether a module is supplied. `check_wamr_layout` runs `layout`.

## From commands to C facts

A **translation unit** is one source file with its included headers and active preprocessor branches. Two files can include the same header with different packing, enum or feature settings. Each file keeps its own compiler context.

**Select the deployment target.** Use a separate native database or `--native-target` selection for each supported host configuration. The recorded compiler, target flags, headers and feature defines determine which providers exist and what their declarations mean. The machine running the checker can differ from that target. An API compiled out of one host needs no wrapper check on that host, but a guest that still imports it needs a provider. A clean result for one target makes no claim about another.

```mermaid
flowchart TB
    A["Compilation database"] --> B["Select C inputs, map paths<br/>and filter flags"]
    B --> D["Recorded driver<br/>macros and expanded C"]
    D --> E["Clang AST<br/>declarations and uses"]
    B -->|build options| F["Recorded driver<br/>temporary layout objects"]
    E -->|probe expressions| F
    E --> G["Facts per translation unit"]
    F --> G
    classDef check fill:#dff3ed,stroke:#28715a,color:#123f32
    classDef review fill:#fff2d9,stroke:#b5751a,color:#633c0d
    class G check
```

1. [`commands.py`](../utils/compiler/commands.py) and [`path_mapping.py`](../utils/compiler/path_mapping.py) select the target and a command for each C file. They handle recorded working directories, `arguments` or `command`, source language, and native path maps. A conflicting command, unsupported C++ input or unusable target leaves the check incomplete. Match each `--wasm` to its `--guest-target` in order for a multi-app run.
2. [`discovery.py`](../utils/compiler/discovery.py) replays preprocessing with the selected driver. Clang reads the resulting C as an abstract syntax tree (AST). The guest driver must target wasm32. Native Clang and GCC have separate replay paths. GCC-specific syntax is normalized only for supported forms. A preprocessed `.i` can lack feature macros needed to interpret reference signatures.
3. [`records.cpp`](../utils/extractor/records.cpp) and [`native.cpp`](../utils/extractor/native.cpp) extract types, linkage, registrations and typed guest forwarding relationships. The optional pass also invokes [`memory.cpp`](../utils/extractor/memory.cpp). The default skips wrapper memory extraction, field-reference collection and helper-layout probes. Both passes use the selected build compilers for [record measurements](#layout-measurement).
4. The [experimental MetaWare path](../utils/compiler/ccac.py) requires little-endian ILP32 ARC settings. It uses `ccac` for preprocessing and measurement, including extra wrapper scalar probes. A substitute ILP32 Clang target parses expanded C. Its calling convention cannot establish the ARC calling convention.

Use trusted databases. Replay invokes programs from those commands. The filter removes or rejects known build outputs including dependencies and serialized diagnostics. A reviewed `--replay-drop` can change the selected configuration. An explicitly kept vendor option can still have side effects. See [replay limits](../README.md#preprocessed-sources-and-compiler-options).

## Guest imports

```mermaid
flowchart TB
    A["Linked function import<br/>module, field, parameters, results"] --> B["Find guest declarations for this name"]
    C["Guest AST and references"] --> B
    B --> D{"Only typed forwarders?"}
    D -->|Yes| E["Use facade parameter types<br/>and raw import result"]
    D -->|No| F["Use direct declaration<br/>retain evidence of bypasses"]
    E --> G["Resolve equivalent declarations"]
    F --> G
    G -->|Missing or conflicting| H["GUEST_DECLARATION"]
    G -->|Resolved| I["Compare C lowering with linked type"]
    classDef check fill:#dff3ed,stroke:#28715a,color:#123f32
    classDef review fill:#fff2d9,stroke:#b5751a,color:#633c0d
    class H review
    class I check
```

[`wasm.cpp`](../utils/extractor/wasm.cpp) uses LLVM to read the linked core module. The checker selects function imports, excluding imported memories, tables, globals and tags. It rejects relocatable objects and memory64. Dead code elimination can remove a declaration's import, and optimization can introduce one such as `env.calloc`. The checker starts from the imports that survived linking.

[`guest.py`](../utils/checks/guest.py) uses the explicit Wasm import name, then an assembly label, then the C name. The default module is `env`. A matching WAMR libc-builtin provider permits a system-header declaration for an optimizer-introduced import. Missing library sources can still leave a linked import with no matching C declaration.

A **typed facade** is a C function that preserves type information while forwarding to an integer-based import. Consider this guest declaration and its only caller of `raw_read`.

```c
typedef struct { uint32_t id, count; } Packet;

__attribute__((import_module("port"), import_name("read")))
extern int32_t raw_read(uint32_t offset);

static inline int32_t read_packet(Packet *p)
{
    return raw_read((uint32_t)p);
}
```

The module records `port.read : (i32) -> i32`. The facade supplies `Packet *` for the memory comparison. A separate call to `raw_read` or an escaped reference can invalidate that inference, even in selected source that the linker later discards. A plain raw `i32` declaration then leaves the converted pointer's role unverified.

Recognized forms include direct forwarding in argument order, an unchanged local result, a discarded result and a supported final `sizeof` for a complete fixed-size pointee. The imported function's result still determines the linked result check. General argument transformations need separate evidence. See the [SDK tests](../tests/integration/test_sdk_guest.py).

## Native registrations

A **provider** is one symbol in the registered portion of a `NativeSymbol` table for a particular module. A table definition alone says nothing about which rows are registered. This native counterpart to `read_packet` illustrates the distinction. The wrapper checks the full object because a bare `*` supplies no record size.

```c
static int32_t read_native(wasm_exec_env_t env, const Packet *p)
{
    wasm_module_inst_t inst = wasm_runtime_get_module_inst(env);
    if (!wasm_runtime_validate_native_addr(inst, (void *)p, sizeof(*p)))
        return -1;
    return p->count != 0;
}

static NativeSymbol entries[] = {
    { "read", read_native, "(*)i", NULL }
};

bool install(void)
{
    return wasm_runtime_register_natives("port", entries, 1);
}
```

```mermaid
flowchart TB
    A["Call or RuntimeInitArgs"] --> B["Recover module, table, count and mode"]
    B --> C{"Call resolved?"}
    C -->|No| D["Match reviewed statement"]
    C -->|Yes| E["Check table stability and sort extent"]
    D -->|Compatible| E
    D -->|No match| U["Incomplete scope"]
    E -->|Uncertain| U
    E -->|Stable| G{"Provider lookup"}
    G -->|Known order| H["Check winning row"]
    G -->|Opposite arms| I["Check each alternative"]
    G -->|Ambiguous| U
    G -->|Proved absent| J["MISSING_PROVIDER"]
    classDef check fill:#dff3ed,stroke:#28715a,color:#123f32
    classDef review fill:#fff2d9,stroke:#b5751a,color:#633c0d
    class U,J review
    class H,I check
```

[`bindings.py`](../utils/checks/bindings.py) resolves file-local definitions in their own translation unit and looks for unique external definitions. It mirrors [WAMR symbol lookup](../../../core/iwasm/common/wasm_native.c) for the supported cases.

| Registration shape | Required evidence and failure cases |
| --- | --- |
| Direct call, getter, forwarding helper | The same table and count must reach the call intact. Plain assignments can rebind locals. A getter returning status can write the count via an output parameter. Compound count changes, unstable global operands or ambiguous aliases can leave a gap. |
| `RuntimeInitArgs` and full initialization | The checker follows known objects and unchanged aliases. Private static storage may be cleared in full before the registration fields are assigned. Unknown contents, later writes or escaping addresses can invalidate the proof. |
| Table reads and writes | A selected read-only helper or recognized `bsearch` can inspect rows. A write through a row pointer, getter alias or returned search result can invalidate a table. An opaque consumer with unknown scope can affect every module. |
| Loops and setup | [`registration_loop.cpp`](../utils/extractor/registration_loop.cpp) proves complete zero-based walks over stable rows, consistent indices and operands, and supported failure exits. Setup can include cleanup labels, signed error results, guarded Boolean calls and narrowly proved repeat guards. Arbitrary control flow and runtime plugins remain outside this proof. |
| Overlap and precedence | WAMR sorts the registered prefix in place. Registering a longer prefix later can change a shorter view. Within the newest applicable table, lookup tries the exact name first and then strips one leading underscore from the import. Unrelated callers have no assumed order. |
| Reviewed calls | [Statements](../utils/checks/registration_statements.py) can supply missing registration facts. A rejected walk can still expose immutable rows for a separate statement per module. A helper preserving its operands can be selected at the invocation or inner registration. Explicitly bound counts can exclude terminators. Unused or ambiguous rules remain findings. |
| Alternatives | For opposite arms of a conditional, `resolve_alternatives` and `_check_alternatives` retain each reviewed provider. A proved mismatch on one alternative is enough. A missing row on one path or uncertain precedence leaves the lookup incomplete. An unconditional later registration can supersede earlier rows. |

Suppose two statements describe `if (legacy) install_old(); else install_new();`. Both calls can be valid statements about their own branches. Treating the last source line as the winner can conceal an incompatible wrapper. The [actual branch fixture](../../../samples/wasm-api-check-review/native/register_alt.c) uses direct registrations so the extractor can identify opposite arms in one caller. The report places their separate measurements under `alternatives`.

With incomplete discovery, `provider_complete` is false for affected imports. A known module limits the uncertainty to that module. A known row still contributes candidate comparisons, but `candidate_status` records their original severity and they cannot establish verified coverage. Guest lowering is independent. A missing provider is a mismatch only when lookup is complete. With zero recovered providers the tool reports `NO_COVERAGE`.

## Arguments and results

The **application binary interface (ABI)** specifies how a call is represented. The checker compares four views. A declaration or registration alone cannot supply all four.

```mermaid
flowchart TB
    G["Guest C declaration"] -->|Lower| W["Linked Wasm slots"]
    S["NativeSymbol signature"] -->|Decode| W
    S -->|Check| N["Wrapper after env"]
    G -->|Pointee types| M["Memory contract"]
    N -->|Types and uses| M
    classDef check fill:#dff3ed,stroke:#28715a,color:#123f32
    classDef review fill:#fff2d9,stroke:#b5751a,color:#633c0d
    class M,W check
```

[`signatures.py`](../utils/checks/signatures.py) checks the guest against the linked vectors, the signature against those vectors, and the wrapper against the decoded signature or available linked shape. The first native argument must be recognizable as `wasm_exec_env_t`. It has no Wasm slot. A generic `void *` without that identity fails `WRAPPER_ENV`. Parameter paths in findings are zero-based and exclude this environment argument.

### Signature grammar

| Code | Wasm slot | Meaning for a normal native wrapper |
| --- | --- | --- |
| `i`, `I` | `i32`, `i64` | Integer value. An `i` can carry an offset, with any necessary conversion performed by the wrapper. |
| `f`, `F` | `f32`, `f64` | Floating-point value. |
| `*` | `i32` | Convert an application offset to a native pointer. The bare marker uses a one-byte validation length on the [normal wasm32 invocation path](../../../core/iwasm/common/wasm_runtime_common.c#L5516-L5542). |
| `~` | `i32` | Only legal immediately after `*`. It consumes a separate argument containing a byte length. |
| `$` | `i32` | String conversion. WAMR validates a string at runtime. The checker examines the byte-pointer contract. |
| `r` | `externref` | Conditional support with reference types enabled and a known non-GC representation. The native slot must be a pointer-width integer. |

The argument codes go inside parentheses. A single numeric or enabled reference result follows the closing parenthesis. No result code means `void`. Thus `()` is a complete zero-argument, no-result signature, `(i)` takes one integer, and `(*~)i` takes two arguments and returns an integer. `()v`, `(i~)` and `(*)*` are invalid. Neither `*` nor `$` is a result code.

A null, omitted or empty signature provides no automatic pointer conversions. `check` can use the linked shape for direct scalar checks. `lint` lacks that shape and reports `MISSING_SIGNATURE`. A signature expression the extractor cannot resolve gives `SIGNATURE_UNRESOLVED`, while independently provable environment, arity and numeric differences can still be reported.

### C type matrix

| C input or result | Current check | Limit or diagnostic |
| --- | --- | --- |
| `int32_t`, `uint32_t`, `int64_t`, `uint64_t` | Four- and eight-byte integers map to `i` and `I`. | At the ordinary call boundary, equal-width signed and unsigned values share a slot. Signedness in shared memory is checked separately. |
| `int`, `long`, `size_t`, `uintptr_t` and aliases | Classify by the type and width for that target. | An LP64 host's `size_t` may require eight bytes while wasm32 uses four. Spelling equality is insufficient. |
| `char`, `short`, `_Bool` and narrow enums | One- and two-byte guest integer-like values lower to `i32`. Narrow native parameters are modeled only on the supported Linux x86-64 targets with eight-byte environment pointers. | A conflicting guest width or category gives `WRAPPER_NARROW` mismatch. Conflicting signedness or Boolean interpretation, or an unsupported host ABI, remains unverified. Native narrow results lack this parameter exception. Prefer an explicit `int32_t` wrapper result for `i32`. |
| `enum` | Four- and eight-byte storage uses integer slots. `--check-scalar-enums` compares enumerators at positions declared as enums on both sides, including the result. | A scalar enum versus a plain integer gets no enumerator comparison. Enum fields in records are checked without this option. |
| `float`, `double` | Four- and eight-byte real floating types map to `f` and `F`. An old-style promoted `float` parameter can require `F`. | Extended formats outside these widths lack a general lowering model. |
| `void` | A result with no Wasm result slot. `f(void)` declares zero parameters. | `void *` has separate memory rules. |
| Pointers, adjusted array parameters, pointer results | A wasm32 pointer occupies `i32`. The registration signature specifies argument conversion. Only the optional check examines how the wrapper uses the address. | A native C pointer return has no automatic return translation. See [pointer cases](#pointer-cases). |
| Struct or union by value, including aggregate returns | No general model for splitting, indirect passing or hidden result pointers. | Expect incomplete ABI evidence. A record behind a pointer can be compared independently. |
| `_BitInt`, 128-bit integers, complex numbers and vectors | Outside the ordinary scalar call model. | Storage size alone cannot establish the call ABI. A linked `v128`, `funcref` or unsupported value type gives `IMPORT_ABI`. |
| Reference types | `r` checks the native representation and linked slot under the feature conditions above. | Guest C lowering has no general `externref` mapping. Unknown feature macros or GC leave reference evidence incomplete. With reference types disabled, `r` is invalid. |
| Guest variadic import | On the modeled wasm32 C ABI the fixed parameters are followed by a packed argument buffer. Its native counterpart needs a converted byte buffer. | Individual values inside that buffer are outside the model. A registered native variadic function instead gives `WRAPPER_VARIADIC`. |
| Raw registration | Signature syntax, linked vectors, definition and execution environment remain checkable. | `RAW_ARGUMENTS` leaves unpacking unverified. The checker skips the normal native argument count, parameter and result comparisons. |
| Non-C calling convention or multiple Wasm results | Independent parameter checks remain active. | Unsupported conventions give `WRAPPER_ABI`. This includes nonzero `regparm` on 32-bit x86. Multiple results need a separate result ABI model. |

```c
/* Guest declaration, linked as (i32, i64, f32, f64) -> i32 */
int32_t sample(int32_t id, uint64_t ticks, float gain, double limit);

/* Native declaration and registration row */
int32_t sample_native(wasm_exec_env_t env, int32_t id, uint64_t ticks,
                      float gain, double limit);
static NativeSymbol samples[] = {
    { "sample", sample_native, "(iIfF)i", NULL }
};
```

With a matching definition and registration call, the example passes. Changing the native `ticks` to `uint32_t` conflicts with `I` at `param[1]` and gives `WRAPPER_TYPE`. Changing only the signature to `(iifF)i` produces both `IMPORT_TYPE` against the linked `i64` and `WRAPPER_TYPE` against the unchanged native declaration.

## Pointer cases

Start with **which address space the value belongs to**, then ask **what type the declarations establish**. A wasm32 offset is four bytes. After WAMR translates it, an x86-64 native pointer is eight bytes. Both widths can coexist in a correct call. An eight-byte native address stored inside a four-byte guest pointer field would be a different contract.

The [default memory check](../utils/checks/contracts.py) compares declared scalar and record pointees even if the wrapper ignores them. A recognized guest facade can supply the declared pointee. An erased native declaration, manual address translation, pointer return or double pointer can leave the contract unverified. A declared byte buffer with a valid `*~` needs no inferred layout. The comparison never follows a wrapper's private copies.

**Optional implementation path.** This diagram covers the extra decisions made with `check --implementation`.

```mermaid
flowchart TB
    A["Guest pointer or address-like i32"] --> B{"Address source?"}
    B -->|"Pointer or string marker"| C["WAMR converts the offset"]
    B -->|"i or direct scalar"| D["Look for explicit offset conversion"]
    D -->|No conversion| U["Unverified memory role"]
    C --> E{"Observed use?"}
    D -->|Typed conversion| E
    E -->|Bytes or string| F["Check length or string"]
    E -->|Typed access| G["Compare in place"]
    E -->|Separate copy| H["Check extent"]
    E -->|Unused or opaque| I["Report limited role"]
    E -->|Ambiguous| U
    H -->|Known region| J["Compare copied type"]
    H -->|Unknown| U
    classDef check fill:#dff3ed,stroke:#28715a,color:#123f32
    classDef review fill:#fff2d9,stroke:#b5751a,color:#633c0d
    class U review
    class F,G,J check
```

[`check_memory`](../utils/checks/implementation.py) combines the declaration with observations from [`memory.cpp`](../utils/extractor/memory.cpp) and [selected helper definitions](../utils/checks/implementation_helpers.py). The diagram shows the main decisions. An import can have several findings. For example, an uncertain helper use can coexist with an independently measured mismatch on a declared record.

### Pointer arguments and returns

| Case | Example | Declaration rule and optional evidence |
| --- | --- | --- |
| Scalar pointee | `uint32_t *out`, `double *x`, `bool *ok`, `Mode *m` | Compares storage as a one-field record, including size, kind, signedness where applicable, byte order and the root alignment requirement. This is why a getter can fail when a setter passes. |
| Typed record | `const Packet *p` | Compare the declared pointee and recursively reachable fields. The optional pass can add `MEMORY_ROLE` for a conflicting reinterpretation. |
| Byte buffer | `const void *p, uint32_t bytes` with `(*~)i` | The next slot counts **bytes**. Both declarations must support the length role. Only the optional pass can also infer a buffer from a validation call. |
| String | `const char *s` with `($)i` | Requires byte-compatible pointers. The checker cannot inspect the actual characters or termination. |
| Plain `void *` | `void *data` with `(*)i` | Unverified without a declared memory role. The optional pass may infer a typed use, opaque handle or unused parameter. |
| Erased pointer with a typed guest | `const Packet *p = data; return p->id;` | Unverified by default. A unique retained type can supply a comparison in the optional pass. A null test or `sizeof` alone is insufficient. |
| Guest declares bytes, host observes a record | `(Packet *)bytes` | The default considers the declared bytes. The optional pass can flag missing record evidence or an incompatible in-place alignment requirement. |
| Explicit offset | Guest `Packet *`, native `uint32_t offset` with `(i)i` | Unverified by default. The optional pass can recognize preserved offset bits and an explicit application-to-native conversion to typed storage. |
| Opaque or unused | `(void)handle;` or an ignored argument | The default checks the declaration. Only the optional pass can establish an opaque role or skip a proved unused pointee with an `UNUSED_POINTER` note. |
| Pointer returned by the guest-facing API | `void *allocate(uint32_t n)` with `(i)i` | Unverified by default. The optional pass can recognize an integer result carrying a guest byte or void pointer through supported address conversion or allocation. A record-pointer result stays unverified. |
| Callback or pointer to an array | `int (*cb)(int)`, `T (*p)[4]` | No general function-pointer or pointer-to-array contract. A converted pointer alone cannot verify the callback convention or a whole matrix. |

### Arrays, pointer lists and offsets inside records

```c
typedef struct { uint32_t id, count; } Packet;
typedef struct { uint8_t *buf; uint32_t len; } GuestSlice;
typedef struct { uint32_t buf_offset, len; } NativeSlice;
typedef struct Node { uint32_t id; struct Node *next; } Node;

int sum(Packet rows[], uint32_t count);
int scatter(GuestSlice *slices, uint32_t count);
int visit(Packet **items, uint32_t count);
int walk(Node *first);
```

| Shape | What is shared | Where the proof ends |
| --- | --- | --- |
| `sum` | A contiguous array. C adjusts `Packet rows[]` to `Packet *rows`. The optional pass can infer element counts from `count * sizeof(Packet)` validation. | The type alone cannot prove how many rows exist. Binding `~` to a recognized element count conflicts with its byte meaning and gives `MEMORY_LENGTH`. |
| `scatter` | A contiguous array of descriptors. Each descriptor has a second address inside it. The default leaves an offset translation unverified. The optional pass can pair a guest pointer field with a consistently translated unsigned 32-bit native offset. | The outer `*` does not translate each inner address. Checking bounds without observing conversion, narrowing, overwriting or just forwarding a field can leave `LAYOUT_POINTER`. |
| `visit` | A list of addresses, written `Packet **items` or `Packet *items[]`. | The checker has no general double-pointer marshaling model. It cannot turn an array of guest offsets into an array of native pointers by checking the outer address. |
| `walk` | A record containing another pointer. The checker can measure the first node's inline fields. | It stops at the pointer. Equal pointer widths alone leave address meaning unverified. Width, offset and enclosing size differences can still fail. Reachable nodes, cycles and list ownership are outside the comparison. |
| Inline arrays | `Packet rows[4]` or `uint16_t cells[2][3]` **inside a record** | Fixed extents and elements are measured recursively. A flexible or empty tail leaves its extent unverified even when the header can be compared. |

Recognized lengths and counts must refer to valid distinct argument positions and use four-byte integer or enum types on both sides. This is a consistency check on the units and declarations. It cannot prove arithmetic safety, actual allocation capacity, aliasing, lifetime or concurrent access.

### Worked example from WAMR's `fd_read`

The [linked guest fixture](../tests/fixtures/linux_guest.c) declares a typed `fd_read`. The host registers `(i*i*)i` in [`libc_wasi_wrapper.c`](../../../core/iwasm/libraries/libc-wasi/libc_wasi_wrapper.c#L2399). All four Wasm parameters are `i32`. Their contracts differ.

| Path | Code | Guest argument | Native view |
| --- | --- | --- | --- |
| `param[0]` | `i` | File descriptor | Integer value |
| `param[1]` | `*` | `const __wasi_iovec_t *` | `const iovec_app_t *`, an array of eight-byte descriptors |
| `param[2]` | `i` | Descriptor count | Element count used with `sizeof(iovec_app_t)` |
| `param[3]` | `*` | `__wasi_size_t *` | `uint32 *` for the returned byte count |
| `result` | `i` | `uint32_t` | [`wasi_errno_t`](../../../core/iwasm/libraries/libc-wasi/libc_wasi_wrapper.h), a 32-bit wrapper result |

```mermaid
flowchart LR
    A["Guest, 8 bytes<br/>0..3 buf<br/>4..7 buf_len"] -->|outer pointer| B["iovec_app_t, 8 bytes<br/>0..3 buf_offset<br/>4..7 buf_len"]
    B --> C["Validate range<br/>and translate offset"]
    C --> E["Native iovec<br/>pointer and length"]
    classDef check fill:#dff3ed,stroke:#28715a,color:#123f32
    classDef review fill:#fff2d9,stroke:#b5751a,color:#633c0d
    class C,E check
```

The [wrapper](../../../core/iwasm/libraries/libc-wasi/libc_wasi_wrapper.c#L477-L531) validates the descriptor array, reads each offset and length, checks the guest range, then constructs a host-side vector. Both scopes measured the two eight-byte descriptors. The default reports `LAYOUT_PRIVATE_FIELD` and `LAYOUT_POINTER` at `param[1].buf`. The optional pass follows the translation and verifies the import. The separately allocated host vector can have a different layout. This example illustrates why checking the outer pointer is only the first step.

### Copies, casts and helpers

The following observations describe `check --implementation`. Both wrappers take `(*~)i`. The first guest declares bytes. The second declares a pointer to the earlier `Packet` type. The default verifies the byte contract for the first and leaves the erased record in the second unverified. The examples use `<stdint.h>`, `<string.h>` and the WAMR public header. The [copy fixtures](../tests/checks/test_fourth_copy.py) and [typed-copy fixtures](../tests/checks/test_fourth_typed_copy.py) include complete guest and native programs.

```c
/* Guest and host both declare bytes. Signature (*~)i. */
int32_t copy_bytes(wasm_exec_env_t env, const void *data, uint32_t size)
{
    uint64_t storage[4];
    if (size != sizeof(storage))
        return -1;
    memcpy(storage, data, size);
    return storage[0] != 0;
}

/* Guest declares const Packet * and a byte count. Signature (*~)i. */
int32_t copy_packet(wasm_exec_env_t env, const void *data, uint32_t size)
{
    Packet local;
    if (size != sizeof(local))
        return -1;
    memcpy(&local, data, size);
    return local.count != 0;
}
```

- **Byte storage.** The first copy verified with zero records checked. Scalar storage adds no record schema. The same principle applies to bounded byte copies into scalar storage. A recognized negative or excessive array count remains incomplete.
- **Extent.** The second copy verified one record. With separate, matching definitions for `Packet`, it also produced a `PRIVATE_RECORD_COPY` warning. A whole-object or whole-array `sizeof`, an exact constant count times the element size, or matching measured literal size can establish coverage. An unchanged length paired by `*~` can cover equal measured records. Different sizes through that length additionally require a supported preceding equality guard that exits on failure. A changed, truncated or unrelated length cannot establish this proof.
- **Prefix.** A smaller scalar or record may pair with a unique leading guest member at offset zero, including a nested leading member. The checker cannot infer the active union arm or select a non-leading field just because its size fits. An ambiguous prefix stays unverified.
- **Separate typed record.** `memcpy(&private_copy, typed, sizeof(private_copy))` can add an independent private-layout comparison. The reverse direction, `memmove` and recognized compiler builtins also count. A whole copy of the same declared type needs one comparison. Copies between record members or member arrays can expose differences in their element records.
- **Alignment and meaning.** Copying to a separate aligned local imposes no new alignment demand on the guest address. Direct in-place access retains that demand. Equal-size, equally aligned float and integer storage in a copy gives `LAYOUT_COPY_REPRESENTATION` because moving raw bits is plausible. A typed numerical interpretation can still mismatch.

A helper can change the meaning of an apparently harmless cast.

```c
static int present(uintptr_t address) { return address != 0; }

typedef struct { uint16_t id, flags; uint32_t count; } Legacy;
static int flags(uintptr_t address)
{
    return ((const Legacy *)address)->flags;
}

int32_t test_pointer(wasm_exec_env_t env, const Packet *p)
{
    return present((uintptr_t)p);    /* value use */
}

int32_t read_flags(wasm_exec_env_t env, const Packet *p)
{
    return flags((uintptr_t)p);      /* address recovered as another record */
}
```

With a typed `Packet *` guest and `(*)i`, both wrappers verify in the default scope. The optional check verified `test_pointer` and reported `read_flags` as unverified with `MEMORY_ROLE` even though `Packet` and `Legacy` both occupy eight bytes. The example illustrates a problematic reinterpretation. [`consumesAddress`](../utils/extractor/memory.cpp) and [`helper_memory`](../utils/checks/implementation_helpers.py) follow supported integer aliases, message fields, fixed and variadic positions, and direct calls across selected files. Printing, comparing or storing the integer alone is a value use. An unavailable definition limits what the checker can see.

Passing a pointer through `...` needs separate evidence. A printf-style attribute, a matching literal `%p` or a recognized body forwarding a `va_list` can establish value-only logging. `%s`, scanning or visible recovery of the address via `va_arg` can invalidate that assumption. These are ordinary helpers called **by** a wrapper. A variadic registered wrapper and the guest's packed variadic buffer have their own ABI rules.

## Layout measurement

[`layouts.py`](../utils/compiler/layouts.py) collects root records from declared pointees. Only the optional pass adds roots from recovered offsets, casts, copies and helpers. [`batches.py`](../utils/compiler/batches.py) groups them by translation unit. Guest measurements belong to one app. The native batch can serve multiple apps, including all required registration alternatives. A helper in another file can need its own measurement even if both files include the same header.

```mermaid
sequenceDiagram
    participant A as Audit
    participant B as Probe builder
    participant C as Build compiler
    participant O as Temporary object
    A->>B: Record roots and flags
    B->>C: Compile augmented C
    C->>O: Emit target data
    O-->>B: Read marked bytes
    alt Complete payload
        B-->>A: Measured layout
    else Batch fails
        B->>B: Split the batch and retry
        B-->>A: Facts and local failures
    end
```

For example, these are the kinds of expressions a compiler can evaluate for `Packet`. The actual [probe generator](../utils/compiler/probe.py) surrounds its payload with random marker words, checks the data width, tries both byte orders and requires exactly one matching region in the object. The generated object is never executed.

```c
const unsigned long long measurements[] = {
    sizeof(Packet), _Alignof(Packet),
    __builtin_offsetof(Packet, count), sizeof(((Packet *)0)->count)
};
```

The checker uses discovery facts for ordinary call types and direct scalar pointees, with additional ABI probes for `ccac`. Independent record probes supply evidence about data **in memory**. They cannot establish the full platform calling convention. A block-scope type that cannot be named from the probe, an ambiguous definition or a failed compiler measurement can leave the affected comparison unverified.

| Property | Rule in [`compare_record`](../utils/checks/compare.py) |
| --- | --- |
| Record shape | Compare total size, target byte order, data field count, names, offsets, sizes and categories. Equal total sizes alone do not prove agreement. |
| Explicit padding | A one-sided byte member occupying an entire measured gap gives `LAYOUT_PADDING` unverified by default. The optional pass can accept unreferenced byte storage matching the [padding convention](evidence.md#compiler-measurements). |
| Alignment | For direct access, the native root requirement must fit the guest guarantee. Guest alignment 1 versus native 4 fails. Guest 4 versus native 1 can pass. Nested packing changes show up in sizes and offsets. |
| Integers, enums, Boolean and float fields | Compare width and integer signedness. Plain `char` signedness differences get `CHAR_SIGNEDNESS`. Enum values pair by name or corresponding suffixes. The modeled Boolean occupies one byte and modeled real floats occupy four or eight. |
| Arrays and nested records | Compare fixed element counts, element types and nested shapes recursively. Flexible tails retain fixed-header and element checks. |
| Unions | Match alternatives by name and check promoted anonymous union membership. A completed comparison can carry `union_layout_only`. Active-arm choice is outside the proof. |
| Bitfields | Complement field expressions with initialized objects. Compare occupied-bit masks, width, bit-one representation, signedness and applicable enum values. Ordinary byte offsets alone cannot supply these facts. |
| Private definitions | Compatible renamed fields, extra unpaired enum constants or an enum fitting integer storage can be unverified under `LAYOUT_PRIVATE_FIELD`, `LAYOUT_PRIVATE_ENUM` or `LAYOUT_PRIVATE_TYPE`. Exchanged field names, changed paired values and measured byte differences still fail. A separate inferred definition can also produce a `PRIVATE_RECORD_COPY` warning. |
| Unsupported fields | Missing definitions, unsupported atomics, complex values or vectors can leave a comparison incomplete. Independent size and offset differences can still produce a mismatch. |

**Why `layout` and `check` can disagree.** I ran both on the six-import guest. With [`libc_wasi_wrapper.c`](../../../core/iwasm/libraries/libc-wasi/libc_wasi_wrapper.c) as the selected native source, `layout` measured the guest type name `__wasi_iovec_t` in both builds. It reported 8 versus 16 bytes and skipped the five imports without record roots. The [host type of that name](../../../core/shared/platform/include/platform_wasi_types.h#L422-L435) contains a native pointer and `size_t`. Provider resolution in both checks found the actual `fd_read` parameter, `iovec_app_t`. The measurements agree at eight bytes. The default leaves the embedded address unverified, while `--implementation` establishes the conversion. Use `layout` when the shared type names describe the objects that actually cross the boundary. Its guest-selected schema can miss additional host-only members hidden in padding.

## Reports and gates

```mermaid
flowchart TB
    S["Reviewed registration facts"] --> A["Check imports"]
    A --> B["Classify findings and coverage"]
    W["Exact waivers"] --> C["Ordinary verdict"]
    B --> C
    C -->|No baseline| R["Report and exit status"]
    C --> D["Compare active findings and toolchain"]
    E["Saved baseline"] --> D
    D -->|Keep original exit in report| R
    classDef check fill:#dff3ed,stroke:#28715a,color:#123f32
    classDef review fill:#fff2d9,stroke:#b5751a,color:#633c0d
    class C,R check
```

Inspect `scope` at the root and in each app. `interface` and `implementation` use separate baselines. Reports from the earlier checker with no explicit check scope are accepted only by `--implementation`. A body-aware verdict can pass for a proved unused pointer that conflicts with the declared interface. To require both results, gate on each invocation independently.

Read [`findings.py`](../utils/reporting/findings.py), [`waivers.py`](../utils/reporting/waivers.py) and [`baseline.py`](../utils/reporting/baseline.py) in that order when a report and process status seem to disagree.

| Question | Where to look |
| --- | --- |
| Was lookup complete? | Inspect `provider_complete`, registration-wide findings and any `candidate_provider` or `alternatives` before trusting a row. |
| How much was checked? | Distinguish `providers`, `imports`, `guest_records_probed`, `native_records_probed` and `records_checked`. The last counts complete root comparisons, including proved differences. Partial comparisons can find a mismatch while contributing zero. Finding counts and affected-import counts differ. |
| What did a person approve? | A reviewed registration can yield `stated`. An exact waiver can accept a warning or unverified finding on a named import. The original finding and reason stay in `waived`. Neither mechanism can waive a confirmed mismatch. |
| Why did the command exit this way? | Normally a confirmed mismatch wins with exit 1. Incomplete evidence or input errors give 2 in its absence. Otherwise the exit is 0. Warnings alone do not fail an ordinary run. |
| Did the gate regress? | With `--baseline`, inspect `baseline.original_exit_code` and `baseline_status`. New or changed mismatches give 1. Other new or changed active findings, including warnings, give 2. Known findings can remain visible on a passing run. Operational and policy errors remain active. An invalid baseline gives 2. |
| Was the build comparable? | Inspect `compilers.native`, `compilers.guest`, `toolchain.checker.version` and `toolchain.extractors`. Changed or missing provenance produces a note during comparison. `--strict-toolchain` makes it active. A source or executable digest identifies checker content, without proving which source produced the application artifact. |

The baseline matches apps by the supplied Wasm path and guest target, including transitions between single and multiple apps. Added apps contribute new findings and removed apps contribute resolved ones. Diagnostic locations are excluded from the signature and embedded source positions reduce to file names. Import names, member paths, measured values and duplicate counts still matter. Lint also checks for lost registrations by module and symbol.

For a release run, keep the unmodified report before applying policy. Check unexpected drops in providers or imports and investigate each mismatch. Review incomplete findings against the selected sources. A passing comparison against a baseline only answers whether the selected findings regressed.

## What the Linux runs showed

The split was tested on **20 December 2026** against the results at `fb29997d`, with x86-64 Linux, Python 3.12.3, LLVM/Clang 18.1.3 for the extractor, host Clang 18.1.3 and GCC 13.3.0, and wasi-sdk 29.0 with Clang 21.1.4. Each host was built from [`product-mini/platforms/linux`](../../../product-mini/platforms/linux/CMakeLists.txt) with exported compilation commands and `WAMR_BUILD_SIMD=0`. The runs used the same linked guest artifacts and databases, without waivers, statements or baselines. The earlier runtime test of the corrected getters is described below.

### Native registration inventory

| Host build | C units | Verified / providers | Distinct wrapper names | Lint exit |
| --- | ---: | ---: | ---: | ---: |
| Clang Release, builtin libc and WASI | 50 | 240 / 240 | 143 | 0 |
| Clang Debug, same libraries | 50 | 240 / 240 | 143 | 0 |
| Clang Release, plus pthreads | 53 | 262 / 262 | 165 | 0 |
| GCC Release, plus pthreads | 53 | 262 / 262 | 165 | 0 |
| Clang Release, plus WASI threads instead of pthreads | 54 | 241 / 241 | 144 | 0 |
| Clang Release, WASI threads only, both libc tables disabled | 44 | 1 / 1 | 1 | 0 |

The [native setup](../../../core/iwasm/common/wasm_native.c#L493-L535) registers the same 94 WASI rows under both `wasi_unstable` and `wasi_snapshot_preview1`. Together with 52 builtin `env` rows this gives 240 registrations. The pthread library adds 22. The threads-only build exposes `wasi.thread-spawn`. The Clang Debug and Release inventories agreed, as did the two pthread inventories when compared by module, field, signature, wrapper and status.

### Linked guests

Counts in each result column are **verified / mismatch / unverified**. The optional results reproduced the previous checker on these inputs.

| Guest and host configuration | Imports | Default interface | Optional implementation | Exit codes, default / optional |
| --- | ---: | ---: | ---: | ---: |
| [Linux fixture](../tests/fixtures/linux_guest.c), pthreads, each compiler | 6 | 5 / 0 / 1 | 6 / 0 / 0 | 2 / 0 |
| Same source with `TEST_SOCKET_BUFFER_SIZE`, each compiler | 8 | 7 / 0 / 1 | 8 / 0 / 0 | 2 / 0 |
| All active inline socket extensions, pthreads, each compiler | 48 | 39 / 0 / 9 | 39 / 0 / 9 | 2 / 2 |
| [`tcp_udp.c`](../../../core/iwasm/libraries/lib-socket/test/tcp_udp.c), Clang with WASI threads | 40 | 20 / 0 / 20 | 20 / 0 / 20 | 2 / 2 |
| [`nslookup.c`](../../../core/iwasm/libraries/lib-socket/test/nslookup.c), same host | 9 | 0 / 0 / 9 | 0 / 0 / 9 | 2 / 2 |

Each row describes one module. Several rows exercise the same imports. Every lookup in this table had `provider_complete: true`. The six-import fixture covers `env.clock`, `env.pthread_self`, `fd_read`, `sock_get_reuse_addr` and both socket buffer-size setters. The optional pass completes one record comparison for the descriptor in [the worked example](#worked-example-from-wamrs-fd_read). The eight-import variant adds both buffer-size getters. A [separate negative test](../tests/integration/test_linux.py) declares an incompatible 64-bit guest output and still gets a mismatch.

### Interpreting the 48 socket results

The [guest header](../../../core/iwasm/libraries/lib-socket/inc/wasi_socket_ext.h) has 49 socket facade definitions in its source text. The SDK supplies `sock_accept`, so the compatibility definition is inactive here. I retained the 48 active inline functions in a linked module and checked their observed imports. The additional native socket entries `sock_accept`, `sock_recv`, `sock_send` and `sock_shutdown` fall outside this particular probe. A first experiment retaining the inactive name and linking without libc introduced `env.__wasi_sock_accept`. That was a probe construction error and is excluded from the result.

| Import or group | Checker result | Interpretation after inspecting both sides |
| --- | --- | --- |
| `sock_get_recv_buf_size` and `sock_get_send_buf_size` | Both verified | The [guest](../../../core/iwasm/libraries/lib-socket/inc/wasi_socket_ext.h#L420-L488) and [native wrappers](../../../core/iwasm/libraries/libc-wasi/libc_wasi_wrapper.c#L1380-L1472) agree on four-byte WASI result storage. |
| `sock_addr_resolve` | Unverified | The [guest hints](../../../core/iwasm/libraries/lib-socket/inc/wasi_socket_ext.h#L96-L101) end with `hints_enabled`. The [native hints](../../../core/shared/platform/include/platform_wasi_types.h#L606-L619) declare `uint8_t _pad[3]`. The default reports `LAYOUT_PADDING`. The optional pass accepts the padding. Four enum-versus-integer comparisons give `LAYOUT_PRIVATE_TYPE` in both scopes. |
| `sock_addr_local`, `sock_addr_remote`, `sock_bind`, `sock_connect`, `sock_set_ip_add_membership`, `sock_set_ip_drop_membership` | Six unverified imports | The address discriminator is an enum on the guest and a fixed-width integer on the host. The observed values fit. `LAYOUT_PRIVATE_TYPE` leaves semantic equivalence open. |
| `sock_send_to` and `sock_recv_from` | Two unverified imports | In addition to the address kind, the descriptor has `buf` versus `buf_offset`. The checker cannot connect all uses to a translated address. The [helper code](../../../core/iwasm/libraries/libc-wasi/libc_wasi_wrapper.c#L2065-L2260) includes conversions. Missing evidence in the report does not establish a missing runtime conversion. |

For each host compiler, the default probed 11 guest and 11 native records. The optional check measured 18 native records because it also examined helper and inferred types. Every socket record comparison still had some unresolved evidence, giving zero completed record comparisons. The 39 verified calls include scalar and byte-pointer contracts that require no completed record comparison.

### Why the target changes the answer

The same linked socket guest was compared with two GCC builds of the Linux host. Both had 262 providers. The x86-32 build used `WAMR_BUILD_TARGET=X86_32` and `-m32` for C, C++ and assembly. The x86-64 build used the default target.

| GCC host | Before the fixes at `64cd5eb3` | After the fixes at `ba6e7c7b` |
| --- | --- | --- |
| x86-32 | 26 verified, 1 mismatch, 21 unverified | 26 verified, 0 mismatches, 22 unverified |
| x86-64 | 37 verified, 3 mismatches, 8 unverified | 39 verified, 0 mismatches, 9 unverified |

The old wrappers checked a four-byte destination and forwarded it to [`wasmtime_ssp_*`](../../../core/iwasm/libraries/libc-wasi/sandboxed-system-primitives/src/posix.c#L3273-L3301). The [POSIX getters](../../../core/shared/platform/common/posix/posix_socket.c#L481-L523) wrote a native `size_t` through that pointer. This occupied four bytes on x86-32 and eight on x86-64. Both builds used the same `(i*)i` registration signature. Lint could verify that the wrapper accepted a pointer without knowing the guest object's size.

The wrappers now call the existing [receive](../../../core/iwasm/libraries/libc-wasi/sandboxed-system-primitives/src/posix.c#L2623-L2644) and [send](../../../core/iwasm/libraries/libc-wasi/sandboxed-system-primitives/src/posix.c#L2689-L2710) `wasi_ssp_*` helpers. They retrieve the OS result in a local `size_t` and store the converted four-byte WASI result on success. The [socket-options sample](../../../samples/socket-api/wasm-src/socket_opts.c) checked the result and the next word in guest memory. Both getters passed on 32-bit GCC, 64-bit GCC and 64-bit Clang hosts.

The remaining difference in verified counts comes from narrow native parameters. The checker has a specific rule for the Linux x86-64 trampoline. On x86-32, 15 imports have `WRAPPER_NARROW` findings, including two that already have pointer or enum findings. That leaves 13 additional unverified imports.

### What the application builds add

**1. Missing SDK declarations.** The guest databases for [`tcp_udp`](../../../core/iwasm/libraries/lib-socket/test/tcp_udp.c) and [`nslookup`](../../../core/iwasm/libraries/lib-socket/test/nslookup.c) include the app and [`wasi_socket_ext.c`](../../../core/iwasm/libraries/lib-socket/src/wasi/wasi_socket_ext.c). The linker also takes code from the SDK's prebuilt `libc.a`. For example, the app can reach `wasi_snapshot_preview1.fd_write` through libc. The linked module provides the import name and Wasm slots. The public header declares a C entry point such as `__wasi_fd_write`, while the mapping to the actual import resides in a library translation unit outside this database.

I found the corresponding import references for all 13 missing declarations in `tcp_udp` and all eight in `nslookup` in the SDK archive member `__wasilibc_real.o`. Every import in both applications had a resolved native provider. `GUEST_DECLARATION` identifies the missing guest evidence. Supplying matching SDK source and compilation commands would make those declarations available for analysis. A future SDK integration would need to tie that evidence to the exact library release, target and options. Guessing the declaration from an `i32` slot could invent a pointer contract.

**2. Descriptor snapshots.** For `sock_send_to` and `sock_recv_from`, the guest's `buf` pointer and the host's `buf_offset` integer both occupy bytes 0–3 of an eight-byte descriptor. The length occupies bytes 4–7. The [wrapper](../../../core/iwasm/libraries/libc-wasi/libc_wasi_wrapper.c#L2036-L2266) copies the descriptors into a local snapshot. Separate helpers translate offsets from that copy. The checker sees a renamed field and cannot establish the full path from the original parameter through the snapshot to the conversion. It reports `LAYOUT_PRIVATE_FIELD` and `LAYOUT_POINTER`. A stronger rule would have to preserve the association through the copy and reject a changed offset, a different array or a different element. By contrast, [`fd_read`](#worked-example-from-wamrs-fd_read) translates the offset from the original descriptor in the wrapper itself.

**3. Enum meaning.** The guest declares an enum for the address kind. The host uses `uint32_t` with separate macros. Compile-time assertions confirmed four-byte width and alignment and matching `IPv4 = 0` and `IPv6 = 1` on the tested x86-64 builds. The integer type itself carries no link to those macros. Knowing that the numbers fit cannot distinguish those definitions from a pair of accidentally reversed constants. This affects nine socket imports, including both descriptor cases. A richer check would need explicit evidence pairing the constants and their values. `--check-scalar-enums` applies to two enum declarations at the call boundary and cannot settle this field comparison.

For `sock_addr_resolve`, both hints records measure 12 bytes with alignment 4 and meaningful offsets 0, 4 and 8. The host's `_pad` exactly fills bytes 9–11, which leaves member correspondence unverified by default. Additional uncertainty concerns `type` and `family` in the hints and `addr.kind` and `type` in the output. Both scopes leave the import unverified. In total, `tcp_udp` has 13 missing declarations and seven other incomplete imports. `nslookup` has eight missing declarations and the unresolved evidence for `sock_addr_resolve`.

The [Linux](../tests/integration/test_linux.py), [libc](../tests/integration/test_libc_allocations.py), [review sample](../tests/integration/test_review_sample.py), [explicit padding](../tests/integration/test_explicit_padding.py) and [layout](../tests/integration/test_layout_scope.py) integration tests cover these comparisons. Some tests require a mismatch or an incomplete result. A passing test suite means those expected outcomes were observed. The original embedded project, Windows build and licensed MetaWare compiler were outside this run.

## Why the reviews kept finding problems

The core approach held up where the checker could identify the correct objects and measure them. The repeated weakness was in **deciding what the evidence justified**. Both directions mattered. Losing a possible provider made an unsafe pass possible. Rejecting a routine table reader could remove every provider and make the tool unusable. Many failures were reproducible in a single C build.

| Earlier decision | What went wrong | Lesson applied now |
| --- | --- | --- |
| Identify writes and calls by their immediate syntax | V7 and V24 missed changes through a row alias or a helper result. C12 treated a read-only lookup as mutation. | Follow the origin of the table and distinguish a proved read from a write or unknown escape. Test all three. |
| Assume a short setup function and use source order | C13 hit a depth limit in an expanded logging macro. V9–V11 missed conditional operands and early success. V30 discarded an alternative branch. | Check execution and precedence separately. Exercise real macro expansions, cleanup and both branch orders. |
| Treat the caller's type as the helper's type | V13 missed a different layout in a separately compiled helper. V14 reused an anonymous record's measurement under an ambiguous name and location. | Keep the owning translation unit, enclosing declaration and actual compiler command attached to the measurement. |
| Classify all pointer references or variadic arguments alike | C14 treated logging as a memory access. V19 and V27 exposed real consumers. The integer-printing rule from C28 then missed pointer recovery in V29. | Track the specific argument to the visible use. Compare a printer, a reader and a reader of a different slot. |
| Treat a copy as all bytes or as the entire record | V12 and V20 missed typed copies. V25 inferred too much from a prefix. C33 rejected valid byte storage after a stricter scalar rule. | Check source, destination, direction, extent and whether access is in place. V12 and V20 now give measured mismatches where earlier versions gave unverified results. |
| Treat compiler replay as simple flag forwarding | P5, P9 and P10 exposed side outputs and overwritten objects. The initial response to P5 also rejected normal vendor flags in P7. | Check real command variants and preserve sentinel build outputs during tests. Verify the selected compiler and feature settings. |
| Use diagnostic text and positions as stable identity | G2 treated a comment as a regression and rejected added apps. A lint baseline could also miss a lost provider. | Compare semantic evidence and coverage independently. Test source movement, changed imports, removed registrations and compiler drift. |

The [first embedded evaluation](../../../PR_REVIEW.md#evaluation-on-an-embedded-project) recorded zero providers and 287 unverified imports on unchanged sources. The [second](../../../PR_REVIEW.md#second-evaluation-on-the-embedded-project) stopped on vendor flags. The [third](../../../PR_REVIEW.md#third-evaluation-on-the-embedded-project) recovered 160 providers and reported 246 verified, 12 mismatched and 29 unverified imports. The [fourth](../../../PR_REVIEW.md#fourth-evaluation-on-the-embedded-project) regressed one valid byte copy. These are historical runs on 19 apps. The fourth review used a scratch build to confirm a proposed fix. A current production result still requires the original project and toolchain.

The reviews also exposed a test-design problem. A single reproducer can pass while a neighboring case goes wrong. For a new rule, pair a passing example with a proved mismatch and a case missing the evidence needed to decide. Then compare per-import verdicts, coverage and build-directory contents on the real toolchains. The [review sample](../../../samples/wasm-api-check-review/README.md) is useful for regression testing, but some of its acceptance criteria allow either a mismatch or an unverified result.

## Reproduce the Linux checks

Use Linux x86-64 and [build the extractor](../README.md#build-the-checker) first. Use a matching extractor, Clang 18 as `clang`, GCC 13 as `gcc` and wasi-sdk 29 at `/opt/wasi-sdk`. For the regression suite, run the following in the checker directory with pytest installed.

```sh
python3 -m pytest -q tests/integration/test_linux.py \
    tests/integration/test_libc_allocations.py tests/integration/test_review_sample.py \
    tests/integration/test_layout_scope.py tests/integration/test_explicit_padding.py
```

For the inventory and linked results, run the following blocks in the same Bash session from the repository root. All build artifacts and JSON files go under a fresh directory. The commands use the repository's guest build helper. It records each compile command, then uses `wasm-ld` with `--no-entry --allow-undefined --export=run` for the small probes.

```bash
set -e
export OUT="$(mktemp -d)"
export TOOL="$PWD/test-tools/struct-layout-checker"
echo "Reports in $OUT"

build_linux_host() {
    local name=$1 cc=$2 mode=$3
    shift 3
    cmake -S product-mini/platforms/linux -B "$OUT/$name" \
        -DCMAKE_C_COMPILER="$(command -v "$cc")" -DCMAKE_BUILD_TYPE="$mode" \
        -DCMAKE_EXPORT_COMPILE_COMMANDS=ON -DWAMR_BUILD_SIMD=0 "$@"
    cmake --build "$OUT/$name" --target iwasm --parallel 3
    python3 "$TOOL/main.py" lint --native-db "$OUT/$name" \
        --format json > "$OUT/$name.json"
}

build_linux_host release clang Release
build_linux_host debug clang Debug
build_linux_host pthread-clang clang Release -DWAMR_BUILD_LIB_PTHREAD=1
build_linux_host pthread-gcc gcc Release -DWAMR_BUILD_LIB_PTHREAD=1
build_linux_host wasi-app clang Release -DWAMR_BUILD_LIB_WASI_THREADS=1
build_linux_host threads clang Release -DWAMR_BUILD_LIB_WASI_THREADS=1 \
    -DWAMR_BUILD_LIBC_BUILTIN=0 -DWAMR_BUILD_LIBC_WASI=0
```

The socket probe retains the addresses of the **typed inline functions** to keep their forwarded imports reachable. The name selection below follows this revision's header formatting after preprocessing with the guest compiler. Check the count if the header or SDK changes. The two application builds split the [socket test build commands](../../../core/iwasm/libraries/lib-socket/test/build.sh) into compilation and linking to capture both C inputs.

```bash
PYTHONPATH="$TOOL" python3 - <<'PY'
import json, os, re, subprocess
from pathlib import Path
from tests.integration.cli_helpers import build_guest

out = Path(os.environ["OUT"])
lib = Path.cwd() / "core/iwasm/libraries/lib-socket"
include = "-I" + str(lib / "inc")
cc = "/opt/wasi-sdk/bin/clang"
fixture = Path(os.environ["TOOL"]) / "tests/fixtures/linux_guest.c"
for name, extra in [("linked", []), ("getter", ["-DTEST_SOCKET_BUFFER_SIZE"])]:
    (out / name).mkdir()
    build_guest(fixture, out / name, "wasm32-wasi", "-O1", include, *extra)

header = """#include <stdbool.h>
#include <stdint.h>
#include <sys/types.h>
#include <sys/socket.h>
#include <wasi/api.h>
#include "wasi_socket_ext.h"
"""
expanded = subprocess.check_output(
    [cc, "--target=wasm32-wasi", "-O1", include, "-E", "-P", "-xc", "-"],
    text=True, input=header)
names = re.findall(r"^(__wasi_sock_\w+)\(", expanded, re.M)
print("Active socket facades", len(names))
probe = out / "active"
probe.mkdir()
source = probe / "sockets.c"
source.write_text(header + "\n".join(
    f"__attribute__((used)) static __typeof__(&{f}) keep_{f} = &{f};"
    for f in names) + "\nint run(void) { return 0; }\n")
build_guest(source, probe, "wasm32-wasi", "-O1", include)

options = [cc, "--target=wasm32-wasi-threads", include, "-pthread", "-ftls-model=local-exec"]
for app in ("tcp_udp", "nslookup"):
    directory = out / app
    directory.mkdir()
    db = []
    for src in (lib / "src/wasi/wasi_socket_ext.c", lib / f"test/{app}.c"):
        args = [*options, "-c", str(src), "-o", src.stem + ".o"]
        subprocess.run(args, cwd=directory, check=True)
        db.append(dict(file=str(src), directory=str(directory), arguments=args))
    (directory / "guest_commands.json").write_text(json.dumps(db))
    subprocess.run([*options, "-Wl,--allow-undefined", "-Wl,--strip-all,--no-entry",
                    "-Wl,--export=__heap_base", "-Wl,--export=__data_end",
                    "-Wl,--shared-memory,--max-memory=10485760",
                    "-Wl,--export=malloc", "-Wl,--export=free",
                    "-o", "main.wasm", "wasi_socket_ext.o", app + ".o"],
                   cwd=directory, check=True)
PY
```

Some reports intentionally have a nonzero status. This last block runs both scopes, saves each result separately and checks that the process and JSON exit codes agree.

```bash
PYTHONPATH="$TOOL" python3 - <<'PY'
import json, os, subprocess, sys
from pathlib import Path

out = Path(os.environ["OUT"])
checker = Path(os.environ["TOOL"]) / "main.py"
runs = [(host, guest) for host in ("pthread-clang", "pthread-gcc")
        for guest in ("linked", "getter", "active")]
runs.extend([("wasi-app", "tcp_udp"), ("wasi-app", "nslookup")])
for host, guest in runs:
    args = ["--native-db", out / host, "--guest-db", out / guest / "guest_commands.json",
            "--wasm", out / guest / "main.wasm", "--format", "json"]
    for scope, flags in [("interface", []), ("implementation", ["--implementation"])]:
        result = subprocess.run([sys.executable, checker, "check", *flags, *args],
                                stdout=subprocess.PIPE)
        report = json.loads(result.stdout)
        assert report["scope"] == scope and report["exit_code"] == result.returncode
        (out / f"{host}-{guest}-{scope}.json").write_bytes(result.stdout)
        print(host, guest, scope, result.returncode, report["coverage"])
PY
```

To repeat the `fd_read` comparison by type name, run `layout` against the same guest. The example expects the checker to return 1 and captures the status so the shell can continue.

```bash
layout_rc=0
python3 "$TOOL/main.py" layout --native-db "$OUT/pthread-clang" \
    --native-source "$PWD/core/iwasm/libraries/libc-wasi/libc_wasi_wrapper.c" \
    --guest-db "$OUT/linked/guest_commands.json" --wasm "$OUT/linked/main.wasm" || layout_rc=$?
test "$layout_rc" -eq 1
```
