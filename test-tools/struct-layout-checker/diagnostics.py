"""Layout-only checks share one DWARF reader and the typed record comparator."""
import json
import os
from pathlib import Path
import shlex
import shutil
from tempfile import TemporaryDirectory

from compare import compare_record
from discovery import discover_structs
from dwarf import read_layouts
from extract import run
from report import finding
from report import summarize


SYSTEM_RECORDS = set("""
    stat timespec timeval tm sockaddr sockaddr_in sockaddr_in6 sockaddr_storage
    iovec addrinfo pollfd dirent sigaction sigset_t pthread_attr_t sched_param
    rusage rlimit statfs statvfs utsname passwd group hostent servent protoent
    netent lconv flock termios winsize
""".split())


def _probe(args, selected, dumper):
    """Force a debug entry for every selected header type in both objects."""
    flags = shlex.split(args.native_flags)
    headers, types = set(), {}
    for source in args.source:
        records, unchecked = discover_structs(source, args.include_dir, flags)
        for ptr in unchecked:
            print(f"Unchecked pointer: {ptr['func_name']} param[{ptr['param_idx']}] {ptr['param_type']}")
        for record in records:
            name = record["struct_name"]
            if selected and name not in selected:
                continue
            headers.add(record["header_path"])
            types[name] = record["spelling"]
    if selected and selected - types.keys():
        raise ValueError(f"no shared declaration for {sorted(selected - types.keys())}")
    if not types:
        return {}, {}, set()
    lines = ["#include <stdint.h>", "#include <stddef.h>"]
    lines.extend("#include " + json.dumps(p) for p in sorted(headers))
    lines.extend(f"{typ} __attribute__((used)) probe_{name};" for name, typ in types.items())
    includes = ["-I" + d for d in args.include_dir]
    with TemporaryDirectory() as tmp:
        src = Path(tmp) / "probe.c"
        src.write_text("\n".join(lines) + "\n")

        def compile_object(cc, options, name):
            obj = Path(tmp) / name
            run([cc, *options, *includes, "-g", "-c", src, "-o", obj])
            return read_layouts(obj, dumper)

        host = compile_object(args.native_cc, flags, "native.o")
        wasm = compile_object(Path(args.wasi_sdk) / "bin/clang",
                              ["--target=wasm32", *shlex.split(args.wasm_flags)], "wasm.o")
        return host, wasm, set(types)


def _describe(record):
    return ", ".join(f"{f['name']}@{f['offset']} ({f['type'].get('size')}B)"
                     for f in record.get("fields") or [])


def diagnose(args):
    sdk = getattr(args, "wasi_sdk", os.getenv("WASI_SDK_PATH", "/opt/wasi-sdk"))
    dumper = args.llvm_dwarfdump or shutil.which("llvm-dwarfdump") or Path(sdk) / "bin/llvm-dwarfdump"
    names = {s.strip() for s in args.structs.split(",")} if args.structs else set()
    if args.command == "source":
        host, guest, names = _probe(args, names, dumper)
    else:
        host = read_layouts(args.native, dumper)
        guest = read_layouts(args.wasm, dumper)
        if not names:
            names = host.keys() & guest.keys()
            if not args.no_filter:
                names -= SYSTEM_RECORDS

    if not names:
        return summarize([finding("unverified", "NO_COVERAGE",
                                  "no shared records selected, check headers and -g")], {})
    findings = []
    checked = 0
    for name in sorted(names):
        if name not in host or name not in guest:
            findings.append(finding("unverified", "DWARF", "missing required record", name))
            continue
        checked += 1
        if not args.quiet:
            print(f"{name}  guest={guest[name]['size']}B  native={host[name]['size']}B")
            if args.verbose:
                print("  guest ", _describe(guest[name]))
                print("  native", _describe(host[name]))
        contract = {"path": name, "dwarf": True, "guest_records": guest, "native_records": host}
        issues = compare_record(guest[name], host[name], contract)
        for issue in issues:
            if issue["code"] == "LAYOUT":
                issue["message"] += ". Check field widths, aligned(8) requirements and preceding padding."
                if issue["expected"] == 4 and issue["actual"] == 1:
                    issue["message"] += " For a shared enum consider uint32_t."
        findings.extend(issues)
    return summarize(findings, {"records_required": len(names), "records_checked": checked})
