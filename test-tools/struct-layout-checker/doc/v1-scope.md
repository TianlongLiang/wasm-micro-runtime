# WAMR C interface checker v1

**Scope decision and migration from `fb29997d`**

## One-minute review

**Default `check` verifies the declared interface.** It compares the linked Wasm import, the guest C declaration, the selected WAMR registration and the native wrapper declaration, including explicitly shared types. Registration discovery and typed guest facade recognition stay enabled. The native wrapper's internal use of each parameter is unchecked.

**Run `check --implementation` separately** for the previous body-aware assessment. The JSON scopes are `interface` and `implementation`. Each invocation has its own coverage, findings, exceptions, baseline and exit code. Run both jobs to require both results. A pass in either one cannot establish that the other passed.

| Question | Short answer |
| --- | --- |
| Does a typed wrapper reading the wrong type occur in production? | The reviews show a related erased-pointer case. They do not establish that the exact `Packet *` to `LegacyPacket *` cast occurred in the embedded project. |
| Should padding be explicit? | Prefer the same explicit bytes in both declarations for a shared binary format. Identical implicit gaps can be compatible. A rule requiring every gap to be explicit is a separate project policy. |
| Do we need header-only support? | No production dependency on it. Keep SDK reconstruction outside v1. A missing declaration remains unverified. |
| What is `MEMORY_ROLE`? | A diagnostic about what an argument or result represents. The role can be unknown or provably inconsistent. |
| Should both example wrappers be unverified? | `enqueue_native` lacks a declared record type on the host. Leave it unverified. `publish_native` can pass as a byte buffer if both declarations and `*~` agree. |

**Main tradeoff.** An erased-pointer wrapper affected six production apps. The default blocks it for missing type evidence. The optional analysis can identify the specific alignment problem. Conversely, the optional analysis may skip a proved unused pointer whose declaration still conflicts with the guest. Keep both results when evaluating a migration.

