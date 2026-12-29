"""Recursive-descent parser for Datalog constraint rules (``constraints.dl``)."""

from __future__ import annotations

from dataclasses import dataclass
from os import PathLike
from pathlib import Path
from typing import Literal, cast

from modflow_devtools.spec.logical.rules.ast import (
    Atom,
    BodyLiteral,
    Comparison,
    CompOp,
    Const,
    InSet,
    Rule,
    RuleMeta,
    RuleProgram,
    Severity,
    Term,
    Var,
)

_DEFAULT_RULES_PATH = Path(__file__).parent.parent / "constraints.dl"

_TokenKind = Literal[
    "IDENT",
    "STRING",
    "INT",
    "FLOAT",
    "BOOL",
    "AT",
    "NECK",
    "DOT",
    "COMMA",
    "LPAREN",
    "RPAREN",
    "LBRACE",
    "RBRACE",
    "BANG",
    "OP",
    "IN",
    "NOT",
    "EOF",
]


class RuleParseError(ValueError):
    """Raised when a Datalog constraint rule file contains invalid syntax."""

    def __init__(self, message: str, *, line: int, col: int, source: str | None = None) -> None:
        where = f"{source}:{line}:{col}" if source else f"line {line}, col {col}"
        super().__init__(f"{where}: {message}")
        self.line = line
        self.col = col
        self.source = source


@dataclass(frozen=True, slots=True)
class _Token:
    kind: _TokenKind
    text: str
    value: object
    line: int
    col: int


def _tokenize(text: str, source: str | None = None) -> list[_Token]:
    tokens: list[_Token] = []
    n = len(text)
    i = 0
    line = 1
    col = 1

    def err(msg: str, at_line: int = line, at_col: int = col) -> RuleParseError:
        return RuleParseError(msg, line=at_line, col=at_col, source=source)

    while i < n:
        ch = text[i]
        if ch in (" ", "\t", "\r"):
            i += 1
            col += 1
            continue
        if ch == "\n":
            i += 1
            line += 1
            col = 1
            continue
        if ch == "%":
            while i < n and text[i] != "\n":
                i += 1
            continue

        start_line, start_col = line, col

        # Two-character tokens
        two = text[i : i + 2]
        if two == ":-":
            tokens.append(_Token("NECK", ":-", ":-", start_line, start_col))
            i += 2
            col += 2
            continue
        if two in ("!=", "<=", ">="):
            tokens.append(_Token("OP", two, two, start_line, start_col))
            i += 2
            col += 2
            continue

        # Single-character punctuation and operators
        single_map: dict[str, _TokenKind] = {
            ".": "DOT",
            ",": "COMMA",
            "(": "LPAREN",
            ")": "RPAREN",
            "{": "LBRACE",
            "}": "RBRACE",
            "!": "BANG",
            "=": "OP",
            "<": "OP",
            ">": "OP",
            "@": "AT",
        }
        if ch in single_map:
            tokens.append(_Token(single_map[ch], ch, ch, start_line, start_col))
            i += 1
            col += 1
            continue

        # Quoted string literal
        if ch == '"':
            i += 1
            col += 1
            chars: list[str] = []
            while i < n and text[i] != '"':
                c = text[i]
                if c == "\n":
                    raise err("unterminated string literal", start_line, start_col)
                if c == "\\":
                    i += 1
                    col += 1
                    if i >= n:
                        raise err("unterminated escape sequence", start_line, start_col)
                    esc = text[i]
                    if esc == "n":
                        chars.append("\n")
                    elif esc == "t":
                        chars.append("\t")
                    elif esc in ('"', "\\"):
                        chars.append(esc)
                    else:
                        raise err(f"unsupported escape '\\{esc}'", line, col)
                else:
                    chars.append(c)
                i += 1
                col += 1
            if i >= n:
                raise err("unterminated string literal", start_line, start_col)
            i += 1
            col += 1
            val = "".join(chars)
            tokens.append(_Token("STRING", f'"{val}"', val, start_line, start_col))
            continue

        # Numeric literal (int or float, optional leading '-')
        if ch.isdigit() or (ch == "-" and i + 1 < n and text[i + 1].isdigit()):
            j = i + 1 if ch == "-" else i
            while j < n and text[j].isdigit():
                j += 1
            is_float = False
            if j < n and text[j] == "." and j + 1 < n and text[j + 1].isdigit():
                is_float = True
                j += 1
                while j < n and text[j].isdigit():
                    j += 1
            if j < n and text[j] in ("e", "E"):
                is_float = True
                j += 1
                if j < n and text[j] in ("+", "-"):
                    j += 1
                exp_start = j
                while j < n and text[j].isdigit():
                    j += 1
                if j == exp_start:
                    raise err("invalid numeric exponent", start_line, start_col)
            raw = text[i:j]
            tok_kind: _TokenKind = "FLOAT" if is_float else "INT"
            num_val: int | float = float(raw) if is_float else int(raw)
            tokens.append(_Token(tok_kind, raw, num_val, start_line, start_col))
            col += j - i
            i = j
            continue

        # Identifier or keyword
        if ch.isalpha() or ch == "_":
            j = i + 1
            while j < n and (text[j].isalnum() or text[j] == "_"):
                j += 1
            word = text[i:j]
            if word == "true":
                tokens.append(_Token("BOOL", word, True, start_line, start_col))
            elif word == "false":
                tokens.append(_Token("BOOL", word, False, start_line, start_col))
            elif word == "in":
                tokens.append(_Token("IN", word, word, start_line, start_col))
            elif word == "not":
                tokens.append(_Token("NOT", word, word, start_line, start_col))
            else:
                tokens.append(_Token("IDENT", word, word, start_line, start_col))
            col += j - i
            i = j
            continue

        raise err(f"unexpected character {ch!r}", start_line, start_col)

    tokens.append(_Token("EOF", "", None, line, col))
    return tokens


