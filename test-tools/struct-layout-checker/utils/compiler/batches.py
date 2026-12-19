"""Batch layout probes without losing coverage when a single type fails."""

from collections import defaultdict
from pathlib import Path

from .commands import commands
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
        selected[name] = choices[0]
    return selected


def measure_units(functions, coverage, side, *, headers=(), sources=None):
    """Use each unit's compiler, or a native source for the guest schema."""
    groups = {}
    for fn, unit in functions:
        if fn:
            _, keys = groups.setdefault(unit["source"], (unit, set()))
            keys.update(roots(fn, native=side == "native"))
    for key, unit in headers:
        groups.setdefault(unit["source"], (unit, set()))[1].add(key)

    count = 0
    used = set()
    for unit, keys in groups.values():
        if not keys:
            continue
        if sources is None:
            facts = _batch(unit, keys, unit["_command"])
            unit["_measured_record_ids"] = {
                key for key, rec in facts.items() if "probe_error" not in rec
            }
            count += len(unit["_measured_record_ids"])
            # A forward declaration has an id but no record definition in
            # the AST. Preserve its failed probe for the corresponding import.
            records = {r["id"]: r for r in unit["records"]}
            records.update(facts)
            unit["records"] = list(records.values())
            continue

        # Keep the whole nested record graph tied to the command for its root.
        records = {r["id"]: r for r in unit["records"]}
        batches = defaultdict(set)
        unit["_portable"] = {}
        for key in keys:
            name = records[key]["name"]
            group = name if name in sources else ""
            used.add(group)
            if "probe_error" in records[key]:
                unit["_portable"][key] = {key: {"id": key}}
                continue
            if group not in sources:
                error = f"no --native-source selected for {name}"
                unit["_portable"][key] = {key: {"id": key, "probe_error": error}}
                continue
            batches[group].add(key)
        for group, ids in batches.items():
            command = sources[group]
            facts = _batch(unit, ids, command)
            for record in facts.values():
                record["location"] = str(command.source)
                record["guest_schema"] = True
            count += sum("probe_error" not in r for r in facts.values())
            for key in ids:
                unit["_portable"][key] = facts
    if sources:
        unused = set(sources) - used - {""}
        if unused:
            raise ValueError("unknown --native-source record: " + ", ".join(sorted(unused)))
    coverage[("native" if sources else side) + "_records_probed"] = count


def native_probe_count(rows):
    """Count measured records reachable from these rows, sharing native work."""
    selected = {}
    for row in rows:
        if not row or row["mode"] == "raw" or not row.get("function"):
            continue
        unit = row["unit"]
        _, keys = selected.setdefault(id(unit), (unit, set()))
        keys.update(roots(row["function"], native=True))
    count = 0
    for unit, pending in selected.values():
        records = {r["id"]: r for r in unit["records"]}
        reached = set()

        def visit(typ):
            if typ.get("kind") == "record":
                pending.add(typ["record"])
            elif typ.get("kind") == "array":
                visit(typ.get("element", {}))

        while pending:
            key = pending.pop()
            if key in reached:
                continue
            reached.add(key)
            for field in records.get(key, {}).get("fields", []):
                visit(field["type"])
        count += len(reached & unit.get("_measured_record_ids", set()))
    return count
