"""Compare indexed definitions without treating parse gaps as deletions."""
from collections import Counter

from .models import Change, Snapshot
from .parser import module_name
from .resolver import unique_symbols


def _unavailable(snapshot: Snapshot) -> tuple[set[str], set[str]]:
    module_counts = Counter(m.name for m in snapshot.modules)
    blocked_modules = {name for name, count in module_counts.items() if count > 1}
    blocked_modules.update(module_name(d.location.path) for d in snapshot.diagnostics if d.reason.startswith("parse failed"))
    symbol_counts = Counter(s.id for m in snapshot.modules for s in m.symbols)
    blocked_symbols = {name for name, count in symbol_counts.items() if count > 1}
    return blocked_modules, blocked_symbols


def compare_symbols(base: Snapshot, head: Snapshot) -> tuple[Change, ...]:
    old, new = unique_symbols(base), unique_symbols(head)
    old_blocked_modules, old_blocked_symbols = _unavailable(base)
    new_blocked_modules, new_blocked_symbols = _unavailable(head)
    blocked_modules = old_blocked_modules | new_blocked_modules
    blocked_symbols = old_blocked_symbols | new_blocked_symbols
    changes = []
    for symbol_id in sorted(old.keys() | new.keys()):
        if (symbol_id.split(":", 1)[0] in blocked_modules or symbol_id in blocked_symbols
                or any(s and s.owner_class in blocked_symbols for s in (old.get(symbol_id), new.get(symbol_id)))):
            continue
        before, after = old.get(symbol_id), new.get(symbol_id)
        if before is None:
            changes.append(Change(symbol_id, "ADDED", False, None, after))
        elif after is None:
            changes.append(Change(symbol_id, "REMOVED", False, before, None))
        elif before.fingerprint != after.fingerprint:
            changes.append(Change(symbol_id, "MODIFIED", before.signature != after.signature, before, after))
    return tuple(changes)
