"""Optional C guards for compiler-measurable parts of a typed contract."""
import hashlib
import json
from collections import deque
from pathlib import Path
import re
import os
import shutil
import tempfile

from extract import digest, run
from report import finding


def generate_asserts(guards, fingerprint=""):
    """Return deterministic guards. Typed checks remain mandatory alongside them."""
    lines = ["/* Generated WAMR API guards. Do not edit. */",
             "/* Input fingerprint " + hashlib.sha256(fingerprint.encode()).hexdigest() + " */",
             "#include <stddef.h>"]
    # Fingerprints are JSON encoded in a C string to prevent comment injection.
    lines.append("#define WAMR_API_GUARD_INPUT " + json.dumps(fingerprint))
    assertions = set()
    pending = deque(guards)
    visited = set()
    while pending:
        guard = pending.popleft()
        native, guest = guard["record"], guard["guest"]
        identity = (guest.get("id", id(guest)), native.get("id", id(native)))
        if identity in visited:
            continue
        visited.add(identity)
        spelling = native.get("spelling", "")
        if not re.fullmatch(r"(?:struct\s+|union\s+)?[A-Za-z_]\w*", spelling):
            raise ValueError("Record has no safely nameable C spelling")
        if native.get("union") or guest.get("union"):
            raise ValueError("Cannot generate guards for unsupported unions")

        def add(expression, value):
            if not isinstance(value, int) or value < 0:
                raise ValueError("Missing or invalid layout evidence")
            assertion = f'{expression} == {value}'
            assertions.add('_Static_assert(' + assertion + ', ' +
                           json.dumps(assertion) + ');')

        add(f"sizeof({spelling})", guest.get("size"))
        add(f"_Alignof({spelling})", guest.get("align"))
        mapping = guard.get("contract", {}).get("fields", {})
        native_fields = {field["name"]: field for field in native.get("fields", [])}
        for field in guest.get("fields", []):
            if "bit_width" in field:
                raise ValueError("Cannot use offsetof or sizeof on bitfields")
            name = mapping.get(field["name"], field["name"])
            if not re.fullmatch(r"[A-Za-z_]\w*", name):
                raise ValueError("Field has no safely nameable C spelling")
            add(f"offsetof({spelling}, {name})", field.get("offset"))
            expression = f"(({spelling} *)0)->{name}"
            typ = field["type"]
            add(f"sizeof({expression})", typ.get("size"))
            while typ.get("kind") == "array":
                count = typ.get("count")
                if not isinstance(count, int) or count <= 0:
                    raise ValueError("Unknown array extent")
                add(f"sizeof({expression}) / sizeof({expression}[0])", count)
                typ = typ["element"]
                expression += "[0]"
            native_field = native_fields.get(name)
            native_type = native_field["type"] if native_field else {}
            while native_type.get("kind") == "array":
                native_type = native_type["element"]
            if typ.get("kind") == "record":
                contract = guard.get("contract", {})
                gr = contract.get("guest_records", {}).get(typ.get("record"))
                nr = contract.get("native_records", {}).get(native_type.get("record"))
                if gr is None or nr is None:
                    raise ValueError("Missing nested guard evidence")
                pending.append({"record": nr, "guest": gr, "contract": {
                    "guest_records": contract.get("guest_records", {}),
                    "native_records": contract.get("native_records", {})}})
    return "\n".join(lines + sorted(assertions)) + "\n"


def write_asserts(output_dir, guards, fingerprint=""):
    """Write the complete generated file inventory for freshness checks."""
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    output = generate_asserts(guards, fingerprint)
    header = directory / "wamr_api_guards.h"
    header.write_text(output)
    manifest = {"version": 1, "fingerprint": fingerprint,
                "files": {header.name: hashlib.sha256(output.encode()).hexdigest()}}
    (directory / "manifest.json").write_text(json.dumps(manifest, sort_keys=True, indent=2) + "\n")


def _tree(folder):
    return {str(f.relative_to(folder)): digest(f) for f in Path(folder).rglob("*") if f.is_file()}


def confirm_guards(native, groups, profile, build, args):
    """Compile in the original translation unit's context, including private types."""
    findings = []
    base = os.path.commonpath([str(Path(args.profile).resolve().parent),
                              *[u["source"] for u in native],
                              *profile.get("guest", {}).get("sources", [])])
    with tempfile.TemporaryDirectory() as tmp:
        output = Path(tmp) / "guards"
        for i, unit in enumerate(native):
            selected = groups.get(unit["source"])
            if not selected:
                continue
            cmd = unit["command"]
            name = f"{i}-{Path(unit['source']).stem}"
            inputs = json.dumps([profile, build, selected], sort_keys=True)
            if base != os.path.sep:
                inputs = inputs.replace(base + os.path.sep, "./")
            fingerprint = hashlib.sha256(inputs.encode()).hexdigest()
            folder = output / name
            write_asserts(folder, selected, fingerprint)
            probe = Path(tmp) / f"{name}.c"
            probe.write_text('#include ' + json.dumps(unit["source"]) + '\n#include '
                             + json.dumps(str(folder / "wamr_api_guards.h")) + '\n')
            try:
                run([cmd["compiler"], *cmd["flags"], "-fsyntax-only", str(probe)], cmd["directory"])
            except ValueError as exc:
                findings.append(finding("unverified", "COMPILER", str(exc)))
        if args.emit_guards:
            output.mkdir(exist_ok=True)
            shutil.copytree(output, args.emit_guards, dirs_exist_ok=True)
        if args.verify_guards and (not Path(args.verify_guards).is_dir()
                                   or _tree(output) != _tree(args.verify_guards)):
            findings.append(finding("unverified", "STALE_GUARDS", "generated files differ"))
    return findings
