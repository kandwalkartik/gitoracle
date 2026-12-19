"""Immutable data structures for the deterministic analysis core."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import inspect


class Status(str, Enum):
    VERIFIED_STATIC = "VERIFIED_STATIC"
    POTENTIAL_IMPACT = "POTENTIAL_IMPACT"
    UNRESOLVED = "UNRESOLVED"


@dataclass(frozen=True)
class Location:
    path: str
    line: int
    end_line: int


@dataclass(frozen=True)
class Parameter:
    name: str
    kind: str
    has_default: bool = False


@dataclass(frozen=True)
class Signature:
    parameters: tuple[Parameter, ...]

    def binding_error(self, positional: int, keywords: tuple[str, ...]) -> str | None:
        """Check Python argument binding without evaluating any source code."""
        sentinel = object()
        signature = inspect.Signature(
            inspect.Parameter(
                p.name,
                getattr(inspect.Parameter, p.kind),
                default=sentinel if p.has_default else inspect.Parameter.empty,
            )
            for p in self.parameters
        )
        if len(set(keywords)) != len(keywords):
            return "duplicate keyword argument"
        try:
            signature.bind(*([sentinel] * positional), **dict.fromkeys(keywords, sentinel))
        except TypeError as exc:
            return str(exc)
        return None


@dataclass(frozen=True)
class Symbol:
    id: str
    module: str
    name: str
    location: Location
    signature: Signature
    fingerprint: str
    safe_binding: bool
    kind: str = "FUNCTION"
    owner_class: str | None = None
    method_kind: str = "FUNCTION"


@dataclass(frozen=True)
class ClassInfo:
    id: str
    bases: tuple[tuple[str, ...], ...]
    bound_names: tuple[str, ...]
    instance_writes: tuple[str, ...]
    safe_lookup: bool


@dataclass(frozen=True)
class ImportBinding:
    owner: str
    alias: str
    target_module: str
    target_name: str | None
    location: Location
    safe_binding: bool
    prefix: tuple[str, ...] = ()


@dataclass(frozen=True)
class CallSite:
    caller: str
    module: str
    parts: tuple[str, ...]
    location: Location
    positional: int
    keywords: tuple[str, ...]
    expanded: bool
    shadowed: bool
    receiver_type: tuple[str, ...] = ()
    receiver_self: bool = False


@dataclass(frozen=True)
class Diagnostic:
    location: Location
    reason: str
    subject: str


@dataclass(frozen=True)
class Module:
    name: str
    path: str
    fingerprint: str
    location: Location
    symbols: tuple[Symbol, ...]
    imports: tuple[ImportBinding, ...]
    calls: tuple[CallSite, ...]
    diagnostics: tuple[Diagnostic, ...]
    bound_names: tuple[str, ...]
    dynamic_bindings: bool
    possible_attribute_writes: tuple[str, ...] = ()
    classes: tuple[ClassInfo, ...] = ()


@dataclass(frozen=True)
class Snapshot:
    digest: str
    modules: tuple[Module, ...]
    diagnostics: tuple[Diagnostic, ...] = ()


@dataclass(frozen=True)
class Edge:
    source: str
    target: str
    kind: str
    location: Location


@dataclass(frozen=True)
class ResolvedCall:
    call: CallSite
    target: Symbol
    implicit_args: int = 0
    certain: bool = True
    receiver_class: str | None = None


@dataclass(frozen=True)
class MissingCall:
    call: CallSite
    anchor: str
    name: str


@dataclass(frozen=True)
class ResolvedImport:
    binding: ImportBinding
    target: str


@dataclass(frozen=True)
class Resolution:
    edges: tuple[Edge, ...]
    calls: tuple[ResolvedCall, ...]
    imports: tuple[ResolvedImport, ...]
    diagnostics: tuple[Diagnostic, ...]
    missing_calls: tuple[MissingCall, ...] = ()


@dataclass(frozen=True)
class Change:
    symbol: str
    kind: str
    signature_changed: bool
    before: Symbol | None
    after: Symbol | None


@dataclass(frozen=True)
class Finding:
    rule: str
    status: Status
    severity: str
    subject: str
    message: str
    base_evidence: tuple[Location, ...] = ()
    head_evidence: tuple[Location, ...] = ()
    path: tuple[Edge, ...] = ()