class _Parser:
    def __init__(self, tokens: list[_Token], source: str | None = None) -> None:
        self._tokens = tokens
        self._pos = 0
        self._source = source

    def _cur(self) -> _Token:
        return self._tokens[self._pos]

    def _peek(self, offset: int = 1) -> _Token:
        idx = min(self._pos + offset, len(self._tokens) - 1)
        return self._tokens[idx]

    def _advance(self) -> _Token:
        tok = self._tokens[self._pos]
        if self._pos < len(self._tokens) - 1:
            self._pos += 1
        return tok

    def _expect(self, kind: _TokenKind, context: str = "") -> _Token:
        tok = self._cur()
        if tok.kind != kind:
            extra = f" ({context})" if context else ""
            raise RuleParseError(
                f"expected {kind}, got {tok.kind} ({tok.text!r}){extra}",
                line=tok.line,
                col=tok.col,
                source=self._source,
            )
        return self._advance()

    def parse_program(self) -> RuleProgram:
        rules: list[Rule] = []
        while self._cur().kind != "EOF":
            meta = self._parse_directives()
            rules.append(self._parse_rule(meta))
        return RuleProgram(rules=tuple(rules), source=self._source)

    def _parse_directives(self) -> RuleMeta | None:
        if self._cur().kind != "AT":
            return None
        severity: Severity | None = None
        message: str | None = None
        kind: str | None = None

        while self._cur().kind == "AT":
            at_tok = self._advance()
            name_tok = self._expect("IDENT", "directive name")
            dname = str(name_tok.value)
            if dname == "severity":
                val_tok = self._expect("IDENT", "severity value")
                sval = str(val_tok.value)
                if sval not in ("error", "warning"):
                    raise RuleParseError(
                        f"@severity must be 'error' or 'warning', got {sval!r}",
                        line=val_tok.line,
                        col=val_tok.col,
                        source=self._source,
                    )
                severity = cast(Severity, sval)
            elif dname == "message":
                msg_tok = self._expect("STRING", "message template")
                message = str(msg_tok.value)
            elif dname == "kind":
                kind_tok = self._expect("IDENT", "constraint kind")
                kind = str(kind_tok.value)
            else:
                raise RuleParseError(
                    f"unknown rule directive '@{dname}'",
                    line=at_tok.line,
                    col=at_tok.col,
                    source=self._source,
                )

        return RuleMeta(
            severity=severity if severity is not None else "error",
            message=message if message is not None else "",
            kind=kind,
        )

    def _parse_rule(self, meta: RuleMeta | None) -> Rule:
        head = self._parse_atom(negated=False)
        body: list[BodyLiteral] = []
        if self._cur().kind == "NECK":
            self._advance()
            body.append(self._parse_body_literal())
            while self._cur().kind == "COMMA":
                self._advance()
                body.append(self._parse_body_literal())
        self._expect("DOT", "end of rule")
        return Rule(head=head, body=tuple(body), meta=meta, line=head.line)

    def _parse_body_literal(self) -> BodyLiteral:
        if self._cur().kind == "BANG":
            self._advance()
            return self._parse_atom(negated=True)

        # Predicate atom: IDENT '(' ... ')'
        if self._cur().kind == "IDENT" and self._peek().kind == "LPAREN":
            return self._parse_atom(negated=False)

        # Comparison or set membership: Term (OP Term | [not] in {Const, ...})
        start_line = self._cur().line
        left = self._parse_term()

        if self._cur().kind == "OP":
            op_tok = self._advance()
            right = self._parse_term()
            return Comparison(
                op=cast(CompOp, op_tok.value),
                left=left,
                right=right,
                line=start_line,
            )

        if self._cur().kind == "IN":
            self._advance()
            values = self._parse_const_set()
            return InSet(term=left, values=values, negated=False, line=start_line)

        if self._cur().kind == "NOT":
            self._advance()
            self._expect("IN", "expected 'in' after 'not'")
            values = self._parse_const_set()
            return InSet(term=left, values=values, negated=True, line=start_line)

        tok = self._cur()
        raise RuleParseError(
            f"expected comparison operator or 'in' after term {left}, "
            f"got {tok.kind} ({tok.text!r})",
            line=tok.line,
            col=tok.col,
            source=self._source,
        )

    def _parse_atom(self, *, negated: bool) -> Atom:
        pred_tok = self._expect("IDENT", "predicate name")
        self._expect("LPAREN", "predicate arguments")
        args: list[Term] = []
        if self._cur().kind != "RPAREN":
            args.append(self._parse_term())
            while self._cur().kind == "COMMA":
                self._advance()
                args.append(self._parse_term())
        self._expect("RPAREN", "closing predicate parenthesis")
        if not args:
            raise RuleParseError(
                f"predicate {pred_tok.value!r} must have at least one argument",
                line=pred_tok.line,
                col=pred_tok.col,
                source=self._source,
            )
        return Atom(
            predicate=str(pred_tok.value),
            args=tuple(args),
            negated=negated,
            line=pred_tok.line,
        )

    def _parse_term(self) -> Term:
        tok = self._cur()
        if tok.kind == "IDENT":
            self._advance()
            return Var(str(tok.value))
        if tok.kind in ("STRING", "INT", "FLOAT", "BOOL"):
            self._advance()
            return Const(cast("str | int | float | bool", tok.value))
        raise RuleParseError(
            f"expected variable or literal constant, got {tok.kind} ({tok.text!r})",
            line=tok.line,
            col=tok.col,
            source=self._source,
        )

    def _parse_const_set(self) -> tuple[Const, ...]:
        lbrace = self._expect("LBRACE", "start of set literal")
        values: list[Const] = []
        if self._cur().kind != "RBRACE":
            values.append(self._parse_const())
            while self._cur().kind == "COMMA":
                self._advance()
                if self._cur().kind == "RBRACE":
                    break
                values.append(self._parse_const())
        self._expect("RBRACE", "end of set literal")
        if not values:
            raise RuleParseError(
                "set literal cannot be empty",
                line=lbrace.line,
                col=lbrace.col,
                source=self._source,
            )
        return tuple(values)

    def _parse_const(self) -> Const:
        tok = self._cur()
        if tok.kind in ("STRING", "INT", "FLOAT", "BOOL"):
            self._advance()
            return Const(cast("str | int | float | bool", tok.value))
        raise RuleParseError(
            f"set literal elements must be constants, got {tok.kind} ({tok.text!r})",
            line=tok.line,
            col=tok.col,
            source=self._source,
        )


def parse_rules(text: str, source: str | None = None) -> RuleProgram:
    """Parse Datalog constraint rules from a string."""
    tokens = _tokenize(text, source=source)
    return _Parser(tokens, source=source).parse_program()


def load_rules(path: str | PathLike[str] | None = None) -> RuleProgram:
    """Load Datalog constraint rules from ``path`` (default: packaged ``constraints.dl``)."""
    target = _DEFAULT_RULES_PATH if path is None else Path(path).expanduser().resolve()
    if target.is_dir():
        target = target / "constraints.dl"
    text = target.read_text(encoding="utf-8")
    return parse_rules(text, source=str(target))