[Padding](#1-can-layout-alone-identify-padding) · [Header-only guests](#2-what-can-we-check-with-guest-headers-alone) · [Current implementation](#3-what-does-the-checker-analyze-today) · [Production evidence](#4-which-checks-came-from-production) · [Scope and replay results](#5-what-does-v1-verify)

## 1. Can layout alone identify padding?

The compiler can establish where a record has unoccupied bytes. Consider two separately compiled definitions.

```c
/* Guest */
struct Packet {
    uint32_t id;
    uint8_t type;
    uint32_t value;
};

/* Native */
struct Packet {
    uint32_t id;
    uint8_t type;
    uint8_t whatever[3];
    uint32_t value;
};
```

| Byte offsets | Guest | Native |
| --- | --- | --- |
| 0–3 | `id` | `id` |
| 4 | `type` | `type` |
| 5–7 | Implicit padding | `whatever[3]` |
| 8–11 | `value` | `value` |

If the measured sizes, alignment requirements and corresponding fields agree, the native array occupies exactly the guest's gap. Its name plays no part in that calculation. The same method works for trailing padding by comparing the end of the final field with `sizeof(struct Packet)`.

What the bytes **mean** is a separate question. A native implementation might read `whatever[0]` as a status flag. The guest declaration gives the caller no reason to initialize that byte. An identical diagram would describe both unused padding and a meaningful extra field.

| Objective | Evidence needed |
| --- | --- |
| Verify the physical placement of the common fields | Compiler-measured sizes, offsets, alignments and occupied spans |
| Verify an identical declared set of fields | The declarations, including additional members |
| Establish whether the extra bytes carry application data | A contract, review or evidence about actual use |

**Default behavior.** [`_implicit_gaps` and `_data_fields`](../utils/checks/compare.py#L197-L265) pair the remaining fields and report an unmatched byte or byte array occupying an exact gap as `LAYOUT_PADDING`, unverified. Neither renaming the field nor reading it in a body can change this decision. Independent layout differences remain active.

**Optional behavior.** The implementation-aware check retains the [padding convention](../utils/compiler/layouts.py) and checks [field references in selected files](../utils/compiler/discovery.py#L63-L77). An unreferenced `pad1`, `_pad0` or `padding_1` can qualify for the padding exception. `paddings` and `whatever` do not. The [evidence reference](evidence.md#compiler-measurements) explains when a gap can be established.

### If the project requires explicit padding

For newly designed shared records, prefer a common header with an explicit byte array wherever the format reserves bytes. Check the measured offsets and total size on each target. Even explicit bytes do not prevent a compiler from adding further padding.

| Declarations and measurements | Interface result | If explicit padding is mandatory |
| --- | --- | --- |
| Both declare the same bytes and all measurements agree | Verified | Pass if there are no remaining gaps. |
| Both leave the same implicit gap | Verified for this pair of builds | Flag the gap as a policy violation. |
| Only one side declares a member in the other's exact gap | Unverified member correspondence, with the member and byte range reported | Require matching declarations. |
| A common data member moves, the record size differs or the native alignment requirement exceeds the guest guarantee | Mismatch | Fix the incompatible declarations. |

For example, WAMR's [guest address hints](../../../core/iwasm/libraries/lib-socket/inc/wasi_socket_ext.h#L96-L101) and [host address hints](../../../core/shared/platform/include/platform_wasi_types.h#L606-L619) agree on size and meaningful offsets. Only the host names bytes 9–11. The interface check reports this uncertainty. The optional check accepts the padding convention. Enum representation remains unverified in both.

## 2. What can we check with guest headers alone?

**Production assumption.** Use the real guest sources, their compilation database and the linked `.wasm`. The following header experiment explains existing behavior. It does not introduce a requirement to generate substitute callers or reconstruct a precompiled SDK.

```c
/* api.h */
#include <stdint.h>

typedef struct {
    uint32_t id;
    uint32_t count;
} Packet;

__attribute__((import_module("port"), import_name("read")))
extern int read(const Packet *packet);
```

The guest input can be as small as this.

```c
/* probe.c */
#include "api.h"
```

Record a compile command for `probe.c` with the matching guest target, SDK, include paths, feature definitions and ABI options. Supply that database through `--guest-db` together with the actual application passed to `--wasm`. The linked module already identifies `port.read`, so this example needs no dummy call. The compiler must see the complete definition of `Packet` to measure its layout.

```sh
python3 main.py check --native-db host/compile_commands.json \
    --guest-db guest/guest_commands.json --wasm guest/app.wasm
```

The [guest resolver](../utils/checks/guest.py#L29-L91) matches the linked module and field to the selected declarations. The [extractor](../utils/extractor/records.cpp#L243-L387) also recognizes certain typed inline functions that forward to integer-based imports.

### What does `-x c` actually compile?

```sh
/opt/wasi-sdk/bin/clang --target=wasm32-wasi -x c -c api.h -o api.o
```

- `-x c` tells Clang to parse the following input as a C translation unit despite its `.h` extension. The [checker applies the same language selection](../utils/compiler/commands.py#L297-L314).
- `--target=wasm32-wasi` selects the guest target. `-c` stops after compilation. Running the command above produces a relocatable WebAssembly object, `api.o`.
- In this experiment `wasm-objdump -x api.o` showed a linking section and a linear-memory import. There was **no function import** for `port.read`. Merely declaring a function does not force the linker to retain a call.

The checker reads the recorded command, [preprocesses the C input](../utils/compiler/clang.py) and extracts declarations. When it needs measurements, it [compiles temporary C with additional expressions](../utils/compiler/probe.py#L111-L170) and reads values from the resulting object. The original `api.o` is not required as an input to `check`. The separate [Wasm reader](../utils/extractor/wasm.cpp) requires a linked module for `--wasm` and rejects a relocatable object.

### What the temporary experiments established

| Input supplied for the same linked import | Observed result |
| --- | --- |
| Original application source | Verified |
| Translation unit containing only `#include "api.h"` | Verified |
| Header selected directly with `-x c` | Verified |
| A bare `.h` entry without an explicit C language setting | Input error |
| A header changed to widen a record member | Layout mismatch |

I repeated the comparison on the real [WAMR socket extension header](../../../core/iwasm/libraries/lib-socket/inc/wasi_socket_ext.h). The original probe and the include-only translation unit each produced **39 verified, zero mismatched and nine unverified** imports. All 48 individual verdicts matched.

**Important limitation.** A separate test used a typed facade that forwards `Packet *` to a raw `uint32_t` import. The application bypassed that facade. With the application source, the checker saw the bypass and returned `MEMORY_ROLE` unverified. With only the header and the **same linked Wasm module**, the checker saw the facade and verified the import. With only the raw integer declaration, the memory role was unverified again. An include-only result establishes compatibility with the supplied header. It cannot establish that every caller followed it.

### What if the module is also missing?

Generate a small application that references the desired SDK functions, retain those references through linking, and run `check` on the synthetic module. This tests the selected SDK surface. It does not identify the imports that a particular production application actually uses. The [Linux reproduction](implementation.md#reproduce-the-linux-checks) uses this approach.

| Available inputs | Scope |
| --- | --- |
| Actual Wasm module and matching headers | Check the linked imports against the supplied declarations. |
| Headers and a generated Wasm module | Check the API surface retained by the synthetic link. |
| Actual Wasm module and a usable guest database missing some declarations | Check available evidence. Missing declarations produce `GUEST_DECLARATION` for the affected imports. |
| No usable guest compilation input | `check` cannot perform guest discovery. Native `lint` remains available. |
| Headers without any linked Wasm module | There is currently no header-only CLI mode for checking the entire guest API. Both `check` and `layout` require a module. |

A public declaration such as `write(int fd, const void *buf, size_t count)` may reach `wasi_snapshot_preview1.fd_write` through a precompiled libc implementation. The public function and the actual import have different names and argument shapes. Including the public header cannot reconstruct the missing mapping. For v1, I would leave that evidence unresolved and keep SDK-specific reconstruction outside scope.

## 3. What does the checker analyze today?

```text
Shared checks
|
+-- Discover the interface
|   +-- Linked imports and guest declarations or typed facades
|   +-- Registration calls, tables and selected wrappers
|
+-- Compare calls and data
|   +-- Wasm slots, WAMR signatures and native parameter types
|   +-- Compiler measurements of the declared shared types
|
Optional --implementation only
|
+-- Inspect native wrapper use
    +-- Casts, byte copies, offsets and validation calls
    +-- Helper arguments and separately compiled helper types

Each invocation produces its own per-import verdict.
```

The distinction is **why** the checker reads a body. A getter or setup function can establish which table exports a symbol. A guest inline facade can supply the only typed declaration of a pointer. Following a native wrapper's internal casts and copies answers a further question about implementation behavior.

### What is MEMORY_ROLE?

The Wasm slot `i32` can carry a number or a guest address. A `*` tells WAMR to convert an address. It cannot describe the bytes at that address. Both scopes use [the conversion and address rules](../utils/checks/contracts.py). The optional pass uses [implementation evidence](../utils/checks/implementation.py). `MEMORY_ROLE` concerns the Data Layout check. `ADDRESS_ABI` concerns the declared address representation. Read the level, status, path and message together.

| Example | What today's result means |
| --- | --- |
| A raw integer import has no reliable typed facade for a converted pointer | `MEMORY_ROLE`, unverified. The actual pointee is unknown. |
| Both sides use `void *` with only `(*)i` and no usable evidence of a role | `MEMORY_ROLE`, unverified. A pointer alone supplies no buffer length or record type. |
| Only with `--implementation`, a wrapper declares one record type and reads the pointer through another | `MEMORY_ROLE`, unverified. A separate comparison of the declared layout can still succeed. |
| A `$` string conversion is paired with a record pointer | `MEMORY_ROLE`, mismatch. The declaration conflicts with the conversion rule. |

Both scopes retain checks that follow from declarations and signature codes. `GUEST_DECLARATION` means the checker could not select a guest declaration. `LAYOUT` or `LAYOUT_ALIGNMENT` can establish a specific difference once the types are known.

### A controlled comparison

I tested two versions of the same registered wrapper. The guest and native declarations agreed on `Packet *` in both versions. Only the wrapper body changed.

```c
typedef struct { uint32_t id, count; } Packet;
typedef struct { uint16_t id, flags; uint32_t count; } LegacyPacket;

/* Version A */
int wrap(wasm_exec_env_t env, const Packet *p)
{
    return p->id;
}

/* Version B, compiled separately with the same declaration */
int wrap(wasm_exec_env_t env, const Packet *p)
{
    return ((const LegacyPacket *)p)->flags;
}
```

| Current mode | Version A | Version B |
| --- | --- | --- |
| `lint` | Pass | Pass |
| `layout` | Pass | Pass |
| `check` | Verified | Verified for the declared interface |
| `check --implementation` | Verified | Unverified, `MEMORY_ROLE` |

Both versions completed one declared record comparison. The [separation tests](../tests/integration/test_check_scope.py) exercise casts, helpers, private copies and unused pointers without changing the declared interface. The separate `layout` command does not establish the registered provider or check its signature.

The wrapper author should use the declared type or perform an explicit conversion. Equal record sizes do not justify reading one type as another. Version B was a controlled test. I found no report of that exact typed-pointer cast in the embedded evaluation. The production example below starts with an *erased* native parameter, so the checker can already detect missing type evidence at the interface.

### Where the two scopes separate

| Responsibility | Current code | Scope |
| --- | --- | --- |
| Linked module and guest declaration selection | [`wasm.cpp`](../utils/extractor/wasm.cpp), [`guest.py`](../utils/checks/guest.py), [`records.cpp`](../utils/extractor/records.cpp#L243-L387) | Keep import discovery and bounded facade recognition. |
| Registration setup, getters, loops and precedence | [`native.cpp`](../utils/extractor/native.cpp#L2431), [`registration_loop.cpp`](../utils/extractor/registration_loop.cpp), [`providers`](../utils/checks/bindings.py#L266) | Keep the evidence needed to identify providers. |
| Signature, argument and result checks | [`signatures.py`](../utils/checks/signatures.py#L71) | Keep. |
| Compiler measurements and recursive field comparison | [`layouts.py`](../utils/compiler/layouts.py), [`probe.py`](../utils/compiler/probe.py), [`compare.py`](../utils/checks/compare.py) | Both scopes use compiler measurements. The padding rules differ. |
| Native casts, copies, offsets, helper calls and pointer roles | [`memory.cpp`](../utils/extractor/memory.cpp#L973), [observation collection](../utils/extractor/memory.cpp#L1640-L1663) | Only the optional pass extracts wrapper memory observations. |
| Cross-function evidence and additional helper measurements | [`helper_memory`](../utils/checks/implementation_helpers.py#L87), [`_check_helper_layouts`](../utils/compiler/batches.py#L113) | Helper inference and extra measurements are optional. Both scopes resolve the wrapper itself across files. |
| Memory contracts | [`_check_provider`](../utils/audit.py#L85) uses the selected [declaration](../utils/checks/contracts.py) or [implementation](../utils/checks/implementation.py) check. | Only the selected checker supplies memory findings and coverage. |

The default extractor skips `memoryFacts` and field-use metadata. The default provider and measurement paths exclude helper summaries and inferred records. A local copy can therefore neither add a probe nor remove a declared comparison in the default check.

## 4. Which checks came from production?

The embedded-project observations below come from [`PR_REVIEW.md`](../../../PR_REVIEW.md). They are historical results from the review author. The header and wrapper experiments above were separate local tests. There was a production reason to examine some inferred types. The evidence for following arbitrary chains of helpers is much weaker.

| Case | Evidence | Effect of a declaration-focused scope |
| --- | --- | --- |
| [C14 — erased pointer and validation helper](../../../PR_REVIEW.md#c14-a-helper-that-prints-its-pointer-argument) | One embedded wrapper read a packed guest record through an unpacked private type. The guest guaranteed alignment 1 and the native type required 4. Logging in a validation helper prevented the checker from reporting this difference in six apps. | The native declaration exposes only bytes. The default reports an unresolved memory contract. The optional check can diagnose alignment. |
| [V13 — separately compiled helper](../../../PR_REVIEW.md#v13-a-typed-helper-built-with-another-definition) | A review reproducer compiled a helper with a wider record definition than the wrapper saw. The review did not establish that this incompatible helper occurred in the embedded project. | The public declaration cannot establish the private helper's layout. Checking this requires the helper's own compilation command and measurements. |
| [V23 — copying member arrays](../../../PR_REVIEW.md#v23-a-member-array-copied-into-another-element-layout) | A production wrapper copied three member arrays into private element types. The [three additional comparisons passed](../../../PR_REVIEW.md#status-of-items-v19-to-p8). | The default checks the shared record. The optional pass also checks internal copies. |
| [C33 — byte-buffer regression](../../../PR_REVIEW.md#fourth-evaluation-on-the-embedded-project) | Both sides declared bytes and a size. A stricter copy rule treated local `uint64_t` storage as layout evidence and regressed one valid import. | The declared byte contract can pass without analyzing local storage. |
| [C28 — printing an address](../../../PR_REVIEW.md#c28-an-address-printed-as-an-integer) and [V29 — recovering an address](../../../PR_REVIEW.md#v29-an-address-passed-on-as-an-integer) | Review samples exposed opposite mistakes in integer and variadic argument handling. The reviews do not establish that these specific failures occurred in the embedded project. | These are implementation-use diagnostics. They need no special rules in a declaration-only verdict. |

### Why C14 matters most

Here is a simplified version of the [review example](../../../PR_REVIEW.md#c14-a-helper-that-prints-its-pointer-argument).

```c
int enqueue_native(wasm_exec_env_t env, uint8_t *bytes)
{
    const NativeJob *job = (const NativeJob *)bytes;
    if (!check_buffer(env, bytes, sizeof(*job)))
        return -1;
    return enqueue_service(job);
}
```

The guest supplies a typed record. The wrapper signature supplies `uint8_t *`. Only the cast reveals `NativeJob`. When `check_buffer` printed the address with `%p`, an earlier rule interpreted that as a use of the pointee and discarded the inferred record. That hid a real alignment difference. The [production assessment](../../../PR_REVIEW.md#evaluation-on-an-embedded-project) counted six affected imports across six apps, all from the same wrapper.

**Leave this case unverified in v1.** The guest expects a record and the host exposes only a byte pointer. Without a comparable native record there is no basis for a layout pass. The wrapper author could expose the actual shared type in the declaration. Until then a strict gate should continue to block this case. Automatically accepting all `MEMORY_ROLE` findings could conceal the alignment problem.

The [WAMR socket getter bugs](implementation.md#why-the-target-changes-the-answer) illustrate the opposite case. The declarations already exposed four-byte guest storage versus eight-byte native storage on x86-64. The interface comparison caught that difference. Tracing the implementation separately established the actual write width.

### Why C33 points in the other direction

```c
int publish_native(wasm_exec_env_t env, const void *data, uint32_t size)
{
    uint64_t values[4];
    if (size != sizeof(values))
        return -1;
    memcpy(values, data, size);
    return publish(values);
}
```

**Verify the byte-buffer contract in v1** when both sides declare bytes, the registration uses `*~` and the following argument is a compatible byte length. The local destination type says little about the guest's schema. The [fourth evaluation](../../../PR_REVIEW.md#fourth-evaluation-on-the-embedded-project) recorded one previously verified import becoming unverified because of this extra analysis.

If the registration instead says `(*i)i`, the second slot is just an integer. A parameter named `size` cannot by itself establish byte units. For two `void *` declarations without other contract evidence, leave the memory role unverified. In neither case does a declaration check establish the correctness of the local copy.

## 5. What does v1 verify?

Each import reports two independent results. `call_abi` covers call slots and the declared representation of a guest address. `data_layout` covers pointee evidence, with `not_applicable` when no object comparison applies. A verified Call ABI alone cannot clear a missing memory contract. Both results describe the evidence before policy. Only the optional pass uses native implementation evidence.

| Situation | Default interface verdict |
| --- | --- |
| A wasm32 data pointer is returned through `i` | The result must be a native unsigned 32-bit integer. Equivalent typedefs pass. The checker does not infer the validity of the returned address. |
| A guest `Packet *` is passed as an explicit integer offset | Native `uint32_t` satisfies the call rule. The memory contract stays unverified without a native pointee. A signed offset fails the call rule. |
| A raw guest `i32` carries a converted address | The ABI can verify while the missing pointee stays unverified. |
| Both sides declare `Packet *` and the measured layouts agree | Verified for the declared interface |
| Both declare `Packet *` with incompatible measured layouts | Mismatch |
| Different struct nesting or union arms happen to give identical sample bytes | The structural rules remain strict. The API owner should align the shared definitions. |
| Guest declares `Packet *` while the native side declares `void *` | Unverified memory contract |
| Both declare byte buffers with a valid `*~` contract | Verified byte-buffer contract |
| Declarations agree but the wrapper casts to `LegacyPacket *` | Declared interface verified, implementation usage unchecked |
| Wrapper copies into another private record or calls arbitrary helpers | Internal processing outside the interface verdict |
| Embedded pointer needs application-specific translation | Unverified address translation. Only the optional check follows native conversions. Independent size and offset mismatches still fail. |
| The argument is a pointer list such as `Packet **` | Unverified. The outer conversion alone cannot establish the address space of each element. |

```text
Default check

Guest C and build settings --> Typed declarations -----+
Linked Wasm module ----------> Function imports -------+
Native C and setup code -----> Registered wrappers ----+
                                                       |
                                                       v
                                          Compare ABI and declared layouts
                                                       |
                                                       v
                                               Interface verdict

Optional separate analysis

Wrapper bodies and helpers --> Inferred uses --> Implementation diagnostics
```

**A practical separation test.** Keep the declarations, linked type, registration and compiler flags fixed. Change the native wrapper from a direct read to a cast, a copy or a helper call. The interface verdict must stay the same. Only the implementation diagnostics may change. Changing the registered table, signature or an explicitly shared type must still affect the interface check.

### Comparison with the previous checker

At the initial scope split in `7ac53933`, I replayed the four [review sets](../../../samples/wasm-api-check-review/README.md) on Linux with GCC 13, LLVM 18 and wasi-sdk 29. The optional check preserved the previous import and provider verdicts, diagnostic codes and paths, measured comparisons, coverage and exit statuses across all 76 configurations, including the unchanged lint runs. The table counts **217 import occurrences** across configurations. Some fixtures appear more than once.

| Previous verdict | Default verified | Default unverified | Default mismatch | Default stated |
| --- | ---: | ---: | ---: | ---: |
| Verified | 43 | 71 | 0 | 0 |
| Unverified | 6 | 57 | 0 | 0 |
| Mismatch | 10 | 17 | 12 | 0 |
| Stated | 0 | 0 | 0 | 1 |

Of the 71 previously verified occurrences that now need review, 69 lack a declared memory role (`MEMORY_ROLE`) and two need evidence of embedded address translation (`LAYOUT_POINTER`). The new default cannot use a cast or helper to resolve these questions.

All ten mismatch-to-verified changes came from repeated V12 and V20 scenarios. The declared types agree, but `port_push` and `more_pull` copy between incompatible private records. The optional check retains those diagnostics. Seventeen other mismatches became unverified because the default could no longer infer the types needed to prove a difference. The six unverified-to-verified changes concern internal copies and integer-address uses. The API code stayed the same throughout the comparison.

The [full Linux audit](wamr-native-api-audit.html) tested every registration in the 262-name pthread inventory. The [six-module sample](implementation.md#what-the-linux-runs-showed) checked 68 distinct imports on x86-64. The default verified 43 and the optional pass verified 46 in that sample. The [25 unverified by default](implementation.md#why-25-imports-remain-unverified) comprise 13 missing guest SDK declarations, nine socket contracts, `fd_read`, `free` and `memcpy`. The full audit supplies the missing SDK forwarding source and covers additional interfaces. The private embedded project and its licensed compiler were unavailable.

### Adopting the default

1. Rebuild the extractor and run both [CLI invocations](../README.md#check-a-build) on the same release commands, saving separate reports before applying policy.
2. Compare individual imports as well as totals. Review missing declaration evidence and any mismatch that becomes verified. In particular, check that the C14-style wrapper stays blocked and the C33 byte-buffer contract passes.
3. Keep previous unscoped check baselines with `--implementation`. Review a fresh baseline for `interface`. Waiver files are selected per invocation. A waiver keyed only by import, code and path may describe different evidence in the two scopes.
4. Keep optional diagnostics for builds that require them. SDK reconstruction and general-purpose data-flow analysis remain outside the v1 contract.
