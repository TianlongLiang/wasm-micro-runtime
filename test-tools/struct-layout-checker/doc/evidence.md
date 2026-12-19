# How the checker decides

See the [command guide](../README.md) for invocation, builds and waivers. This reference explains what the checker can infer from a selected C build and when it reports incomplete evidence.

## Registration and lookup

The [Clang visitors](../utils/extractor/native.cpp) collect declarations and operations. The [provider resolver](../utils/checks/bindings.py) matches symbols across translation units while keeping file-local names separate.

| Evidence | Rule |
| --- | --- |
| Symbol table | WAMR sorts the registered prefix in place. A shared shorter prefix must retain the same members after every possible larger sort. Writes, volatile storage and escapes through unproved helpers invalidate a static table, including through getter aliases. |
| Text | Module names, symbol names and signatures end at the first zero byte. Unterminated arrays, mutable external storage, writes and escapes can leave values unresolved. |
| Getter | The table and count must come from the same getter and reach the registration intact. Escaped or rewritten outputs, ambiguous outputs, jumps and nonfinal returns prevent a proof. |
| Count | Preserve C conversions. A nonnegative signed count can fit an unsigned field of equal width within the table bound. Negation and narrowing cannot prove a positive count guard. |
| Forwarder | Each step passes all three operands unchanged. Pointer qualifiers and a discarded result are allowed. A missing definition or cycle prevents resolution. |
| Runtime initializer | `wasm_runtime_full_init` accepts a known local `RuntimeInitArgs` or unchanged alias. Zero count contributes no registration. An unknown or escaped initializer leaves discovery incomplete. |
| Lookup | Try the exact name and then one leading-underscore alias within each table, newest registration first. Conflicting matches from different callers have no assumed precedence. |

The [loop recognizer](../utils/extractor/registration_loop.cpp) requires a complete, zero-based, unit-step walk over a constant array. It accepts a declared or predeclared index, `<` or `!=`, and rows supplying a getter or a table and count. It tracks local assignments, null-initialized table pointers, widened counts and supported guards such as `count && !register(...)`. A failure branch can log, clean up and leave by return, break or forward cleanup jump. It must preserve the operands and cannot register more providers or reenter the loop. The checker publishes the rows together after resolving all of them.

Registrations in initializers inherit surrounding control flow. Fixed-size `sizeof` operands, unselected generic associations and unevaluated builtin arguments cannot establish a call, write, pointer conversion or facade bypass. Variable-length bounds may still evaluate calls. The analysis does not prove general branch reachability or that a range check succeeds before use.

Zero providers gives `NO_COVERAGE`. A missing lookup gives `MISSING_PROVIDER` only when a nonempty registration set is complete. Otherwise it gives `PROVIDER_UNRESOLVED`. Include the source files containing registration helpers in the selected target.

## Guest and native calling conventions

The [C extractor](../utils/extractor/records.cpp) uses an explicit Wasm import name, then an assembly label, then the C identifier. For example, `extern int send(int) __asm__("api");` imports `env.api` unless an attribute selects another module or field.

A typed guest forwarding function can restore a pointer type erased by a raw integer import. Every observed reference to the import must be a direct call in a recognized forwarder. An escaped function pointer or bypassing call prevents this inference, even in selected code the linker may discard. The checker accepts direct forwarding of floating-point arguments, an unchanged local result, and a discarded result with or without a `(void)` cast. The raw import determines result lowering. A forwarder may append a 32-bit `sizeof` for the last pointer’s complete fixed-size pointee.

The [signature decoder](../utils/checks/signatures.py) supplies the call shape and memory conversion codes together. A missing, omitted or empty signature allows direct scalar checks against the linked type. An unresolved expression gives `SIGNATURE_UNRESOLVED`. Independent environment, arity and numeric checks remain active.

| Case | Behavior |
| --- | --- |
| Old-style C parameter | A declared `float` receives a promoted `double` and requires `F`. A prototyped `float` requires `f`. |
| Narrow integer | Prefer 32-bit types for `i`. Narrow parameters require the supported Linux x86-64 trampoline and matching guest width. Differences in signedness or Boolean interpretation remain unverified. |
| 32-bit x86 | A nonzero `regparm` or `-mregparm` setting gives `WRAPPER_ABI`. An explicit `regparm(0)` restores stack arguments. |
| References | Unknown feature settings and unsupported GC representations leave `r` unverified. Syntax and numeric positions still receive checks. |
| Variadic guest | The wasm32 argument buffer requires a converted byte pointer. Format strings and individual variadic values are outside the model. |
| Other ABIs | Multiple results leave parameter checks active. Raw argument unpacking, native variadic calls and the calling convention of `_BitInt` values remain unverified. |

