"""Static type-checking, safety, and stratification validator for Layer 2 Datalog rules."""

from __future__ import annotations

import string
from dataclasses import dataclass

from modflow_devtools.spec.logical.validate import ValidationIssue
from modflow_devtools.spec.rules.ast import (
    Atom,
    ColType,
    Comparison,
    Const,
    InSet,
    Rule,
    RuleProgram,
    Term,
    Var,
)
from modflow_devtools.spec.rules.catalog import ColumnSchema, PredicateSchema, RuleSchema

_NUMERIC_TYPES: frozenset[ColType] = frozenset({"integer", "real"})
_FORMATTER = string.Formatter()


@dataclass(frozen=True, slots=True)
class RuleAnalysis:
    """Result of statically validating and analyzing a Layer 2 ``RuleProgram``."""

    issues: list[ValidationIssue]
    idb_schemas: dict[str, PredicateSchema]
    evaluation_order: tuple[str, ...]
    recursive_predicates: frozenset[str]


def _types_compatible(t1: ColType, t2: ColType) -> bool:
    if t1 == t2:
        return True
    return t1 in _NUMERIC_TYPES and t2 in _NUMERIC_TYPES


def _unify_types(t1: ColType, t2: ColType) -> ColType | None:
    if t1 == t2:
        return t1
    if t1 in _NUMERIC_TYPES and t2 in _NUMERIC_TYPES:
        return "real"
    return None


def _rule_location(rule: Rule, source: str | None) -> str:
    prefix = f"{source}:" if source else "line "
    return f"{prefix}{rule.line} ({rule.head.predicate})"


def _find_sccs(
    nodes: list[str],
    edges: dict[str, set[str]],
) -> list[list[str]]:
    """Return strongly connected components in reverse topological order (Tarjan's algorithm)."""
    index_counter = 0
    stack: list[str] = []
    on_stack: set[str] = set()
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    sccs: list[list[str]] = []

    def strongconnect(node: str) -> None:
        nonlocal index_counter
        indices[node] = index_counter
        lowlink[node] = index_counter
        index_counter += 1
        stack.append(node)
        on_stack.add(node)

        for dep in sorted(edges.get(node, ())):
            if dep not in indices:
                strongconnect(dep)
                lowlink[node] = min(lowlink[node], lowlink[dep])
            elif dep in on_stack:
                lowlink[node] = min(lowlink[node], indices[dep])

        if lowlink[node] == indices[node]:
            comp: list[str] = []
            while True:
                w = stack.pop()
                on_stack.remove(w)
                comp.append(w)
                if w == node:
                    break
            sccs.append(comp)

    for node in sorted(nodes):
        if node not in indices:
            strongconnect(node)

    return sccs


def _extract_placeholders(template: str) -> list[str]:
    fields: list[str] = []
    for _, field_name, _, _ in _FORMATTER.parse(template):
        if field_name is not None:
            fields.append(field_name)
    return fields


def _head_column_names(rule: Rule) -> tuple[str, ...]:
    used: set[str] = set()
    names: list[str] = []
    for idx, arg in enumerate(rule.head.args):
        if isinstance(arg, Var) and not arg.is_wildcard and arg.name not in used:
            names.append(arg.name)
            used.add(arg.name)
        else:
            candidate = f"col{idx}"
            while candidate in used:
                candidate = f"{candidate}_"
            names.append(candidate)
            used.add(candidate)
    return tuple(names)


