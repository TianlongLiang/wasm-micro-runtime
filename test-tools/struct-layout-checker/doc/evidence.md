# How the checker decides

See the [command guide](../README.md) for invocation, builds and waivers. This reference explains what the checker can infer from a selected C build and when it reports incomplete evidence.

## Registration and lookup

The [Clang visitors](../utils/extractor/native.cpp) collect declarations and operations. The [provider resolver](../utils/checks/bindings.py) matches symbols across translation units while keeping file-local names separate.

| Evidence | Rule |
| --- | --- |
| Symbol table | WAMR sorts the registered prefix in place. A shared shorter prefix must retain the same members after every possible larger sort. Writes, volatile storage and escapes invalidate static evidence. The checker traces `NativeSymbol` and `RuntimeInitArgs` storage through pointer expressions, member addresses and saved values. A const descriptor may still point at mutable rows. |
| Text | Module names, symbol names and signatures end at the first zero byte. Unterminated arrays, mutable external storage, writes and escapes can leave values unresolved. |
| Getter | The table and count must come from the same getter and reach the registration intact. Every output must be assigned unconditionally. A constant integer return is treated as status when the getter also supplies a count output. A guard that exits on nonzero status requires a known zero return. Escaped or ambiguous outputs, jumps and nonfinal returns prevent a proof. |
| Count and table operands | Use a constant, a named table or an automatic local with one unambiguous value reaching the call. Conditional assignments and mutable file-scope operands cannot establish a provider. Only plain assignment defines a count. Compound assignment, increment and decrement make it unknown. Preserve C conversions. A nonnegative signed count can fit an unsigned field of equal width within the table bound. Negation and narrowing cannot prove a positive count guard. |
| Forwarder | Each step passes all three operands unchanged. Pointer qualifiers and a discarded result are allowed. Other statements may log or clean up a failed registration while preserving its operands. A missing definition or cycle prevents resolution. |
| Runtime initializer | `wasm_runtime_full_init` accepts a known local `RuntimeInitArgs` or unchanged alias. Zero count contributes no registration. An unknown or escaped initializer leaves discovery incomplete. |
| Lookup | Try the exact name and then one leading-underscore alias within each table, newest registration first. Conflicting matches from different callers have no assumed precedence. |

The [loop recognizer](../utils/extractor/registration_loop.cpp) requires a complete, zero-based, unit-step walk over a constant array. It accepts a declared or predeclared index, `<` or `!=`, and rows supplying a getter or a table and count. It tracks local assignments, null-initialized table pointers, widened counts and supported guards such as `count && !register(...)`. A failure branch can log, clean up and leave by return, break or forward cleanup jump. It must preserve the operands and cannot register more providers or reenter the loop. The checker publishes the rows together after resolving all of them.

An unchanged local row initialized from `table[i]`, or a local pointer initialized from `&table[i]`, can supply the operands. Harmless trace statements may precede the getter. Failure statements are walked with an explicit stack, including large logging macro expansions. A remaining analysis depth limit yields unrecognized evidence. Sentinel walks, `while` loops, nullable getters, indirect result tests and registration in an `else` branch may remain unresolved. A rejected loop identifies the unsupported statement when available.

A table may be searched through a pointer-to-const parameter when the selected callee definition neither removes const nor forwards the table pointer. Reading a row field and passing that field by value is allowed. An unknown callee or an unproved mutable escape makes the affected tables dynamic or registration discovery incomplete. This includes wrapped calls whose operands are still parameters.

An earlier return or jump can make a registration conditional. A failed registration can return false or jump forward to cleanup. An initialization check may jump to the same forward label as a failed registration, including the first registration. In a Boolean function the checker requires the label to lead through straight-line cleanup calls to a constant false return. Other early returns, including a successful return after a failed registration, leave registration incomplete. The condition operand of `? :`, the left operand of `&&` or `||` and the body of `do { ... } while (0)` execute before their result controls later evaluation. A bare count or `count && ...` can supply a positive-count guard. General control-flow proofs remain outside the model.

Registrations in initializers inherit surrounding control flow. Fixed-size `sizeof` operands, unselected generic associations and unevaluated builtin arguments cannot establish a call, write, pointer conversion or facade bypass. Variable-length bounds may still evaluate calls. The analysis does not prove general branch reachability or that a range check succeeds before use.

Zero providers gives `NO_COVERAGE`. A missing lookup gives `MISSING_PROVIDER` only when a nonempty registration set is complete. Otherwise it gives `PROVIDER_UNRESOLVED`. Include the source files containing registration helpers in the selected target.

Each linked import in a `check` report has a `provider_complete` flag in JSON. When registration discovery is incomplete, even an import found in a known table has `provider_complete: false` and stays unverified because an unresolved registration could take precedence. Provider-specific signature, wrapper and memory verdicts are deferred until the provider is established. Independently established guest lowering findings remain available.

## Guest and native calling conventions

The [C extractor](../utils/extractor/records.cpp) uses an explicit Wasm import name, then an assembly label, then the C identifier. For example, `extern int send(int) __asm__("api");` imports `env.api` unless an attribute selects another module or field.

A typed guest forwarding function can restore a pointer type erased by a raw integer import. Every observed reference to the import must be a direct call in a recognized forwarder. An escaped function pointer or bypassing call prevents this inference, even in selected code the linker may discard. The checker accepts direct forwarding of floating-point arguments, an unchanged local result, and a discarded result with or without a `(void)` cast. The raw import determines result lowering. A forwarder may append a 32-bit `sizeof` for the last pointer’s complete fixed-size pointee.