## Pointer evidence

[Memory extraction](../utils/extractor/memory.cpp) records uses and conversions. The [contract checker](../utils/checks/contracts.py) chooses the effective pointee for each parameter and compares its representation. These checks cannot establish bounds or lifetime.

- **Converted pointers.** `*` converts an offset. `*~` takes the next argument as a byte count. `$` requires guest and native byte pointers even when the wrapper ignores the string. A byte count cannot hide a wider typed access.
- **Declared types.** Local aliases and uniquely resolved direct helper chains can reveal incompatible reinterpretations. The checker follows parameter positions across reordered and recursive calls and compares definitions across files. A conflicting access gives `MEMORY_ROLE` while the declared layout remains independently checkable. Qualifiers, ordinary byte copies and subobject addresses alone leave the pointee unchanged.
- **Erased types.** A `void *` or byte pointer must reach a single consistent typed consumer through a retained explicit or implicit conversion. Null checks and `sizeof` alone supply no type. Reassignment, converting back to an erased pointer, variadic forwarding, incompatible casts or unexplained uses can invalidate this inference. A validation helper that also reads the pointee cannot justify another cast solely by checking its bounds.
- **Private copies.** An inferred record with a separate definition gives `PRIVATE_RECORD_COPY`. Locations use mapped and resolved paths with line and column. Waiving this warning leaves the layout comparison active.
- **Unused parameters.** With no compiled reference to a pointer the checker skips its pointee comparison and adds an import note. A null check or a `sizeof` reference prevents this exemption.
- **Application offsets.** Raw parameters and unchanged aliases must retain all 32 integer bits through `wasm_runtime_addr_app_to_native` and reach a typed use. Discarded casts, conflicting types, extra unexplained conversions and narrowing invalidate the proof. Floating-point intermediates and narrow integer conversions also invalidate returned offsets.
- **Embedded addresses.** A guest pointer can correspond to an unsigned 32-bit native field when the wrapper translates that original member. Evidence belongs to one argument and its full path. Translating `a->first.ptr` cannot establish a conversion for `a->second.ptr`. Range validation alone, writes, narrowing and ambiguous assignments leave `LAYOUT_POINTER` unverified. This rule establishes the offset representation only.

## Compiler measurements

The [batch coordinator](../utils/compiler/batches.py) keeps measured record views separate from the original declarations. All requested apps contribute native roots before probing. A failed batch is divided to isolate unsupported types. Portable probes keep nested measurements tied to the command selected for each root.

The [object probes](../utils/compiler/probe.py) read framed data from temporary compiler outputs. They add no system headers and undefine potentially shadowing field or enumerator macros after the original source. Probe declarations precede definitions to support strict warning settings. Local tags and typedefs that cannot be named at file scope stay unverified, including scalar names queried with `ccac`.

| Representation | Comparison |
| --- | --- |
| Records and arrays | Compare size, alignment, byte order, offsets, field names, extents and element types. Flexible tails retain fixed-header and element checks. The extent remains unknown. Independent differences still fail even when a field category such as an atomic integer is unsupported. |
| Enums | Compare exact names first, then suffixes after removing each definition’s common prefix ending in `_`. Different paired values or different value sets fail. Equal value sets with unpairable names remain unverified. Fields also require matching width and signedness. |
| Plain `char` | Opposite signedness gives `CHAR_SIGNEDNESS` once per record pair per app, with other imports under `also_affects`. Use explicit signedness or align the guest and native compiler settings. |
| Bitfields | Initialized objects reveal occupied bits, the low bit and signed representation. Padding precedes the marker for over-aligned records. Conversion diagnostics are relaxed only inside generated initializers. Unsupported Boolean widths remain unverified. |
| Unions | Compare alternatives by name and nesting. Direct alternatives start together. Struct fields within one alternative retain their own offsets. A single translated field can change name if all other names agree. A membership mismatch reports both paths and available field locations. |

A union report includes `union_layout_only` and `union_member_coverage`. The `check` command sees both declarations. The `layout` command probes the guest-selected names only. Neither establishes the active member. Rebuild the extractor if promoted fields lack their full union paths.
