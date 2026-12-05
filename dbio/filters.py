"""Parser filter WHERE sederhana."""
from __future__ import annotations

import re

from .normalize import NUMERIC

TOKEN_RE = re.compile(r"""
    \s*(?:
        (?P<lparen>\() | (?P<rparen>\)) | (?P<comma>,)
      | (?P<op><=|>=|<>|!=|=|<|>)
      | (?P<number>-?\d+(?:\.\d+)?)
      | (?P<string>'(?:[^']|'')*'|"(?:[^"]|"")*")
      | (?P<word>[A-Za-z_][A-Za-z0-9_]*)
    )
""", re.VERBOSE)

class WhereError(Exception):
    pass

def tokenize(expression: str) -> list[tuple[str, str]]:
    tokens, position = [], 0
    while position < len(expression):
        match = TOKEN_RE.match(expression, position)
        if not match:
            if expression[position:].strip() == "":
                break
            raise WhereError(f"karakter tidak dikenal di posisi {position}: {expression[position:position + 12]!r}")
        kind = match.lastgroup
        tokens.append((kind, match.group(kind)))
        position = match.end()
    return tokens

class WhereParser:
    def __init__(self, expression: str, columns: set[str], numeric_columns: set[str]):
        self.tokens = tokenize(expression)
        self.position = 0
        self.columns = columns
        self.numeric = numeric_columns

    def peek(self) -> tuple[str, str] | None:
        return self.tokens[self.position] if self.position < len(self.tokens) else None

    def take(self) -> tuple[str, str]:
        token = self.peek()
        if token is None:
            raise WhereError("ekspresi terpotong")
        self.position += 1
        return token

    def expect_word(self, word: str) -> None:
        token = self.take()
        if token[0] != "word" or token[1].upper() != word:
            raise WhereError(f"diharapkan {word}, ditemukan {token[1]!r}")

    def parse(self):
        node = self.parse_or()
        if self.peek() is not None:
            raise WhereError(f"token berlebih: {self.peek()[1]!r}")
        return node

    def parse_or(self):
        node = self.parse_and()
        while True:
            token = self.peek()
            if token and token[0] == "word" and token[1].upper() == "OR":
                self.take()
                node = ("or", node, self.parse_and())
            else:
                return node

    def parse_and(self):
        node = self.parse_not()
        while True:
            token = self.peek()
            if token and token[0] == "word" and token[1].upper() == "AND":
                self.take()
                node = ("and", node, self.parse_not())
            else:
                return node

    def parse_not(self):
        token = self.peek()
        if token and token[0] == "word" and token[1].upper() == "NOT":
            self.take()
            return ("not", self.parse_not())
        return self.parse_primary()

    def parse_primary(self):
        token = self.peek()
        if token and token[0] == "lparen":
            self.take()
            node = self.parse_or()
            if not self.peek() or self.peek()[0] != "rparen":
                raise WhereError("kurung tutup ')' hilang")
            self.take()
            return node
        return self.parse_comparison()

    def parse_column(self) -> str:
        token = self.take()
        if token[0] != "word":
            raise WhereError(f"diharapkan nama kolom, ditemukan {token[1]!r}")
        column = token[1]
        if column not in self.columns:
            raise WhereError(f"kolom {column!r} tidak ada di tabel")
        return column

    def parse_value(self) -> tuple[str, str]:
        token = self.take()
        if token[0] == "string":
            return "str", token[1][1:-1].replace("''", "'").replace('""', '"')
        if token[0] == "number":
            return "num", token[1]
        raise WhereError(f"nilai tidak valid: {token[1]!r}")

    def parse_comparison(self):
        column = self.parse_column()
        token = self.peek()
        if token is None:
            raise WhereError(f"operator untuk kolom {column!r} tidak ada")

        if token[0] == "op":
            operator = self.take()[1]
            return ("cmp", column, operator, self.parse_value())

        if token[0] == "word":
            keyword = token[1].upper()
            if keyword == "IS":
                self.take()
                negate = False
                if self.peek() and self.peek()[1].upper() == "NOT":
                    self.take()
                    negate = True
                self.expect_word("NULL")
                return ("isnull", column, negate)
            if keyword in ("IN", "NOT"):
                negate = False
                if keyword == "NOT":
                    self.take()
                    self.expect_word("IN")
                    negate = True
                else:
                    self.take()
                if not self.peek() or self.peek()[0] != "lparen":
                    raise WhereError("IN harus diikuti '('")
                self.take()
                values = [self.parse_value()]
                while self.peek() and self.peek()[0] == "comma":
                    self.take()
                    values.append(self.parse_value())
                if not self.peek() or self.peek()[0] != "rparen":
                    raise WhereError("IN harus ditutup ')'")
                self.take()
                return ("in", column, values, negate)
            if keyword == "LIKE":
                self.take()
                return ("like", column, self.parse_value(), False)
            if keyword == "NOT":
                self.take()
                self.expect_word("LIKE")
                return ("like", column, self.parse_value(), True)
        raise WhereError(f"operator tidak dikenal setelah kolom {column!r}")

def like_to_regex(pattern: str) -> re.Pattern:
    regex = "".join(".*" if ch == "%" else "." if ch == "_" else re.escape(ch) for ch in pattern)
    return re.compile("^" + regex + "$", re.IGNORECASE)

def evaluate(node, values: dict[str, str | None], numeric_columns: set[str]) -> bool:
    kind = node[0]
    if kind == "and":
        return evaluate(node[1], values, numeric_columns) and evaluate(node[2], values, numeric_columns)
    if kind == "or":
        return evaluate(node[1], values, numeric_columns) or evaluate(node[2], values, numeric_columns)
    if kind == "not":
        return not evaluate(node[1], values, numeric_columns)
    if kind == "isnull":
        column, negate = node[1], node[2]
        return (values.get(column) is None) != negate
    if kind == "in":
        column, candidates, negate = node[1], node[2], node[3]
        value = values.get(column)
        if value is None:
            return False
        result = any(compare_equal(value, candidate, column in numeric_columns) for candidate in candidates)
        return result != negate
    if kind == "like":
        column, candidate, negate = node[1], node[2], node[3]
        value = values.get(column)
        if value is None:
            return False
        result = bool(like_to_regex(candidate[1]).match(value))
        return result != negate
    if kind == "cmp":
        column, operator, candidate = node[1], node[2], node[3]
        value = values.get(column)
        if value is None:
            return False
        return compare(value, operator, candidate, column in numeric_columns)
    raise WhereError(f"node tidak dikenal: {kind}")

def compare_equal(left: str, candidate: tuple[str, str], numeric: bool) -> bool:
    right = candidate[1]
    if numeric:
        try:
            return float(left) == float(right)
        except ValueError:
            pass
    return left == right

def compare(left: str, operator: str, candidate: tuple[str, str], numeric: bool) -> bool:
    right = candidate[1]
    if numeric:
        try:
            a, b = float(left), float(right)
        except ValueError:
            a = b = None
        if a is not None:
            return {"=": a == b, "!=": a != b, "<>": a != b, ">": a > b,
                    ">=": a >= b, "<": a < b, "<=": a <= b}[operator]
    return {"=": left == right, "!=": left != right, "<>": left != right,
            ">": left > right, ">=": left >= right, "<": left < right,
            "<=": left <= right}[operator]

def build_where(expression: str | None, spec: dict[str, dict[str, str]]):
    if not expression:
        return None
    numeric = {c for c, m in spec.items() if m["kind"] in NUMERIC}
    return WhereParser(expression, set(spec), numeric).parse()