def analyze_rules(program: RuleProgram, schema: RuleSchema) -> RuleAnalysis:
    """Validate and type-check ``program`` against ``schema`` (Invariant #6).

    Checks:
    1. EDB/IDB separation and predicate resolution.
    2. Exact arity matching for all EDB and IDB predicates.
    3. Range-restriction (safety) and wildcard placement.
    4. Stratified negation (no dependency cycles through `!pred`) and linear recursion.
    5. Static column type-checking across joins, constants, comparisons, and set literals.
    6. Violation metadata completeness (`@message` placeholders match head columns).
    """
    issues: list[ValidationIssue] = []
    edb = schema.predicates

    def add_issue(check: str, subject: str, message: str) -> None:
        issues.append(ValidationIssue(check=check, subject=subject, message=message))

    # 1. Collect IDB predicates and check EDB/IDB separation + head arity consistency
    idb_rules: dict[str, list[Rule]] = {}
    idb_arity: dict[str, int] = {}
    for rule in program.rules:
        pred = rule.head.predicate
        loc = _rule_location(rule, program.source)
        if pred in edb:
            add_issue(
                "rules.edb_redef",
                loc,
                f"rule head {pred!r} cannot redefine base EDB predicate",
            )
            continue
        idb_rules.setdefault(pred, []).append(rule)
        if pred not in idb_arity:
            idb_arity[pred] = rule.head.arity
        elif idb_arity[pred] != rule.head.arity:
            add_issue(
                "rules.arity",
                loc,
                f"inconsistent head arity for {pred!r}: got {rule.head.arity}, "
                f"expected {idb_arity[pred]}",
            )

    # 2. Check wildcards, predicate resolution, body arity, and range-restriction (safety)
    for rule in program.rules:
        loc = _rule_location(rule, program.source)

        for arg in rule.head.args:
            if isinstance(arg, Var) and arg.is_wildcard:
                add_issue("rules.wildcard", loc, "wildcard '_' is not allowed in a rule head")

        # Predicate resolution and arity in body
        for lit in rule.body:
            if isinstance(lit, Atom):
                p = lit.predicate
                if p in edb:
                    expected_arity = edb[p].arity
                elif p in idb_arity:
                    expected_arity = idb_arity[p]
                else:
                    add_issue(
                        "rules.unknown_predicate",
                        loc,
                        f"unknown predicate {p!r} in rule body",
                    )
                    continue
                if lit.arity != expected_arity:
                    add_issue(
                        "rules.arity",
                        loc,
                        f"predicate {p!r} expects {expected_arity} argument(s), got {lit.arity}",
                    )
            elif isinstance(lit, Comparison):
                for side in (lit.left, lit.right):
                    if isinstance(side, Var) and side.is_wildcard:
                        add_issue(
                            "rules.wildcard",
                            loc,
                            "wildcard '_' is not allowed in comparisons",
                        )
            elif isinstance(lit, InSet):
                if isinstance(lit.term, Var) and lit.term.is_wildcard:
                    add_issue(
                        "rules.wildcard",
                        loc,
                        "wildcard '_' is not allowed in set membership",
                    )

        # Safety / range-restriction
        bound_vars: set[str] = set()
        for lit in rule.body:
            if isinstance(lit, Atom) and not lit.negated:
                for arg in lit.args:
                    if isinstance(arg, Var) and not arg.is_wildcard:
                        bound_vars.add(arg.name)
            elif isinstance(lit, InSet) and not lit.negated and isinstance(lit.term, Var):
                if not lit.term.is_wildcard:
                    bound_vars.add(lit.term.name)

        changed = True
        while changed:
            changed = False
            for lit in rule.body:
                if isinstance(lit, Comparison) and lit.op == "=":
                    l_term, r_term = lit.left, lit.right
                    l_bound = isinstance(l_term, Const) or (
                        isinstance(l_term, Var) and l_term.name in bound_vars
                    )
                    r_bound = isinstance(r_term, Const) or (
                        isinstance(r_term, Var) and r_term.name in bound_vars
                    )
                    if l_bound and isinstance(r_term, Var) and not r_term.is_wildcard:
                        if r_term.name not in bound_vars:
                            bound_vars.add(r_term.name)
                            changed = True
                    if r_bound and isinstance(l_term, Var) and not l_term.is_wildcard:
                        if l_term.name not in bound_vars:
                            bound_vars.add(l_term.name)
                            changed = True

        for arg in rule.head.args:
            if isinstance(arg, Var) and not arg.is_wildcard and arg.name not in bound_vars:
                add_issue(
                    "rules.safety",
                    loc,
                    f"unsafe rule: head variable {arg.name!r} is not bound by any positive literal",
                )

        for lit in rule.body:
            if isinstance(lit, Atom) and lit.negated:
                for arg in lit.args:
                    if isinstance(arg, Var) and not arg.is_wildcard and arg.name not in bound_vars:
                        add_issue(
                            "rules.safety",
                            loc,
                            f"unsafe negation: variable {arg.name!r} in '!{lit.predicate}' "
                            "is not bound by any positive literal",
                        )
            elif isinstance(lit, Comparison):
                for side in (lit.left, lit.right):
                    if (
                        isinstance(side, Var)
                        and not side.is_wildcard
                        and side.name not in bound_vars
                    ):
                        add_issue(
                            "rules.safety",
                            loc,
                            f"unsafe comparison: variable {side.name!r} is not bound by any "
                            "positive literal",
                        )
            elif isinstance(lit, InSet):
                if (
                    isinstance(lit.term, Var)
                    and not lit.term.is_wildcard
                    and lit.term.name not in bound_vars
                ):
                    add_issue(
                        "rules.safety",
                        loc,
                        f"unsafe set check: variable {lit.term.name!r} is not bound by any "
                        "positive literal",
                    )

    # 3. Dependency graph, stratification, and linear recursion check
    dep_edges: dict[str, set[str]] = {p: set() for p in idb_rules}
    neg_edges: set[tuple[str, str]] = set()
    for pred, rules in idb_rules.items():
        for rule in rules:
            for lit in rule.body:
                if isinstance(lit, Atom) and lit.predicate in idb_rules:
                    dep_edges[pred].add(lit.predicate)
                    if lit.negated:
                        neg_edges.add((pred, lit.predicate))

    sccs = _find_sccs(list(idb_rules), dep_edges)
    evaluation_order: list[str] = []
    recursive_preds: set[str] = set()

    for comp in sccs:
        is_recursive = len(comp) > 1 or any(p in dep_edges[p] for p in comp)

        # Stratified negation check: no negative edge inside an SCC
        for src in comp:
            for dst in comp:
                if (src, dst) in neg_edges:
                    add_issue(
                        "rules.stratification",
                        src,
                        f"unstratifiable negation cycle involving {src!r} and {dst!r}",
                    )

        if is_recursive:
            if len(comp) > 1:
                cycle_str = ", ".join(sorted(comp))
                add_issue(
                    "rules.recursion",
                    sorted(comp)[0],
                    f"mutual recursion across [{cycle_str}] is not supported; "
                    "only single-predicate linear recursion is allowed",
                )
            else:
                pred = comp[0]
                recursive_preds.add(pred)
                base_count = 0
                for rule in idb_rules[pred]:
                    rec_atoms = [
                        lit for lit in rule.body if isinstance(lit, Atom) and lit.predicate == pred
                    ]
                    if not rec_atoms:
                        base_count += 1
                    elif len(rec_atoms) > 1:
                        add_issue(
                            "rules.recursion",
                            _rule_location(rule, program.source),
                            f"non-linear recursion in {pred!r}: at most one recursive "
                            "reference per rule is allowed",
                        )
                if base_count == 0:
                    add_issue(
                        "rules.recursion",
                        pred,
                        f"recursive predicate {pred!r} has no non-recursive base rule",
                    )

        evaluation_order.extend(sorted(comp))

    # 4. Type inference and static type-checking in stratum order
    known_schemas: dict[str, PredicateSchema] = dict(edb)
    idb_schemas: dict[str, PredicateSchema] = {}

    for pred in evaluation_order:
        rules = idb_rules[pred]
        inferred_cols: list[ColType | None] = [None] * idb_arity[pred]

        # For recursive predicates, infer base rules first so recursive calls have column types
        ordered_rules = (
            sorted(
                rules,
                key=lambda r: any(
                    isinstance(lit, Atom) and lit.predicate == pred for lit in r.body
                ),
            )
            if pred in recursive_preds
            else rules
        )

        for rule in ordered_rules:
            loc = _rule_location(rule, program.source)
            var_types: dict[str, ColType] = {}

            def bind_term_type(
                term: Term,
                expected: ColType,
                context: str,
                _loc: str = loc,
                _var_types: dict[str, ColType] = var_types,
            ) -> None:
                if isinstance(term, Const):
                    actual = term.inferred_type()
                    if not _types_compatible(actual, expected):
                        add_issue(
                            "rules.type",
                            _loc,
                            f"type mismatch in {context}: constant {term} ({actual}) "
                            f"is incompatible with expected type {expected!r}",
                        )
                elif not term.is_wildcard:
                    prev = _var_types.get(term.name)
                    if prev is None:
                        _var_types[term.name] = expected
                    else:
                        unified = _unify_types(prev, expected)
                        if unified is None:
                            add_issue(
                                "rules.type",
                                _loc,
                                f"type mismatch on variable {term.name!r} in {context}: "
                                f"{prev!r} vs {expected!r}",
                            )
                        else:
                            _var_types[term.name] = unified

            # Pass 1: positive atoms (excluding self-recursive calls until base types known)
            for lit in rule.body:
                if isinstance(lit, Atom) and not lit.negated:
                    target_schema = known_schemas.get(lit.predicate)
                    if target_schema is None:
                        if lit.predicate == pred and all(t is not None for t in inferred_cols):
                            for idx, arg in enumerate(lit.args):
                                col_t = inferred_cols[idx]
                                if col_t is not None:
                                    bind_term_type(arg, col_t, f"{lit.predicate}[{idx}]")
                        continue
                    if lit.arity != target_schema.arity:
                        continue
                    for idx, (arg, col) in enumerate(zip(lit.args, target_schema.columns)):
                        bind_term_type(arg, col.col_type, f"{lit.predicate}.{col.name}")

            # Pass 2: equality and InSet literals (may bind variables from constants)
            for lit in rule.body:
                if isinstance(lit, InSet):
                    set_type: ColType | None = None
                    for val in lit.values:
                        val_t = val.inferred_type()
                        if set_type is None:
                            set_type = val_t
                        else:
                            unified = _unify_types(set_type, val_t)
                            if unified is None:
                                add_issue(
                                    "rules.type",
                                    loc,
                                    f"heterogeneous set literal types: {set_type!r} vs {val_t!r}",
                                )
                            else:
                                set_type = unified
                    if set_type is not None:
                        bind_term_type(lit.term, set_type, f"set membership ({lit})")
                elif isinstance(lit, Comparison) and lit.op == "=":
                    l_t = (
                        lit.left.inferred_type()
                        if isinstance(lit.left, Const)
                        else var_types.get(lit.left.name)
                    )
                    r_t = (
                        lit.right.inferred_type()
                        if isinstance(lit.right, Const)
                        else var_types.get(lit.right.name)
                    )
                    if l_t is not None and r_t is None:
                        bind_term_type(lit.right, l_t, f"comparison ({lit})")
                    elif r_t is not None and l_t is None:
                        bind_term_type(lit.left, r_t, f"comparison ({lit})")
                    elif l_t is not None and r_t is not None and not _types_compatible(l_t, r_t):
                        add_issue(
                            "rules.type",
                            loc,
                            f"type mismatch in comparison ({lit}): {l_t!r} vs {r_t!r}",
                        )

            # Pass 3: other comparisons and negated atoms
            for lit in rule.body:
                if isinstance(lit, Comparison) and lit.op != "=":
                    l_t = (
                        lit.left.inferred_type()
                        if isinstance(lit.left, Const)
                        else var_types.get(lit.left.name)
                    )
                    r_t = (
                        lit.right.inferred_type()
                        if isinstance(lit.right, Const)
                        else var_types.get(lit.right.name)
                    )
                    if lit.op in ("<", "<=", ">", ">="):
                        if l_t is not None and l_t not in _NUMERIC_TYPES:
                            add_issue(
                                "rules.type",
                                loc,
                                f"ordering comparison ({lit}) requires numeric operand, "
                                f"got {l_t!r}",
                            )
                        if r_t is not None and r_t not in _NUMERIC_TYPES:
                            add_issue(
                                "rules.type",
                                loc,
                                f"ordering comparison ({lit}) requires numeric operand, "
                                f"got {r_t!r}",
                            )
                    if l_t is not None and r_t is not None and not _types_compatible(l_t, r_t):
                        add_issue(
                            "rules.type",
                            loc,
                            f"type mismatch in comparison ({lit}): {l_t!r} vs {r_t!r}",
                        )
                elif isinstance(lit, Atom) and lit.negated:
                    target_schema = known_schemas.get(lit.predicate)
                    if target_schema is None or lit.arity != target_schema.arity:
                        continue
                    for arg, col in zip(lit.args, target_schema.columns):
                        if isinstance(arg, Const):
                            actual = arg.inferred_type()
                            if not _types_compatible(actual, col.col_type):
                                add_issue(
                                    "rules.type",
                                    loc,
                                    f"type mismatch in '!{lit.predicate}.{col.name}': "
                                    f"{actual!r} vs {col.col_type!r}",
                                )
                        elif not arg.is_wildcard:
                            var_t = var_types.get(arg.name)
                            if var_t is not None and not _types_compatible(var_t, col.col_type):
                                add_issue(
                                    "rules.type",
                                    loc,
                                    f"type mismatch in '!{lit.predicate}.{col.name}': "
                                    f"variable {arg.name!r} has type {var_t!r}, "
                                    f"expected {col.col_type!r}",
                                )

            # Infer head column types
            if rule.head.arity == len(inferred_cols):
                for idx, arg in enumerate(rule.head.args):
                    ht: ColType | None = (
                        arg.inferred_type() if isinstance(arg, Const) else var_types.get(arg.name)
                    )
                    if ht is None:
                        continue
                    prev_ht = inferred_cols[idx]
                    if prev_ht is None:
                        inferred_cols[idx] = ht
                    else:
                        unified = _unify_types(prev_ht, ht)
                        if unified is None:
                            add_issue(
                                "rules.type",
                                loc,
                                f"inconsistent head column {idx} type for {pred!r}: "
                                f"{prev_ht!r} vs {ht!r}",
                            )
                        else:
                            inferred_cols[idx] = unified

        col_names = _head_column_names(rules[0])
        cols = tuple(
            ColumnSchema(
                name=cname,
                col_type=ctype if ctype is not None else "text",
                nocase=(ctype if ctype is not None else "text") == "text",
            )
            for cname, ctype in zip(col_names, inferred_cols)
        )
        pschema = PredicateSchema(name=pred, columns=cols)
        idb_schemas[pred] = pschema
        known_schemas[pred] = pschema

    # 5. Violation metadata checks
    for pred in program.violation_predicates():
        meta = program.meta_for(pred)
        if meta is None or not meta.message:
            add_issue(
                "rules.metadata",
                pred,
                f"violation predicate {pred!r} must declare a non-empty @message header",
            )
            continue
        viol_schema = idb_schemas.get(pred)
        if viol_schema is not None:
            valid_cols = set(viol_schema.column_names)
            for ph in _extract_placeholders(meta.message):
                if ph not in valid_cols:
                    add_issue(
                        "rules.metadata",
                        pred,
                        f"@message placeholder '{{{ph}}}' does not match any head column "
                        f"of {pred!r} ({sorted(valid_cols)})",
                    )

    return RuleAnalysis(
        issues=issues,
        idb_schemas=idb_schemas,
        evaluation_order=tuple(evaluation_order),
        recursive_predicates=frozenset(recursive_preds),
    )


def validate_rules(program: RuleProgram, schema: RuleSchema) -> list[ValidationIssue]:
    """Validate ``program`` against ``schema``, returning all static validation issues."""
    return analyze_rules(program, schema).issues


def check_rules_strict(program: RuleProgram, schema: RuleSchema) -> RuleAnalysis:
    """Validate ``program`` against ``schema`` and raise ``ValueError`` on any issue."""
    analysis = analyze_rules(program, schema)
    if analysis.issues:
        details = "\n".join(f"  - {issue}" for issue in analysis.issues)
        raise ValueError(
            f"Layer 2 rule validation failed with {len(analysis.issues)} issue(s):\n{details}"
        )
    return analysis
