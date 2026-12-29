"""AST types for Layer 2 (relational Datalog constraint language)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

ColType = Literal["text", "integer", "real", "boolean"]
CompOp = Literal["=", "!=", "<", "<=", ">", ">="]
Severity = Literal["error", "warning"]


@dataclass(frozen=True, slots=True)
class Var:
    """A logic variable or wildcard (`_`) in a Datalog rule."""

    name: str

    @property
    def is_wildcard(self) -> bool:
        """Return True if this variable is the anonymous wildcard `_`."""
        return self.name == "_"

    def __str__(self) -> str:
        return self.name


@dataclass(frozen=True, slots=True)
class Const:
    """A typed literal constant in a Datalog rule."""

    value: str | int | float | bool

    def inferred_type(self) -> ColType:
        """Return the Datalog column type corresponding to this literal value."""
        if isinstance(self.value, bool):
            return "boolean"
        if isinstance(self.value, int):
            return "integer"
        if isinstance(self.value, float):
            return "real"
        return "text"

    def __str__(self) -> str:
        if isinstance(self.value, bool):
            return "true" if self.value else "false"
        if isinstance(self.value, str):
            escaped = self.value.replace("\\", "\\\\").replace('"', '\\"')
            return f'"{escaped}"'
        return str(self.value)


Term = Var | Const


@dataclass(frozen=True, slots=True)
class Atom:
    """A positive or stratified-negated relational predicate call."""

    predicate: str
    args: tuple[Term, ...]
    negated: bool = False
    line: int = 0

    @property
    def arity(self) -> int:
        """Return the number of arguments of this predicate atom."""
        return len(self.args)

    def __str__(self) -> str:
        prefix = "!" if self.negated else ""
        arg_str = ", ".join(str(a) for a in self.args)
        return f"{prefix}{self.predicate}({arg_str})"


@dataclass(frozen=True, slots=True)
class Comparison:
    """A binary comparison literal (`=`, `!=`, `<`, `<=`, `>`, `>=`)."""

    op: CompOp
    left: Term
    right: Term
    line: int = 0

    def __str__(self) -> str:
        return f"{self.left} {self.op} {self.right}"


@dataclass(frozen=True, slots=True)
class InSet:
    """A finite-set membership literal (`X in {...}` or `X not in {...}`)."""

    term: Term
    values: tuple[Const, ...]
    negated: bool = False
    line: int = 0

    def __str__(self) -> str:
        op = "not in" if self.negated else "in"
        vals = ", ".join(str(v) for v in self.values)
        return f"{self.term} {op} {{{vals}}}"


BodyLiteral = Atom | Comparison | InSet


@dataclass(frozen=True, slots=True)
class RuleMeta:
    """Structured metadata annotations attached to a violation rule."""

    severity: Severity = "error"
    message: str = ""
    kind: str | None = None


@dataclass(frozen=True, slots=True)
class Rule:
    """A single Datalog Horn clause (`head :- body.`)."""

    head: Atom
    body: tuple[BodyLiteral, ...]
    meta: RuleMeta | None = None
    line: int = 0

    @property
    def is_violation(self) -> bool:
        """Return True if this rule defines an `err_*` or `warn_*` violation predicate."""
        return self.head.predicate.startswith(("err_", "warn_"))

    def __str__(self) -> str:
        if not self.body:
            return f"{self.head}."
        body_str = ", ".join(str(lit) for lit in self.body)
        return f"{self.head} :- {body_str}."


@dataclass(frozen=True, slots=True)
class RuleProgram:
    """A parsed collection of Layer 2 Datalog rules."""

    rules: tuple[Rule, ...]
    source: str | None = None

    def head_predicates(self) -> set[str]:
        """Return the set of derived (IDB) predicate names defined by this program."""
        return {rule.head.predicate for rule in self.rules}

    def referenced_predicates(self) -> set[str]:
        """Return all predicate names referenced in rule bodies."""
        preds: set[str] = set()
        for rule in self.rules:
            for lit in rule.body:
                if isinstance(lit, Atom):
                    preds.add(lit.predicate)
        return preds

    def base_predicates(self) -> set[str]:
        """Return referenced EDB predicate names not defined as rule heads."""
        return self.referenced_predicates() - self.head_predicates()

    def violation_predicates(self) -> list[str]:
        """Return sorted unique `err_*` and `warn_*` predicate names defined in this program."""
        return sorted(p for p in self.head_predicates() if p.startswith(("err_", "warn_")))

    def rules_for(self, predicate: str) -> tuple[Rule, ...]:
        """Return all rules defining ``predicate`` in declaration order."""
        return tuple(r for r in self.rules if r.head.predicate == predicate)

    def meta_for(self, predicate: str) -> RuleMeta | None:
        """Return the first declared metadata header for ``predicate``, or None."""
        for rule in self.rules:
            if rule.head.predicate == predicate and rule.meta is not None:
                return rule.meta
        return None
