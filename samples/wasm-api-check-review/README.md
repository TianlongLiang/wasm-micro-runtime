# Reproduce the checker review items

This dummy SDK exercises all four reviews of the checker. The [initial review](../../PR_REVIEW.md#review-of-the-squashed-branch) and the [second](../../PR_REVIEW.md#review-of-the-fixes), [third](../../PR_REVIEW.md#review-of-the-follow-up-fixes) and [fourth](../../PR_REVIEW.md#review-of-the-third-review-fixes) reviews describe the findings. Guest applications call a native "port" module through typed facades. The native library is compiled in several configurations, and each configuration models one pattern found in a real embedded code base. The runner builds everything, runs the [checker](../../test-tools/struct-layout-checker/README.md) and compares each result with the behavior described in the review. The checker is a build-time static analysis tool, so no application code runs. All names are invented for this sample.

| Path | Purpose |
| --- | --- |
| [run.py](run.py) | Command-line entry point. |
| [utils/scenarios.py](utils/scenarios.py) | Configurations, current results and expected results after a fix. |
| [utils/build.py](utils/build.py) | Compiles both sides and writes the compilation databases. |
| [shared/port_types.h](shared/port_types.h) | Records that both sides include. [port_item.h](shared/port_item.h) is a template header that it includes twice. |
| [guest/include/port_api.h](guest/include/port_api.h) | Raw Wasm imports and typed facades. |
| [guest/apps/app_port.c](guest/apps/app_port.c) | A guest that calls all 16 imports. [app_name.c](guest/apps/app_name.c) imports one function for the registration items. |
| [native/port.c](native/port.c) | One native wrapper per item, each marked with its ID. |
| [native/helper.c](native/helper.c) | The buffer check helper and the native service. |
| [native/svc_types.h](native/svc_types.h) | The service's own copies of the shared types. |
| [native/svc_wide.c](native/svc_wide.c) | A service file built with another definition of a shared record. |
| [native/register_*.c](native/) | One registration style per file. [register_direct.c](native/register_direct.c) is the plain form. |
| [native/register_project.c](native/register_project.c) | Follow-up: runtime setup in the style of an embedded host, with one selector per registration item. [lookup_bsearch.c](native/lookup_bsearch.c) and [register_partial.c](native/register_partial.c) belong to C20 and C25. |
| [native/port_more.c](native/port_more.c) | Follow-up: the wrappers of a second module, "more". [register_more.c](native/register_more.c) registers it, [more_api.h](guest/include/more_api.h) declares its guest side and [app_more.c](guest/apps/app_more.c) calls all eight imports. |
| [native/port_extra.c](native/port_extra.c) | Third review: the wrappers of a third module, "extra". [register_extra.c](native/register_extra.c) registers it, [extra_types.h](shared/extra_types.h) and [extra_api.h](guest/include/extra_api.h) declare its records and its guest side, and [app_extra.c](guest/apps/app_extra.c) calls all 11 imports. |
| [native/register_rows.c](native/register_rows.c) | Third review: a lookup helper that returns a table row, and a registration helper without a definition. [register_setup.c](native/register_setup.c) holds further shapes of the setup function, with one selector per shape. |
| [native/port_next.c](native/port_next.c) | Fourth review: the wrappers of a fourth module, "next". [register_next.c](native/register_next.c) registers it, [next_api.h](guest/include/next_api.h) declares its guest side and [app_next.c](guest/apps/app_next.c) calls all eight imports. |
| [native/register_alt.c](native/register_alt.c) | Fourth review: two alternative registrations for reviewed statements. [register_shapes.c](native/register_shapes.c) holds four more shapes of the setup function, and [register_stated.c](native/register_stated.c) holds call sites that register two modules. |

The historical `check` scenarios explicitly use `--implementation` to retain the wrapper-body checks described by the reviews. Ordinary `check` now assesses declared interfaces. The historical line counts and acceptance criteria apply to the optional implementation scope.

## Run

Build the checker as described in its [README](../../test-tools/struct-layout-checker/README.md#build-the-checker). Install wasi-sdk and a host Clang 18–21 or GCC. Run the following commands from the repository root.

```sh
cd samples/wasm-api-check-review
python3 run.py --wasi-cc /opt/wasi-sdk/bin/clang --native-cc clang-18
```

Add `--ccac /path/to/ccac` to include the two scenarios that need a licensed MetaWare compiler. Add `-v` to print every checker report. Use `--build DIR` to select another build directory. Set `WAMR_API_EXTRACTOR` to test another extractor build.

Add `--followup` to run the scenarios of the [review of the fixes](../../PR_REVIEW.md#review-of-the-fixes) in place of the default set. See [Follow-up items](#follow-up-items). Add `--third` to run the scenarios of the [review of the follow-up fixes](../../PR_REVIEW.md#review-of-the-follow-up-fixes) instead. See [Third review items](#third-review-items). Add `--fourth` to run the scenarios of the [review of the third review fixes](../../PR_REVIEW.md#review-of-the-third-review-fixes). See [Fourth review items](#fourth-review-items).

Each line starts with a state from the table below.

| State | Meaning |
| --- | --- |
| `REPRODUCED` | The checker still behaves as described in the review. |
| `FIXED` | The checker now gives the expected result after a fix. |
| `OK` | A control case behaves as expected. Controls show the nearest form that the checker already handles. |
| `SKIPPED` | The native compiler cannot build this configuration. Only the `-m32` scenario is optional. |
| `CHANGED` | The result matches neither. Inspect it with `-v` and update the review or the scenario. |

The script returns 1 only if a line says `CHANGED`. A build or input error returns 2. At the historical reviewed commit `f510a3d56`, a run prints 32 `REPRODUCED` and 10 `OK` lines, or 34 `REPRODUCED` and 10 `OK` with `--ccac`. A complete run after the fixes is expected to print 32 `FIXED` and 10 `OK`, or 34 `FIXED` and 10 `OK` with licensed `ccac`. An unavailable optional `-m32` configuration can print `SKIPPED`. The historical review used Clang 18 and GCC 13 and obtained the same states. V14 needs a native target whose `long` is 64 bits wide.

The [checker integration tests](../../test-tools/struct-layout-checker/tests/integration/test_review_sample.py) run all host scenarios and fail on either `REPRODUCED` or `CHANGED`. A second fixture combines C12, C13 and C14 with a 256-term macro and requires the alignment mismatch to remain visible alongside all 17 providers.

## Items

IDs continue the numbering of the earlier review. V items are wrong verdicts, C items are coverage gaps and P items concern the replay of build commands. `MEMORY_ROLE` is the checker's code for a pointer parameter whose C type it could not determine.

The table preserves the historical failures alongside the acceptance criteria. The [current evidence rules](../../test-tools/struct-layout-checker/doc/evidence.md) describe the fixes and remaining limits. In particular, selected const readers preserve tables, pointer-type checks reject mutable escapes, operands require one unambiguous reaching value and earlier successful exits make registration conditional. A failed registration may return false or jump to cleanup. Initialization checks may share a proved failure label. Registration helpers may log failures, count guards may test truth, and immutable local row pointers and harmless trace statements are accepted in complete array loops. A getter's constant status return is ignored only with a count output parameter.

Pointer-value logging, braced field reads, unique local assignments and recognized clearing calls preserve typed evidence. Typed byte copies and helper definitions can reveal incompatible layouts. A unique record cast retains independent layout checks when its role is unresolved. Anonymous record identities include their enclosing declaration, and root alignment fails only when the native requirement is greater. The private-copy exceptions in V17 stay unverified and accept waivers. An unproved embedded offset in V18 gives `LAYOUT_POINTER`.

Incomplete registration sets `provider_complete` to false for imports of the affected module, or every import when the module is unknown. Known-provider comparisons remain visible as unverified findings with `candidate_provider` and `candidate_status`. Guest facade bypass findings name the caller and source position. Boolean native results against Wasm `i32` remain unverified and suggest `int32_t`. Replay removes known dependency, trace and profiling outputs and accepts reviewed assembler-only options. Unknown forwarded switches require review. Ordinary `ccac -H` target options pass through, dependency-only switches are stripped and known side-output switches are rejected. Exact `--replay-keep=OPTION` and `--replay-drop=OPTION` overrides apply for one invocation. Keeping an option can enable its side effects, and dropping one can change the measured configuration. Disposable probes preserve readable objects under LLVM output, LTO and whole-program flags. `ccac -flto` preprocessing remains unsupported. Licensed-toolchain checks and validation on the original embedded build remain separate from this sample.

| ID | Configuration | Result at reviewed commit | Required result after fixes |
| --- | --- | --- | --- |
| V7 | [register_entry.c](native/register_entry.c) replaces one entry of a getter's table through `NativeSymbol *entry = &natives[0]`. | `demo_app_port_get_name` is verified against the original wrapper. | Unverified, as with the indexed write in the control. |
| V8 | [register_count.c](native/register_count.c) computes a count and then excludes the terminator row with `count -= 1`. | The checker uses 1 as the count. The import is verified against the earlier table. | The later table provides the import. The result is a mismatch as in the control, or unverified. |
| V9 | [register_select.c](native/register_select.c) calls a two-output getter and then calls another one conditionally. | Verified against the table of the conditional call. | Unverified. |
| V10 | [register_global.c](native/register_global.c) keeps the table and count in file-scope variables that another function assigns. | Verified against the assigned table. | Unverified. |
| V11 | [register_early.c](native/register_early.c) returns between two registrations of the same name. | Verified against the second table. | Unverified. |
| V12 | `port_push` copies its typed parameter into a record with another layout with `memcpy`. | Verified. | A mismatch or unverified. |
| V13 | `port_report` passes a `void *` to a typed helper. [svc_wide.c](native/svc_wide.c) is compiled with a wider definition of the record. | Verified against the wrapper's definition. | Unverified. |
| V14 | [port_item.h](shared/port_item.h) is included twice with another element type. Both expansions contain an unnamed record at the same location. The guest `long` has 4 bytes and the native one has 8. | `demo_app_port_read_total` is verified. | A layout mismatch. |
| V15 | [register_wrapped.c](native/register_wrapped.c) registers through a wrapper around a function that is not in the database. | `MISSING_PROVIDER`, exit 1. | `PROVIDER_UNRESOLVED`, exit 2. |
| V16 | `port_read_frame` uses a packed private copy with the same size and offsets. `port_get_time` takes a `uint64_t *` on a native target that aligns it to 4 (`-m32`, `ccac`). | `LAYOUT_ALIGNMENT` mismatch, guest 4 or 8 and native 1 or 4. | Verified. The guest alignment also satisfies the lower native one. |
| V17 | `port_configure`, `port_set_mode` and `port_set_window` use private copies with a count sentinel in the enum, a 32-bit integer in place of the enum and other field names. | `LAYOUT_ENUM`, `LAYOUT_TYPE` and `LAYOUT_FIELD` mismatches, exit 1. | No mismatch. A warning or an unverified result that a waiver can accept. |
| V18 | `port_send` receives a record with an embedded guest pointer. The native record stores a 32-bit offset, and a helper translates it. | `LAYOUT_TYPE` mismatch. | No mismatch. Verified as in the control, where the wrapper translates the offset, or `LAYOUT_POINTER` unverified. |
| C12 | [register_lookup.c](native/register_lookup.c) also passes each getter's table to a function that searches it for a name. | `TABLE_DYNAMIC` for both tables, no providers. | Lint passes with 17 providers. |
| C13 | [register_loop.c](native/register_loop.c) logs a failure through a macro that checks its format string with 128 terms. | `PROVIDER_DYNAMIC`, no providers. | Lint passes, as with the short macro in the control. |
| C14 | `port_enqueue` and `port_apply_ops` check their buffer with a helper that prints the pointer with `%p` in its error message. | `MEMORY_ROLE` unverified. The alignment difference of `port_enqueue` is not reported. | The difference is reported, and the record array is verified, as in the controls. |
| C15 | `port_setup` reads fields of the typed pointer in a braced initializer. | `MEMORY_ROLE` unverified. | Verified, as with the assignments in the control. |
| C16 | `port_get_stats` assigns the typed pointer after the checks. `port_read_stats` clears the record with `memset`. | `MEMORY_ROLE` unverified. | Verified, as in the controls. |
| C17 | [register_helper.c](native/register_helper.c) registers through a helper that logs the failure, tests the count for truth, converts the result with `? :` or wraps the call in a statement macro. | `PROVIDER_UNRESOLVED` or `PROVIDER_DYNAMIC`. | Lint passes. |
| C18 | The loop names the row first, or logs a trace line before the call. | `PROVIDER_DYNAMIC`, no providers. | Lint passes. |
| C19 | [register_getter.c](native/register_getter.c) uses a getter that returns a status code, or one local pointer for two named tables. | `PROVIDER_UNRESOLVED`. | Verified. |
| P5 | The native commands contain `--write-user-dependencies -MF deps.d`, or `-Humake` with `ccac`. | The replay writes dependency files into the build directory. | No new files. |
| P6 | The native commands contain `-Wa,--fatal-warnings`. | `INPUT`, exit 2. | Lint passes. |

The [review](../../PR_REVIEW.md#review-of-the-squashed-branch) explains the cause of each item and proposes a fix. It also lists items without a scenario here.

## Follow-up items

The checker recognizes binary-search readers, getters reached through constant module rows, macro-local exits and proved failure returns. Incomplete lookup is scoped by module, and candidate-provider differences remain unverified evidence. Copy checks cover both directions, local records and member arrays while character and void pointers carry no copy layout. Variadic arguments require logging evidence, exchanged field names remain mismatches and private enum/integer pairs require every enumerator to fit.


`python3 run.py --followup` runs the scenarios of the [review of the fixes](../../PR_REVIEW.md#review-of-the-fixes), which looked at commit `f5486b1c6`. The states are the same as above. At that commit a run prints 21 `REPRODUCED` and 13 `OK` lines with Clang 18 or GCC 13 as the native compiler. After the follow-up fixes, a supported run should print 21 `FIXED` and 13 `OK` lines. The integration suite exercises both sets and rejects `REPRODUCED` and `CHANGED`. The default run keeps its 42 lines.

The [combined integration test](../../test-tools/struct-layout-checker/tests/integration/test_review_sample.py) also checks a linked guest with mapped paths, full target options and the additional setup shapes enabled together. It requires 17 providers, a verified record array and the measured `port_enqueue` alignment mismatch.

The two P7 scenarios use the licensed compiler when `--ccac` is given. Otherwise the runner writes a stand-in driver named `ccac` into the build directory. The stand-in drops the `-H` options and compiles for a 32-bit host, which is enough to exercise the replay of `ccac` commands. The scenarios are skipped when the native compiler cannot build with `-m32`.

| ID | Configuration | Result at `f5486b1c6` | Required result |
| --- | --- | --- | --- |
| V19 | `more_control` in [port_more.c](native/port_more.c) casts its buffer to check one field and then passes it to a variadic function that is not a logging call. | Verified. | Unverified. Three controls keep their results: a log call, and the deferred logging macro of [helper.c](native/helper.c) (`-DDEMO_LOG_DEFERRED`) before a private record and a record array. |
| V20 | `more_pull` fills its typed output with `memcpy` from a record with another layout. | Verified. | A mismatch or unverified. |
| V21 | `more_swap` uses a private copy with the guest's two field names in the other order. | `LAYOUT_PRIVATE_FIELD` unverified, which a waiver can accept. | A mismatch. |
| V22 | `more_level` uses a private copy that stores the enum as `int`. | `LAYOUT_TYPE` mismatch. | No mismatch, as with `uint32_t` in the control. |
| V23 | `more_sequence` translates the shared record of [more_types.h](shared/more_types.h) into a private one and copies the member array with `memcpy` into an array whose elements have another layout. | Verified. | A mismatch or unverified. Verified when the element layouts agree, as in the control. |
| C20 | [lookup_bsearch.c](native/lookup_bsearch.c) searches a table with `bsearch`. The C library declares it without a body in this build. | `PROVIDER_UNRESOLVED`, exit 2. | Lint passes, as with the linear search in the control. |
| C21 | [register_project.c](native/register_project.c) with `-DDEMO_LOOKUP_ROWS`: the lookup calls each getter through the module table. | `PROVIDER_UNRESOLVED`, exit 2. | Lint passes, as with direct getter calls in the control. |
| C22 | `-DDEMO_LOG_BREAK`: the logging macro leaves its own `do { } while (0)` with `break` and is used before the registration loop. A second scenario combines C20, C21 and C22. | `PROVIDER_DYNAMIC`, no providers. | Lint passes with 17 providers. |
| C23 | `-DDEMO_INIT_CHECK`: `if (!demo_board_init()) return false;` precedes the registrations. | `PROVIDER_DYNAMIC`, no providers. | Lint passes. |
| C24 | `more_copy` copies bytes through a helper that uses `char` pointers. | `MEMORY_ROLE` unverified. | Verified, as with `memcpy` in the wrapper. |
| C25 | [register_partial.c](native/register_partial.c) registers "status" plainly and "port" with a count that is known only at run time. [app_status.c](guest/apps/app_status.c) imports one "status" function. | Unverified with `PROVIDER_UNRESOLVED`. | Verified. The unresolved registration names another module. |
| C26 | `more_load` copies its erased input into a local record. `more_fill` fills its erased output from a local record with another layout. | `MEMORY_ROLE` unverified for both. | Verified for `more_load`. A mismatch for `more_fill`. |
| C27 | Four more shapes in [register_project.c](native/register_project.c): a lookup that names the row first (`-DDEMO_READER_ROW`) or walks the table with its parameter (`-DDEMO_READER_WALK`), and a loop with a trace line through the statement macro (`-DDEMO_LOOP_TRACE`) or with `continue` for an empty table (`-DDEMO_LOOP_SKIP`). | `TABLE_DYNAMIC` or `PROVIDER_DYNAMIC`, no providers. | Lint passes. |
| P7 | The `ccac` commands contain `-HL -Hnosdata -Hoff=Stackcheck_alloca -Hnocrt -Hnoarcexlib -Hld_cycles=1`. A second scenario adds C20, C21 and C22. | `INPUT`, exit 2. | Lint passes. |
| P8 | The native commands contain `-Wp,-MD,deps.d`. | `INPUT`, exit 2. | Lint passes. |

The [historical review of the fixes](../../PR_REVIEW.md#review-of-the-fixes) explains each original finding. The [evidence reference](../../test-tools/struct-layout-checker/doc/evidence.md) describes current rules and limits. Stand-in-driver checks do not replace validation with the licensed compiler or original embedded build.

## Third review items

`python3 run.py --third` runs the scenarios of the [review of the follow-up fixes](../../PR_REVIEW.md#review-of-the-follow-up-fixes), which looked at commit `a53978bfd`. The states are the same as above. At that commit a run prints 22 `REPRODUCED` and 13 `OK` lines with Clang 18, GCC 13 or the licensed `ccac` as the native compiler. Every configuration of this set uses the compiler given with `--native-cc`. After the fixes, the third set should print 22 `FIXED` and 13 `OK` lines. The default run and the `--followup` run retain their 42 and 34 lines. The integration suite exercises all three sets and rejects `CHANGED`. The result column below preserves the historical finding, while the required result describes the fixed rule.

| ID | Configuration | Result at `a53978bfd` | Required result |
| --- | --- | --- | --- |
| V24 | [register_rows.c](native/register_rows.c): a lookup helper returns the row of `demo_app_port_get_name`, found with a loop or with `bsearch` (`-DDEMO_ROW_SEARCH`). Its caller replaces the wrapper through the returned row. | Verified against the original wrapper, exit 0. | Unverified. Verified when the caller only tests the row, as in the control. |
| V25 | `extra_head` in [port_extra.c](native/port_extra.c) takes bytes and a length on both sides and copies the leading bytes into a local header record. `extra_prefix` receives a packet and copies only its first member, the header. | `MEMORY_ROLE` and `LAYOUT` mismatches, exit 1. | No mismatch. Verified for `extra_prefix`, or unverified. |
| V26 | `extra_levels` copies a member array of `uint16_t` into an array of `uint32_t` with `memcpy`. | Verified. | A mismatch or unverified. Verified for equal element types, as in the control. |
| V27 | `extra_scan` casts its buffer to the guest's record and passes it to a variadic function whose body forwards the argument list to a scanning function. | Verified. | Unverified. Verified when the list goes to a printing function, as in the control. |
| V28 | `-DDEMO_OWNER_HELPER`: one table is registered through a helper that has no definition in the database. The first argument of the helper is a label. | `demo_app_port_get_name` is verified with a complete provider, while the run exits 2. | Unverified, because the helper can register the table for any module. Verified when the helper is a forwarding function in the database, as in the control. |
| C28 | `extra_trace` and `extra_note` print the address of their parameter with `0x%x` after a conversion to an integer. | `MEMORY_ROLE` unverified. | Verified, as with `%p` in the controls. |
| C29 | `extra_both` and `extra_keep` check one field through a typed pointer and then copy the same record with `memcpy`. `extra_twice` reads the service's unpacked copy in place and also copies it. | `MEMORY_ROLE` unverified. For `extra_twice` the alignment difference is not reported. | Verified for the first two, as with the assignment in the control. A mismatch for `extra_twice`, as without the copy. |
| C30 | `extra_word` reads one `uint32_t` with `memcpy` into a local variable. | `MEMORY_ROLE` unverified. | Verified, as with the typed pointer in the control. |
| C31 | `extra_slot` copies its input into a record that it reaches through a pointer. The record has another layout. | `MEMORY_ROLE` unverified. | A mismatch, as with `&slots[0]` in the control. |
| C32 | Eight shapes of the setup function in [register_setup.c](native/register_setup.c): a repeat guard in a function that returns 0 for success (`-DDEMO_SETUP_ONCE_INT`), one exit label with the result in a variable (`_OUT_VAR`), one return statement after guarded steps (`_SINGLE`), a setup that returns a handle or `NULL` (`_NULL`), an entry function without a result (`_VOID`), a loop that stores the result before testing it (`_RESULT`), a module table that is not declared const (`_ROWS_MUTABLE`) and one with a row that has no getter (`_ROWS_OPTIONAL`). | `PROVIDER_DYNAMIC` or `PROVIDER_UNRESOLVED`, no providers. | Lint passes with 17 providers, as with the loop over a const table in the control. |

The [third review fixes](../../PR_REVIEW.md#third-review-fixes) summarize the results for this set. The historical review below that summary records each original cause and result. The checker also supports [reviewed registration statements, report baselines and compiler identity](../../test-tools/struct-layout-checker/README.md#reviewed-registrations-and-build-gates) for integration. Stand-in runs do not establish results for the licensed compiler or original embedded build.

## Fourth review items

`python3 run.py --fourth` runs the scenarios of the [review of the third review fixes](../../PR_REVIEW.md#review-of-the-third-review-fixes), which looked at commit `26aeb28b8`. Before the fixes, Clang 18 and GCC 13 each reproduced all 16 findings and passed 13 controls. Both now print 16 `FIXED` and 13 `OK` lines. The earlier runs keep their 42, 34 and 35 lines. This set uses the native compiler selected by `--native-cc` throughout. The fourth run has not been validated with licensed `ccac`.

Some configurations need more than a build. `alt`, `alt-one` and the `stated*` configurations write reviewed registration statements into the build directory and pass them with `--registration-statements`. The `tree*` configurations build the native library from a copy of the sources in the build directory. `tree-moved` adds one comment line at the top of the copy of `port.c` first. `tree-again`, `tree-new` and `tree-moved` pass the stored report of an earlier configuration with `--baseline`. The order of the `tree*` configurations matters, because `tree-moved` changes the copy.

| ID | Configuration | Result at `26aeb28b8` | Required result |
| --- | --- | --- | --- |
| V29 | `next_ctl` in [port_next.c](native/port_next.c) passes the address of its typed parameter as `uintptr_t` to a variadic function whose visible body reads it back as another record. `next_post` passes it through a fixed `uintptr_t` parameter. | Verified. | Unverified, as with a pointer argument in the controls. |
| V30 | [register_alt.c](native/register_alt.c) registers one of two tables for "port" in `if` / `else`. One reviewed statement names each call. | `demo_app_port_get_name` is `stated`, exit 0. The older table is never compared. | A mismatch or unverified. With one conditional registration and its statement, as in the control, `stated`. |
| C33 | `next_hist` and `next_samples` copy bytes into 64-bit or 16-bit storage. `next_checked` and `next_fill` copy with the size parameter they compared with the record. `next_words` copies `sizeof(words)` into an array of `uint32_t`. | `MEMORY_ROLE` unverified. | Verified, as with byte storage, `sizeof` of the record or a typed pointer in the controls. |
| C34 | `next_same` copies its typed parameter whole into the service's packed record with the same fields. | `MEMORY_ROLE` unverified. | Verified, as with field assignments in the control. |
| C35 | Four shapes in [register_shapes.c](native/register_shapes.c): a cleanup label before the result label (`-DDEMO_SHAPE_LABELS`), one exit label with an integer result (`_INT`), guarded steps with a step that is no registration (`_CHAIN`) and static initialization arguments cleared before use (`_CLEAR`). | No providers, exit 2. | Lint passes, as with the plain form in the control. |
| G1 | [register_stated.c](native/register_stated.c) with two statements, one for "port" and one for "status": one call in a reverse loop (`-DDEMO_STATED_LOOP`) or in a helper with a board step (`-DDEMO_STATED_HELPER`). | Exit 2. | Lint passes, as with one call per module in the control. |
| G2 | `tree-moved`: one comment line added to a source, then compared with the stored report of the unchanged tree. | All findings `CHANGED`, exit 1. | Exit 0. The controls keep their results: an unchanged tree gives exit 0, and one new finding gives exit 2. |

In `alt`, both registrations appear under the import's `alternatives` and the older layout causes a mismatch. With `alt-one`, the single reviewed registration is `stated`. The loop and helper scenarios require both modules to be reviewed. In `tree-moved`, the report still shows current source positions while the comparison treats moved findings as unchanged.

The earlier V12 and V20 scenarios allow a mismatch or an unverified result. Both now give a measured mismatch when the private record has a different field layout. This can fail a baseline generated by the older checker. The fourth set also passed with 32-bit Clang and GCC stand-ins for compiler replay. Those runs do not validate a licensed compiler.

The [fourth review fixes](../../PR_REVIEW.md#fourth-review-fixes) also cover copied float bits (V31), toolchain identity checks (G3), lost lint providers and dependency output options. Those cases have separate checker tests. The [evidence reference](../../test-tools/struct-layout-checker/doc/evidence.md#reviewed-registration-statements-and-baselines) describes the limits on registration statements and baselines.