An untyped import finding names the calling function and source position of the bypassing reference, including references in another selected translation unit. References at file scope are labeled accordingly. A native Boolean return for a Wasm `i32` result stays unverified and suggests returning `int32_t` from the wrapper.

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
- **Declared types.** Local aliases and uniquely resolved direct helper chains can reveal incompatible reinterpretations. The checker follows parameter positions across reordered and recursive calls and compares each file’s compiler measurements, using an inferred record type when the wrapper parameter is `void *`. A conflicting access gives `MEMORY_ROLE` while the declared layout remains independently checkable. `memcpy`, `memmove` and their builtin forms expose typed accesses through their source and destination pointees. A copy into an incompatible record prevents verification.
- **Erased types.** A `void *` or byte pointer must reach a single consistent typed consumer through a retained explicit or implicit conversion. A unique assignment to a local, reads within braced initializers and a recognized `memset` preserve the inferred type. Null checks and `sizeof` alone supply no type. Reassignment, incompatible casts or unexplained uses can invalidate inference. Printing the pointer value through a variadic argument or integer conversion supplies no pointee access. A validation helper that also reads the pointee cannot justify another cast solely by checking its bounds. Findings name the helper or expression that lost the type when available. With exactly one record cast, independently measured layout differences are still reported even if its role remains unresolved.
- **Private copies.** An inferred record with a separate definition gives `PRIVATE_RECORD_COPY`. Locations use mapped and resolved paths with line and column. Waiving this warning leaves the layout comparison active. Additional unpaired enum constants with agreeing paired values, an enum against an integer of equal width and signedness, and field names that differ with matching sizes and offsets give `LAYOUT_PRIVATE_ENUM`, `LAYOUT_PRIVATE_TYPE` and `LAYOUT_PRIVATE_FIELD` unverified findings. These findings accept waivers. Differences in paired values, sizes or offsets remain mismatches, as do differences in a shared definition.
- **Unused parameters.** With no compiled reference to a pointer the checker skips its pointee comparison and adds an import note. A null check or a `sizeof` reference prevents this exemption.
- **Application offsets.** Raw parameters and unchanged aliases must retain all 32 integer bits through `wasm_runtime_addr_app_to_native` and reach a typed use. Discarded casts, conflicting types, extra unexplained conversions and narrowing invalidate the proof. Floating-point intermediates and narrow integer conversions also invalidate returned offsets.
- **Embedded addresses.** A guest pointer can correspond to an unsigned 32-bit native field at the same offset. Without an observed translation of that original member, this gives `LAYOUT_POINTER` unverified. Translation evidence belongs to one argument and its full path. Translating `a->first.ptr` cannot establish a conversion for `a->second.ptr`. Range validation alone, writes, narrowing and ambiguous assignments leave the conversion unverified. This rule establishes the offset representation only.

## Compiler measurements

The [batch coordinator](../utils/compiler/batches.py) keeps measured record views separate from the original declarations. All requested apps contribute native roots before probing. A failed batch is divided to isolate unsupported types. Portable probes keep nested measurements tied to the command selected for each root.

The [object probes](../utils/compiler/probe.py) read framed data from temporary compiler outputs. They add no system headers and undefine potentially shadowing field or enumerator macros after the original source. Probe declarations precede definitions to support strict warning settings. Local tags and typedefs that cannot be named at file scope stay unverified, including scalar names queried with `ccac`.

Anonymous record identities include their enclosing record or typedef so repeated template-header expansions cannot share measurements. Ambiguous duplicate identities remain unmeasured. For root pointees, alignment is a mismatch only when the native requirement exceeds the guest guarantee. Sizes, array strides and nested field offsets retain their own comparisons.

Replay strips long dependency aliases, trace and profile-generation outputs, plus `ccac -Humake` and `-Hmake`. The only other accepted `ccac -H` switch is `-Hnocopyr`. Unknown vendor switches in that family fail before replay. Reviewed diagnostic and stack switches such as `-Wa,--fatal-warnings` are dropped, while assembler listings, response files and unknown forwarded switches are rejected. `-Wp,-D`, `-Wp,-U` and `-Wp,-I` are expanded to ordinary preprocessing options. Disposable probes remove `-emit-llvm` and `ccac -BC` and disable explicit LTO and GCC whole-program internalization. `ccac -flto` fails with a specific unsupported-preprocessing diagnostic.

| Representation | Comparison |
| --- | --- |
| Records and arrays | Compare size, required alignment, byte order, offsets, field names, extents and element types, subject to the private-copy exceptions above. Flexible tails retain fixed-header and element checks. The extent remains unknown. Independent differences still fail even when a field category such as an atomic integer is unsupported. |
| Enums | Compare exact names first, then suffixes after removing each definition’s common prefix ending in `_`. Different paired values fail. Different value sets fail except for the private-copy extension above. Equal value sets with unpairable names remain unverified. Fields also require matching width and signedness. |
| Plain `char` | Opposite signedness gives `CHAR_SIGNEDNESS` once per record pair per app, with other imports under `also_affects`. Use explicit signedness or align the guest and native compiler settings. |
| Bitfields | Initialized objects reveal occupied bits, the low bit and signed representation. Padding precedes the marker for over-aligned records. Conversion diagnostics are relaxed only inside generated initializers. Unsupported Boolean widths remain unverified. |
| Unions | Compare alternatives by name and nesting. Direct alternatives start together. Struct fields within one alternative retain their own offsets. A single translated field can change name if all other names agree. A membership mismatch reports both paths and available field locations. |

A union report includes `union_layout_only` and `union_member_coverage`. The `check` command sees both declarations. The `layout` command probes the guest-selected names only. Neither establishes the active member. Rebuild the extractor if promoted fields lack their full union paths.
