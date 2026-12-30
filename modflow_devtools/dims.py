"""Evaluate and invert MODFLOW 6 specification dimension and shape expressions."""

from __future__ import annotations

import ast
import re
from collections.abc import Callable, Mapping
from typing import Any

_LOCAL_LOOKUP_RE = re.compile(r"^(\w+)\.(\w+)\((\w+)\)$")
_BOUND_RE = re.compile(r"^[<>]=?")


class _DimExprs:
    def __init__(self, dims: Mapping[str, str] | None, lookup: Callable[[str], Any] | None):
        self.dims = dims or {}
        self.lookup = lookup or (lambda _: None)

    def parse(self, expr: str) -> ast.expr:
        if _BOUND_RE.match(expr):
            raise ValueError(f"{expr!r} is bounded; split off the bound with split_bound")
        try:
            return ast.parse(expr, mode="eval").body
        except SyntaxError as e:
            raise ValueError(f"invalid expression {expr!r}: {e}") from e

    def dim(self, name: str, seen: frozenset[str]) -> tuple[str, ast.expr] | None:
        expr = self.dims.get(name, name)
        if expr == name:
            return None
        if name in seen:
            raise ValueError(f"cycle in dims at {name!r}")
        return expr, self.parse(expr)

    def path(self, node: ast.expr, expr: str) -> str:
        if isinstance(node, ast.Name):
            return node.id
        if isinstance(node, ast.Attribute):
            return f"{self.path(node.value, expr)}.{node.attr}"
        raise ValueError(f"unsupported argument in {expr!r}: {ast.unparse(node)!r}")

    def evaluate(self, node: ast.expr, seen: frozenset[str], expr: str) -> int | None:
        if isinstance(node, ast.Constant) and type(node.value) is int:
            return node.value
        if isinstance(node, ast.Name):
            if (d := self.dim(node.id, seen)) is None:
                v = self.lookup(node.id)
                return None if v is None else int(v)
            return self.evaluate(d[1], seen | {node.id}, d[0])
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            v = self.evaluate(node.operand, seen, expr)
            return None if v is None else -v
        if isinstance(node, ast.BinOp) and isinstance(
            node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv)
        ):
            a, b = self.evaluate(node.left, seen, expr), self.evaluate(node.right, seen, expr)
            if a is None or b is None:
                return None
            if isinstance(node.op, ast.Add):
                return a + b
            if isinstance(node.op, ast.Sub):
                return a - b
            if isinstance(node.op, ast.Mult):
                return a * b
            if isinstance(node.op, ast.Div) and a % b:
                raise ValueError(f"{a} / {b} is not an integer in {expr!r}")
            return a // b
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in ("len", "sum")
            and len(node.args) == 1
            and not node.keywords
        ):
            v = self.lookup(self.path(node.args[0], expr))
            if v is None:
                return None
            return len(v) if node.func.id == "len" else int(sum(v))
        raise ValueError(f"unsupported expression in {expr!r}: {ast.unparse(node)!r}")

    def solve(
        self, node: ast.expr, value: int, seen: frozenset[str], expr: str
    ) -> tuple[str, int] | None:
        if isinstance(node, ast.Name):
            if (d := self.dim(node.id, seen)) is None:
                return (node.id, value) if self.lookup(node.id) is None else None
            return self.solve(d[1], value, seen | {node.id}, d[0])
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            return self.solve(node.operand, -value, seen, expr)
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub)):
            a, b = self.evaluate(node.left, seen, expr), self.evaluate(node.right, seen, expr)
            add = isinstance(node.op, ast.Add)
            if a is None and b is not None:
                return self.solve(node.left, value - b if add else value + b, seen, expr)
            if b is None and a is not None:
                return self.solve(node.right, value - a if add else a - value, seen, expr)
        return None


def split_bound(element: str) -> tuple[str | None, str]:
    """Split a shape element into its bound operator and the bounded expression."""
    if m := _BOUND_RE.match(element):
        return m.group(), element[m.end() :].strip()
    return None, element


def dim_value(
    expr: str,
    dims: Mapping[str, str] | None = None,
    lookup: Callable[[str], Any] | None = None,
    select: Callable[[str, Any], Any] | None = None,
) -> int | None:
    """Evaluate a dimension or shape expression over input field values."""
    exprs = _DimExprs(dims, lookup)
    if m := _LOCAL_LOOKUP_RE.fullmatch(expr):
        block_name, col_name, fk_field_name = m.groups()
        if select is None:
            raise ValueError(f"{expr!r} is a row-level lookup, which needs select")
        key = exprs.lookup(fk_field_name)
        if key is None:
            return None
        v = select(f"{block_name}.{col_name}", key)
        return None if v is None else int(v)
    return exprs.evaluate(exprs.parse(expr), frozenset(), expr)


def dim_input(
    expr: str,
    dims: Mapping[str, str] | None = None,
    lookup: Callable[[str], Any] | None = None,
    *,
    length: int,
) -> tuple[str, int] | None:
    """Solve for the single unset input dimension in ``expr`` that yields ``length``."""
    if _LOCAL_LOOKUP_RE.fullmatch(expr):
        return None
    exprs = _DimExprs(dims, lookup)
    return exprs.solve(exprs.parse(expr), length, frozenset(), expr)


__all__ = [
    "dim_input",
    "dim_value",
    "split_bound",
]
