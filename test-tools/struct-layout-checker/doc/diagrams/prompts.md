# WAMR checker diagram prompts

Copy one complete `text` block into your image model. Each block describes one independent PNG and includes its own style, exact labels and technical constraints. The English and Chinese pages share the same English artwork. Keep the surrounding explanations in the page’s language.

The built-in image generation tool produced all eleven figures in the [guide](../wamr-checker-guide.html) and [audit](../wamr-native-api-audit.html). Select a figure number for its prompt or a filename to open the PNG. The **Review** notes identify the facts to check when regenerating a figure.

| Figure | PNG | What it explains |
| --- | --- | --- |
| [01](#01-checker-overview) | [checker-overview.png](checker-overview.png) | How a Wasm import, a C declaration, a registration row and measured field offsets determine two verdicts |
| [02](#02-call-abi-through-one-import) | [call-abi.png](call-abi.png) | How `send(&pkt)` reaches `send_native`, including the implicit environment and pointer conversion |
| [03](#03-equal-size-different-field-offsets) | [data-layout.png](data-layout.png) | How a matching call can still exchange the wrong values |
| [04](#04-where-c-python-and-the-two-compilers-meet) | [extractor-boundary.png](extractor-boundary.png) | Why the tool uses Python, C++, Clang, LLVM and the build compilers |
| [05](#05-from-a-linked-import-to-a-native-provider) | [provider-lookup.png](provider-lookup.png) | How an import selects a registered wrapper |
| [06](#06-equal-field-offsets-incompatible-alignment) | [alignment-probe.png](alignment-probe.png) | Why equal sizes and offsets can still fail Data Layout |
| [07](#07-converted-pointers-and-explicit-guest-offsets) | [guest-addresses.png](guest-addresses.png) | When v1 requires a native pointer or an unsigned 32-bit offset |
| [08](#08-two-address-translations-in-fd_read) | [fd-read-descriptor.png](fd-read-descriptor.png) | Why an embedded address needs its own translation |
| [09](#09-what-the-raw-path_open-declaration-loses) | [path-open-evidence.png](path-open-evidence.png) | What a raw SDK declaration loses |
| [10](#10-how-to-read-the-audit-totals) | [audit-verdicts.png](audit-verdicts.png) | How to count registrations with two independent verdicts |
| [11](#11-read-linked-imports-with-llvm) | [linked-imports.png](linked-imports.png) | How the LLVM reader joins an import to its Wasm function type |

Figures 01–03 follow the same [`port.send` example](../implementation.md#build-overview). For a closer look at the three checker steps, see [reading imports](#11-read-linked-imports-with-llvm), [resolving a provider](#05-from-a-linked-import-to-a-native-provider) and [measuring types](#06-equal-field-offsets-incompatible-alignment). The provider example uses the guide’s separate `port.read` registration.

All PNGs use a 3:2 canvas at 1536 × 1024 pixels. Check signatures, numbers and punctuation at full resolution, then verify readability at the page’s display width. Keep Figure 10 labeled with its original target, scope and revision.

## 01. Checker overview

[Build overview](../implementation.md#build-overview) · `checker-overview.png`

```text
Create one high-resolution landscape PNG, 3:2 aspect ratio, for a WAMR
compiler engineering handbook. Show an actual static check of port.send.
Make a precise, compact, beautifully typeset technical plate on white,
with dark navy text, cobalt blue guest accents, deep teal native accents.
Use a crisp sans serif for headings, large developer monospace for code,
flat pastel code panels, thin rules and clean aligned columns. Use the
exact visible text below, including code punctuation and case. Leave
a tidy white margin. No overall headline, watermark, pseudo-code filler,
gradients, drop shadows or decorative background.

TOP BAND. Two equal input cards, each with a small line icon.
Blue left card, three lines:
Guest build · wasm32
C source + compile commands
app.wasm

Teal right card, three lines:
Native build · x86-64
C source + compile commands
NativeSymbol table

Two short downward arrows lead into a full-width panel with the navy
heading "WAMR checker". It has three numbered horizontal rows. Each
row has a bold title on the left and a real example on the right.
Use round number markers 1, 2, 3. No other step numbers.

ROW 1. Title "Read linked imports". Small label "LLVM".
In a pale blue code box print exactly these two lines of Wasm text:
(import "port" "send"
  (func (param i32) (result i32)))

ROW 2. Title "Resolve declarations and providers". Small label "Clang AST".
Stack two lines of monospace, blue for the guest declaration, teal for
the host registration entry. Print these exact C snippets:
int32_t send(Packet *p);
{ "send", send_native, "(*)i", NULL }

ROW 3. Title "Measure declared types". Small label "Compiler probes".
Draw this exact grid with one expression column and two numeric columns.
Leave the top-left header empty. Right-align both columns of byte values.
                          Guest   Native
sizeof(Packet)              8       8
offsetof(Packet, id)        0       4
offsetof(Packet, length)    4       0
Use amber highlights only on the two offset rows. No extra table cells.

BOTTOM BAND. Two equal, independent verdict cards side by side.
Left, green check: "Call ABI" and "verified".
Right, red cross: "Data Layout" and "mismatch".
A pointer call is compatible even though the two fields traded places.
Do not print this explanation. Show only the specified labels and code.
```

**Review** — The import is `port.send`, the wrapper is `send_native` and the registration is `(*)i`. Both records occupy eight bytes. The guest offsets for `id` and `length` are 0 and 4. The native offsets are 4 and 0. The checker reports `call_abi=verified` and `data_layout=mismatch`.

## 02. Call ABI through one import

[Arguments and results](../implementation.md#arguments-and-results) · `call-abi.png`

```text
Create one high-resolution landscape PNG, 3:2 aspect ratio, for the
WAMR compiler engineering handbook. This is a detailed worked
example of the port.send function call across a wasm32 boundary.
Use white background, navy type, cobalt blue for guest data, deep
teal for native data and a warm gold accent for the implicit argument.
Use large developer monospace for every code line, modern sans serif
for labels, flat panels, fine dividers and ample white margins.
No overall headline or extra words outside the text specified below.

Build a single clear vertical sequence of three full-width numbered
bands, then a compact worked address example. Keep function names,
asterisks, underscores, commas and parentheses EXACTLY as supplied.

1. Blue header "Guest C". In a pale blue code panel show two lines:
int32_t send(Packet *p);
int32_t rc = send(&pkt);
Use a thin blue underline beneath &pkt. It is the only argument.

2. Navy header "Linked Wasm". Directly below it use two columns.
Left heading "Import" with this exact text:
port.send
(i32) → i32
Right heading "WAMR signature" with the exact code "(*)i" in large
monospace. Give the star and the final lowercase i distinct highlights.
Immediately below print these two decoding lines:
*   Convert guest offset to pointer
i   Return a 32-bit integer

3. Teal header "Native C". In a pale teal code panel print this exact
C declaration over two lines:
int32_t send_native(wasm_exec_env_t env,
                    Packet *p);
Under it show two notes side by side, visually aligned with their code
tokens. The gold note says "env · supplied by WAMR". The blue note says
"p · converted argument". The env parameter is implicit and consumes
no Wasm slot. Never show two i32 arguments on the Wasm row.

BOTTOM. A compact ruler-like equation with three short headings above
the corresponding values and clear plus and equals symbols:
Memory base       Guest offset       Native address
0x10000000    +   0x20           =   0x10000020
Show the equation as one line of three values. Below the equation
show a separate return path reading from left to right with the exact label
"int32_t → i32 → rc". Finish with a green badge "Call ABI verified".
Show no Data Layout verdict or field measurements in this figure.
Do not draw the integer result as a second argument. No extra icons,
shadows, pseudo-code, decorative watermark or invented values.
```

**Review** — The linked import has one parameter even though the native wrapper has two. WAMR supplies `env`. The sample address calculation is `0x10000000 + 0x20 = 0x10000020`. The final `i` denotes the integer return value. A bare `*` supplies no record size. See [WAMR signature validation](../../../../core/iwasm/common/wasm_native.c#L108-L169).

## 03. Equal size, different field offsets

[Layout measurement](../implementation.md#layout-measurement) · `data-layout.png`

```text
Create one landscape PNG, aspect ratio 3:2, for the WAMR engineering
handbook. Make a crisp, information-rich technical plate with a white
background, navy headings, cobalt blue guest accents and deep teal
native accents. Use clean horizontal bands, fine rules, pale code panels,
bold sans-serif headings and large high-contrast monospace for code.
Preserve the exact spelling, punctuation and case of every label and
code line below. Keep even the smallest labels readable at 900 px wide.
Use only the requested visible text. No decorative text, logos or shadows.

Illustrate the port.send mismatch using two views of the SAME eight
bytes. Color follows field identity. Values stay in their byte columns.
Use a full-width title "Packet · Same size, different field offsets".

TOP. Two equal-width C source panels side by side. Left header "Guest C"
in blue and right header "Native C" in teal. Print exactly these two
lines in the left panel:
uint32_t id;
uint32_t length;
Print these two lines in reverse field order in the right panel:
uint32_t length;
uint32_t id;
These are field declarations inside two separate Packet structs.
Give each panel the small measurement "sizeof(Packet) = 8".

MIDDLE. Draw one horizontal byte ruler over TWO stacked memory bars.
Use exactly three tick labels "0", "4", "8" at the left boundary,
midpoint and right boundary. Title the ruler "Byte offset". The row
names belong outside the bars, in a narrow left gutter. The bars have
equal lengths. Each has two equal-width segments. No gaps or padding.
Top row "Guest writes":  blue segment "id = 42" | teal segment "length = 8"
Bottom row "Native reads": teal segment "length = 42" | blue segment "id = 8"
Use the same blue for id in both rows and the same teal for length.
Place fine vertical guides through both rows. Never move 42 to the
right or 8 to the left. No crossing arrows. No change to the bytes.

BOTTOM. Use a monospace example line "send_native returns p->id" followed
by a prominent comparison "Expected 42" and "Observed 8".
Finish with a green "Call ABI verified" and red "Data Layout mismatch"
side by side. This is a field-order error, not a change in total size.
```

**Review** — The value 42 remains at offset 0 and the value 8 remains at offset 4. The host reads 8 for `id`. The two `LAYOUT_FIELD` findings refer to `param[0].id` and `param[0].length`.

## 04. Where C++, Python and the two compilers meet

[How the checker evolved](../implementation.md#how-the-checker-evolved) · `extractor-boundary.png`

```text
Create one landscape PNG, aspect ratio 3:2, for the WAMR engineering
handbook. Make a crisp, information-rich technical plate with a white
background, navy headings, cobalt blue guest accents and deep teal
native accents. Use clean horizontal bands, fine rules, pale code panels,
bold sans-serif headings and large high-contrast monospace for code.
Preserve the exact spelling, punctuation and case of every label and
code line below. Keep even the smallest labels readable at 900 px wide.
Use only the requested visible text. No decorative text, logos or shadows.

Explain the division of work between Python, the C++ extractor and
the two real build compilers. Use the title "Inside the WAMR checker".
Organize the figure as four numbered full-width stages, read top to
bottom. Each stage has a concise header, then the exact examples below.
Use short down arrows between stages. Do not mix the stages.

1. "Python · Select build inputs"
Draw three small file tabs in one row:
"guest_commands.json"    "app.wasm"    "compile_commands.json"
The center tab represents the already linked guest. Under the three
tabs put the small label "Replay preprocessing for each C source".

2. "C++ · wamr-api-extract"
Split this stage into two equally prominent panels.
Left panel header "Clang AST". Under it print:
int32_t send(Packet *p);
NativeSymbol → send_native
Right panel header "LLVM Wasm reader". Under it print:
port.send
(i32) → i32
Draw one small down arrow at the bottom center of this entire stage,
labeled "Versioned JSON". Clang reads expanded C, LLVM reads app.wasm.

3. "Python · Generate C probes"
Center the large code line "offsetof(Packet, id)".
Below, use two horizontally aligned boxes with these exact labels:
"Guest compiler → 0 bytes"   "Native compiler → 4 bytes"
Add a small horizontal annotation "Read temporary object files".
The numbers are measured byte offsets, not record sizes. The build
compilers produce the measurements. Keep them outside the C++ stage.

4. "Python · Compare and report"
One concise row of results, green on the left and red on the right:
"call_abi = verified"        "data_layout = mismatch"

Do not depict a running Wasm instance. The checker extracts static
facts and reads compiler output. No C++ application input, target
execution, debug information or DWARF is required in this example.
```

**Review** — The Clang AST identifies declarations. The two compiler results (0 and 4) are offsets of `id`, measured in bytes. Each target compiler supplies its own layout. The C++ helper and Python exchange [versioned facts](../../utils/extractor/main.cpp), while [probe evaluation](../../utils/compiler/probe.py) reads object data.

## 05. From a linked import to a native provider

[Native registrations](../implementation.md#native-registrations) · `provider-lookup.png`

```text
Create one landscape PNG, aspect ratio 3:2, for the WAMR engineering
handbook. Make a crisp, information-rich technical plate with a white
background, navy headings, cobalt blue guest accents and deep teal
native accents. Use clean horizontal bands, fine rules, pale code panels,
bold sans-serif headings and large high-contrast monospace for code.
Preserve the exact spelling, punctuation and case of every label and
code line below. Keep even the smallest labels readable at 900 px wide.
Use only the requested visible text. No decorative text, logos or shadows.

Draw a technical example of how a linked import finds a native wrapper.
Use the title "Resolving port.read". Show the relationship between the
actual registration call and the NativeSymbol table, with enough room
for readable code. This is a lookup step, before checking the ABI.

TOP. Two panels next to each other.
Left panel, blue header "Linked import". Print these three lines:
module = port
field = read
(i32) → i32
Right panel, teal header "NativeSymbol table". Print this exact C
snippet on three lines, preserving quotes and punctuation:
NativeSymbol entries[] = {
    { "read", read_native, "(*)i", NULL }
};

MIDDLE. Put one full-width code panel under the two inputs, headed
"Registration call". Set this C expression in large monospace:
wasm_runtime_register_natives("port", entries, 1);
Under it align three small chips:
"module · port"       "table · entries"       "count · 1"
This example registers exactly the first row. Highlight the shared
module name port and field name read with subtle outlines.

Draw a single downward arrow from the registration call to a wide
resolved row headed "Selected provider". Typeset exactly:
port.read   →   read_native   →   (*)i
Keep the import name, wrapper name and signature visibly distinct.
Do not display a verified verdict. Signature checking is still pending.

BOTTOM. Two muted side-by-side exception cards under the small heading
"Other lookup outcomes". Do not connect these cards to the selected row.
Left card with red border:
"Complete search, no match"
"MISSING_PROVIDER"
"mismatch"
Right card with amber border:
"Registration uncertain"
"PROVIDER_UNRESOLVED"
"unverified"

All words in quotation marks are labels without the surrounding quotes,
except in the two C snippets where literal double quotes are required.
```

**Review** — The lookup key is `port.read`, and `read_native` is the wrapper. Only a complete search can establish absence. See [provider resolution](../../utils/checks/bindings.py) and [import classification](../../utils/audit.py).

## 06. Equal field offsets, incompatible alignment

[Layout measurement](../implementation.md#layout-measurement) · `alignment-probe.png`

```text
Create one landscape PNG, aspect ratio 3:2, for the WAMR engineering
handbook. Make a crisp, information-rich technical plate with a white
background, navy headings, cobalt blue guest accents and deep teal
native accents. Use clean horizontal bands, fine rules, pale code panels,
bold sans-serif headings and large high-contrast monospace for code.
Preserve the exact spelling, punctuation and case of every label and
code line below. Keep even the smallest labels readable at 900 px wide.
Use only the requested visible text. No decorative text, logos or shadows.

Design a worked compiler experiment titled "Packet · Alignment matters".
This is direct access to a pointed-to struct on a wasm32 guest and a
Linux x86-64 native host. Keep the exact field names a and b.

TOP. Two equal C declaration cards, blue guest and teal native.
Left header "Guest · wasm32". Exact four-line C excerpt:
struct __attribute__((packed)) Packet {
    uint32_t a;
    uint32_t b;
};
Right header "Native · x86-64". Exact four-line C excerpt:
struct Packet {
    uint32_t a;
    uint32_t b;
};
The packed attribute appears only on the guest side. Both records
have two consecutive four-byte fields. Do not add padding.

Under those cards place a centered horizontal process strip reading
"Compile probe → Read object data". The probes are never executed.

MIDDLE. A full-width, finely ruled table headed "Measurements in bytes".
Use precisely these headers and four rows, with extra room for the
monospace expression in the first column. Align the numbers vertically.
Expression                   Guest    Native
sizeof(struct Packet)          8        8
offsetof(struct Packet, a)     0        0
offsetof(struct Packet, b)     4        4
_Alignof(struct Packet)        1        4
Highlight only the final row in amber. The 1 and 4 are alignment
values, not field offsets. Do not display an actual pointer address.

BOTTOM. Show the directional comparison:
"Guest guarantees 1 byte"    <    "Native requires 4 bytes"
Then a red diagnostic footer with "LAYOUT_ALIGNMENT" on the left,
"param[0].align" in the center and "mismatch" at the right.
Keep the underscore, brackets and decimal digit in the path exact.
The error concerns the root alignment for in-place access. Do not
suggest that changing the record size or copying bytes is the test.
```

**Review** — Both versions of `struct Packet` have size 8, with field offsets 0 and 4. For direct access, the native alignment requirement must fit the guest guarantee. Reversing the two alignments changes the verdict. See the [directional alignment check](../../utils/checks/compare.py#L611-L624).

## 07. Converted pointers and explicit guest offsets

[Pointer arguments and returns](../implementation.md#pointer-arguments-and-returns) · `guest-addresses.png`

```text
Create one landscape PNG, aspect ratio 3:2, for the WAMR engineering
handbook. Make a crisp, information-rich technical plate with a white
background, navy headings, cobalt blue guest accents and deep teal
native accents. Use clean horizontal bands, fine rules, pale code panels,
bold sans-serif headings and large high-contrast monospace for code.
Preserve the exact spelling, punctuation and case of every label and
code line below. Keep even the smallest labels readable at 900 px wide.
Use only the requested visible text. No decorative text, logos or shadows.

Show three independent WAMR v1 declaration checks under the heading
"Guest addresses · Three contracts". Each example is its own wide
horizontal strip with the guest and native code side by side and
a narrow result strip below. Show the three signatures in dark badges.
The code shows the relevant argument or result only. Do not invent
additional parameters. Use the following exact text.

01   "Converted argument"                       "(*)i"
Blue "Guest" side: Packet *p
Teal "Native" side: Packet *p
Centered note: "WAMR converts the offset"
Smaller detail: "Matching Packet layouts"
Under this case place two green badges:
"Call ABI verified"  and  "Data Layout verified"

02   "Explicit offset argument"                 "(i)i"
Blue "Guest" side: Packet *p
Teal "Native" side: uint32_t offset
Centered note: "Native pointee unknown"
Under this case place green and amber badges:
"Call ABI verified"  and  "Data Layout unverified"

03   "Pointer result"                           "(i)i"
Blue "Guest" side: void *malloc(size_t n)
Teal "Native" side: uint32_t result
Centered note: "Unsigned 32-bit return slot"
Under this case place green and neutral gray badges:
"Call ABI verified"  and  "Data Layout not_applicable"

In cases 2 and 3 the signature is intentionally identical. In case 2,
highlight the i INSIDE the parentheses. In case 3, highlight the i AFTER
the closing parenthesis. Keep the underscore in not_applicable.

Add a thin red footer: "Signed guest offset → ADDRESS_ABI mismatch".
This rule applies to native integer slots carrying guest data addresses.
It does not change the rule for WAMR-converted arguments. Omit all
unrequested prose and do not imply automatic conversion of a result.
```

**Review** — Rows two and three intentionally share `(i)i`. Row two needs a native pointee to compare with the guest object. Row three checks only the returned address representation. See the [address rules](../../utils/checks/contracts.py) and [verification-level tests](../../tests/integration/test_verification_levels.py).

## 08. Two address translations in `fd_read`

[Worked example](../implementation.md#worked-example-from-wamrs-fd_read) · `fd-read-descriptor.png`

```text
Create one landscape PNG, aspect ratio 3:2, for the WAMR engineering
handbook. Make a crisp, information-rich technical plate with a white
background, navy headings, cobalt blue guest accents and deep teal
native accents. Use clean horizontal bands, fine rules, pale code panels,
bold sans-serif headings and large high-contrast monospace for code.
Preserve the exact spelling, punctuation and case of every label and
code line below. Keep even the smallest labels readable at 900 px wide.
Use only the requested visible text. No decorative text, logos or shadows.

Title "fd_read · Two address translations". Badge "(i*i*)i".
This should be a dense but elegant quick reference sheet. Use exactly
the content in the following four sections, without extra explanatory
sentences, summaries, subtitles or repeated text. Use one navy strip
as a header per section. Do not print any layout instructions.

Section 1 heading: "1   Function arguments"
Make a single horizontal row of FOUR labels with the given indices:
0 · fd       1 · iovs       2 · count       3 · nread
Add two annotations only: "Outer pointer" under iovs, "Element count"
under count. Emphasize the second argument with a blue highlight.

Section 2 heading: "2   Same 8 bytes"
Make precisely this grid with a wide left column and two equal field columns:
Type                   Bytes 0–3         Bytes 4–7
__wasi_iovec_t         buf               buf_len
iovec_app_t            buf_offset        buf_len
Add just one short annotation "The embedded address is still an offset".
Use two underscores before wasi, one underscore before t.

Section 3 heading: "3   Inside the native wrapper"
Create a compact three-line code panel, with verbs in the narrow left
column and monospace C snippets in the wide right column. Exact rows:
Validate       validate_app_addr(buf_offset, buf_len)
Translate      iovec->buf = addr_app_to_native(buf_offset);
Set length     iovec->buf_len = buf_len;
Emphasize that the destination is a separate host vector with a small
pill reading "Separate native vector".

Section 4 heading: "4   Independent verdicts"
Draw this single full-width table, making room for the command in
the first column. Use green for verified, amber for unverified.
Command                      Call ABI        Data Layout
check                        verified        unverified
check --implementation       verified        verified
Finish the figure at the table's bottom border. Do not print any footer.
```

**Review** — Call ABI verifies in both scopes. The default findings are `LAYOUT_PRIVATE_FIELD` and `LAYOUT_POINTER` at `param[1].buf`. The [wrapper](../../../../core/iwasm/libraries/libc-wasi/libc_wasi_wrapper.c#L477-L531) validates the range before translating each embedded offset.

## 09. What the raw `path_open` declaration loses

[Erased imports](../implementation.md#pointer-arguments-and-returns) · `path-open-evidence.png`

```text
Create one landscape PNG, aspect ratio 3:2, for the WAMR engineering
handbook. Make a crisp, information-rich technical plate with a white
background, navy headings, cobalt blue guest accents and deep teal
native accents. Use clean horizontal bands, fine rules, pale code panels,
bold sans-serif headings and large high-contrast monospace for code.
Preserve the exact spelling, punctuation and case of every label and
code line below. Keep even the smallest labels readable at 900 px wide.
Use only the requested visible text. No decorative text, logos or shadows.

Title "path_open · Erased pointer types"
Context badge "wasi-sdk 29 · Linux x86-64"
Make an accurate worked example of a single registered WASI function.
Typeset the following content as three bands. No explanatory paragraphs.

First band header "Guest SDK"
On its own line in monospace:
size_t path_len = strlen(path);
Add this one annotation: "The SDK supplies the path length".

Second band header "Linked Wasm and registration"
Give the Wasm signature code a large monospace badge: "(ii*~iIIi*)i"
Alongside it show "Result · i32". The result sits outside the table.
Below, reproduce this precise table. Each of the three rows has a
row label and NINE individual columns. Column indices start at 0.
Index       0     1     2     3     4     5     6     7     8
Wasm        i32   i32   i32   i32   i32   i64   i64   i32   i32
Signature   i     i     *     ~     i     I     I     i     *

Tint columns 2 and 8 pale amber. The two capital I symbols in columns
5 and 6 must be clearly distinct from the lowercase i symbols.
Place a small key immediately underneath the grid with three items:
"2 · Path address"    "3 · Byte count"    "8 · Output address"

Third band header "Declaration Verification"
On the left, in dark green, print these two lines:
Call ABI verified
Slots match
On the right, in amber, print these three lines:
Data Layout unverified
MEMORY_ROLE
param[2], param[8]

At the very bottom place just one navy footer:
"An i32 slot alone cannot identify a pointee".
No invented steps, no extra text, no other rows.
```

**Review** — Positions 5 and 6 are the only `i64` arguments. The [registration](../../../../core/iwasm/libraries/libc-wasi/libc_wasi_wrapper.c#L2412) and the [raw-slot checks](../../utils/checks/signatures.py) explain why compatible slots can coexist with missing pointee evidence.

## 10. How to read the audit totals

[Native API audit](../wamr-native-api-audit.html#analysis) · `audit-verdicts.png`

This fixed example belongs in the [audit analysis](../wamr-native-api-audit.html#analysis). When updating it for another build, read the selected target and scope from the audit’s embedded `audit-data` and recalculate all three rows.

```text
Create one landscape PNG, aspect ratio 3:2, for the WAMR engineering
handbook. Make a crisp, information-rich technical plate with a white
background, navy headings, cobalt blue guest accents and deep teal
native accents. Use clean horizontal bands, fine rules, pale code panels,
bold sans-serif headings and large high-contrast monospace for code.
Preserve the exact spelling, punctuation and case of every label and
code line below. Keep even the smallest labels readable at 900 px wide.
Use only the requested visible text. No decorative text, logos or shadows.

Create a technical results sheet headed "WAMR · 262 registrations".
Add a subtitle "Linux x86-64 · pthread · Declaration Verification".
The data are a fixed snapshot. Show the small tag "Revision 4d438b28".
Make a table of precise numbers, not an approximate statistical chart.

TOP. A full-width table under the heading "Three views of the same imports".
Use the exact FIVE columns and THREE data rows given below. Align all
digits with tabular numerals. Make text large enough for desktop reading.
Color only the header cells for status: green verified, red mismatch,
amber unverified, gray not_applicable. Keep the zeroes visible.
Check          verified   mismatch   unverified   not_applicable
Call ABI          256         6           0              0
Data Layout        83         9          77             93
Overall           174        15          73              0

MIDDLE. Two distinct calculation panels. Use the following short labels
and exact equations in large type.
Left panel: "Mismatch takes priority"
"6 + 9 = 15"
"Call ABI + Data Layout"
Right panel: "Overlapping findings"
"77 − 4 = 73"
"Four also fail Call ABI"
These equations apply to this snapshot only. Do not add the three table
rows. Do not draw a funnel or invent percentages.

BOTTOM. A separated navy strip headed "WAMR loader" with two strong
numeric labels "260 linked" and "2 unlinked". Beneath the unlinked
number show exactly two monospaced names on separate lines:
env.abort
env.__cxa_begin_catch
Use two underscores before cxa. Do not draw an arrow from the loader to
the table. Linkage does not establish a C record layout.
```

**Review** — Each row sums to 262. Four registrations with an unverified Data Layout also have a Call ABI mismatch. They count as mismatches overall, which explains why 77 becomes 73. Loader linkage is independent of the two checker levels.

## 11. Read linked imports with LLVM

[Guest imports](../implementation.md#guest-imports) · `linked-imports.png`

```text
Create one landscape PNG, aspect ratio 3:2, for the WAMR engineering
handbook. Make a crisp, information-rich technical plate with a white
background, navy headings, cobalt blue guest accents and deep teal
native accents. Use clean horizontal bands, fine rules, pale code panels,
bold sans-serif headings and large high-contrast monospace for code.
Preserve the exact spelling, punctuation and case of every label and
code line below. Keep even the smallest labels readable at 900 px wide.
Use only the requested visible text. No decorative text, logos or shadows.

Create a binary format diagram titled "LLVM · Read linked imports".
Show one actual wasm32 example, with the name "app.wasm". The focus
is the lookup from an import's type index to the function type. Use
two parallel section cards at the top, followed by an import summary
and a structured data example. Preserve all indices and quoted names.

TOP LEFT. Blue header "Type section". Two monospace rows:
type[0]   (i32) → i32
type[1]   () → i32
Highlight only type[0]. Keep type[1] visible in light gray.

TOP RIGHT. Teal header "Import section". Show this exact short list:
module = port
field = send
kind = function
type index = 0
Draw one fine connector from index 0 to type[0] in the other panel.
Do not connect the import to type[1].

MIDDLE. One lightly shaded full-width code panel labeled "Wasm text".
Show this exact import in two lines:
(import "port" "send"
  (func (param i32) (result i32)))

BOTTOM. Navy header "Extractor output". Draw a large monospace code
panel displaying this single JSON object on five lines, including the
double quotes, brackets and commas:
{
  "module": "port", "field": "send",
  "kind": "function", "ordinal": 0,
  "params": ["i32"], "results": ["i32"]
}
This object is one item in the imports array. Keep the JSON exact.

Add a small separate gray footer:
"Local function: run · type[1]"
"Excluded from imports"
Do not show a guest pointer type in the Wasm output. That information
comes from C declarations at a different step. No invented data.
```

**Review** — This probe has one function import, `port.send`. Its type index selects `type[0]`. The import ordinal and the type index happen to be zero here, but they refer to different tables. The locally defined `run` uses `type[1]`. See the [linked Wasm reader](../../utils/extractor/wasm.cpp).
