"""Batch layout probes without losing coverage when a single type fails."""

from collections import defaultdict
from pathlib import Path

from .commands import commands
from .identity import record_compiler
from .layouts import measure_records, roots


def _batch(unit, keys, command):
    try:
        return measure_records(unit, keys, command)
    except ValueError as exc:
        if len(keys) == 1:
            (key,) = keys
            record = next(
                (r for r in unit["records"] if r["id"] == key),
                {"id": key, "name": key.rsplit(":", 1)[-1]},
            )
            return {
                key: dict(record, probe_error=f"{command.source}: {record.get('name', key)}: {exc}")
            }
        # Bisect failed batches. The common case still compiles once per file.
        keys = sorted(keys)
        mid = len(keys) // 2
        facts = _batch(unit, keys[:mid], command)
        facts.update(_batch(unit, keys[mid:], command))
        return facts


def header_records(units, headers):
    """Select named records by definition site, across guest translation units."""
    requested = {Path(path).resolve() for path in headers}
    seen, selected = set(), []
    if requested:
        for unit in units:
            for record in unit["records"]:
                path = Path(record["location"].rsplit(":", 2)[0])
                path = (unit["_command"].cwd / path).resolve()
                if path in requested and record["name"]:
                    seen.add(path)
                    selected.append((record["id"], unit))
    missing = requested - seen
    if missing:
        raise ValueError(
            "no named guest records defined in " + ", ".join(map(str, sorted(missing)))
        )
    return selected


def native_sources(args):
    """A default translation unit plus optional per-type overrides."""
    selected = {}
    for spec in args.native_source or [""]:
        name, separator, source = spec.partition("=")
        if not separator:
            name, source = "", spec
        if name in selected:
            raise ValueError(f"duplicate --native-source for {name or 'default source'}")
        choices = commands(args.native_db, source or None, args.native_target, args.native_path_map)
        if len(choices) != 1:
            raise ValueError("select the source with the shared declarations using --native-source")
        record_compiler(choices[0], "native")
        selected[name] = choices[0]
    return selected


def _root_groups(functions, headers=(), *, native=False, implementation=False):
    """Batch distinct roots by translation unit, including opt-in header records."""
    groups = {}
    for fn, unit in functions:
        if fn:
            _, keys = groups.setdefault(unit["source"], (unit, set()))
            keys.update(roots(fn, native=native, implementation=implementation))
            if native and implementation:
                for check in fn.get("_helper_layout_checks", []):
                    keys.add(check["caller_type"]["record"])
                    owner = check["unit"]
                    groups.setdefault(owner["source"], (owner, set()))[1].add(
                        check["helper_type"]["record"]
                    )
    for key, unit in headers:
        groups.setdefault(unit["source"], (unit, set()))[1].add(key)
    return [(unit, keys) for unit, keys in groups.values() if keys]


class Measurements:
    """Per-invocation compiler results, separate from the original AST facts."""

    def __init__(self, functions, headers=(), *, native=False, implementation=False):
        self._units = {}
        self._measured = set()
        self._implementation = implementation
        functions = list(functions)
        for unit, keys in _root_groups(
            functions, headers, native=native, implementation=implementation
        ):
            source = unit["source"]
            facts = _batch(unit, keys, unit["_command"])
            # Keep failed probes as well, including forward declarations
            # with no definition in the original list.
            records = {r["id"]: r for r in unit["records"]}
            records.update(facts)
            self._units[source] = dict(unit, records=list(records.values()))
            self._measured.update(
                (source, key) for key, r in facts.items() if "probe_error" not in r
            )

        if native and implementation:
            self._check_helper_layouts(functions)

    def _check_helper_layouts(self, functions):
        from ..checks.implementation_helpers import changes_pointee

        def pointee(scope, typ):
            record = next((r for r in scope["records"] if r["id"] == typ["record"]), {})
            return dict(typ, **{k: record[k] for k in ("size", "align") if k in record})

        for function, unit in functions:
            if not function:
                continue
            for check in function.get("_helper_layout_checks", []):
                caller = self.unit(unit)
                helper = self.unit(check["unit"])
                declared, observed = check["caller_type"], check["helper_type"]
                measured = all(
                    (scope["source"], typ["record"]) in self._measured
                    for scope, typ in ((caller, declared), (helper, observed))
                )
                if not measured or changes_pointee(
                    caller, pointee(caller, declared), helper, pointee(helper, observed)
                ):
                    marker = {"kind": "typed_reinterpretation", "param": check["param"]}
                    if marker not in function["memory_evidence"]:
                        function["memory_evidence"].append(marker)

    def unit(self, unit):
        return self._units.get(unit["source"], unit)

    @property
    def count(self):
        return len(self._measured)

    def count_for(self, rows):
        """Count only measured records reachable by this app's native wrappers."""
        functions = ((r["function"], r["unit"]) for r in rows if r and r["mode"] != "raw")
        reached = set()
        for unit, pending in _root_groups(
            functions, native=True, implementation=self._implementation
        ):
            source = unit["source"]
            records = {r["id"]: r for r in self.unit(unit)["records"]}
            while pending:
                key = pending.pop()
                if (source, key) in reached:
                    continue
                reached.add((source, key))
                for field in records.get(key, {}).get("fields", []):
                    typ = field["type"]
                    while typ.get("kind") == "array":
                        typ = typ.get("element", {})
                    if typ.get("kind") == "record":
                        pending.add(typ["record"])
        return len(reached & self._measured)


def measure_portable(declarations, headers, sources):
    """Measure the guest schema with the native command selected for each root."""
    portable = {}
    count = 0
    used = set()
    for unit, keys in _root_groups(declarations, headers):
        records = {r["id"]: r for r in unit["records"]}
        batches = defaultdict(set)
        for key in keys:
            name = records[key]["name"]
            group = name if name in sources else ""
            used.add(group)
            if "probe_error" in records[key]:
                portable[unit["source"], key] = {key: {"id": key}}
            elif group not in sources:
                error = f"no --native-source selected for {name}"
                portable[unit["source"], key] = {key: {"id": key, "probe_error": error}}
            else:
                batches[group].add(key)
        for group, ids in batches.items():
            command = sources[group]
            facts = _batch(unit, ids, command)
            for record in facts.values():
                record["location"] = str(command.source)
                record["guest_schema"] = True
            count += sum("probe_error" not in r for r in facts.values())
            # Nested records must use the same command as their root.
            for key in ids:
                portable[unit["source"], key] = facts
    unused = set(sources) - used - {""}
    if unused:
        raise ValueError("unknown --native-source record: " + ", ".join(sorted(unused)))
    return portable, count
