"""adv_layout_conditional: a small, safe expression language for "show this button only when …". No Python eval:
a tokenizer and a recursive-descent parser over a fixed set of variables.

    hour >= 18 and weekday in (5, 6)          new_user or quota_left > 0          not is_admin and surface == "mini"

Variables: hour (0-23, Israel), minute, weekday (0 = Sunday … 6 = Saturday), day (1-31), month, new_user (joined ≤ 7 days),
days_since_join, quota_left, uses, surface ("bot" / "app" / "mini"), is_admin, lang, device ("phone" / "tablet" / "wide").
Operators: == != < <= > >= in, and or not, parentheses; literals: numbers, "strings", true / false, (tuples).
"""
from __future__ import annotations

import re

VARS = ("hour", "minute", "weekday", "day", "month", "new_user", "days_since_join", "quota_left", "uses", "surface",
        "is_admin", "lang", "device")
_TOK = re.compile(r"\s*(?:(\d+(?:\.\d+)?)|(\"[^\"]{0,40}\"|'[^']{0,40}')|(==|!=|<=|>=|<|>|\(|\)|,)|([A-Za-z_][A-Za-z_0-9]*))")
MAX_LEN = 300


class ExprError(ValueError):
    pass


def tokenize(src: str) -> list[tuple[str, object]]:
    if len(src) > MAX_LEN:
        raise ExprError("התנאי ארוך מדי")
    out, i = [], 0
    src = src.strip()
    while i < len(src):
        m = _TOK.match(src, i)
        if not m or m.end() == i:
            raise ExprError(f"תו לא צפוי: {src[i:i + 8]}")
        num, s, op, word = m.groups()
        if num is not None:
            out.append(("num", float(num) if "." in num else int(num)))
        elif s is not None:
            out.append(("str", s[1:-1]))
        elif op is not None:
            out.append(("op", op))
        elif word in ("and", "or", "not", "in"):
            out.append(("op", word))
        elif word in ("true", "false", "True", "False"):
            out.append(("bool", word.lower() == "true"))
        elif word in VARS:
            out.append(("var", word))
        else:
            raise ExprError(f"משתנה לא מוכר: {word}")
        i = m.end()
        while i < len(src) and src[i].isspace():
            i += 1
    return out


class _P:
    def __init__(self, toks):
        self.t, self.i = toks, 0

    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else ("end", None)

    def take(self, kind=None, val=None):
        k, v = self.peek()
        if (kind and k != kind) or (val is not None and v != val):
            raise ExprError("תחביר לא תקין" + (f" (ציפיתי ל-{val})" if val else ""))
        self.i += 1
        return k, v

    def expr(self):
        node = self.and_()
        while self.peek() == ("op", "or"):
            self.take()
            node = ("or", node, self.and_())
        return node

    def and_(self):
        node = self.not_()
        while self.peek() == ("op", "and"):
            self.take()
            node = ("and", node, self.not_())
        return node

    def not_(self):
        if self.peek() == ("op", "not"):
            self.take()
            return ("not", self.not_())
        return self.cmp()

    def cmp(self):
        left = self.atom()
        k, v = self.peek()
        if k == "op" and v in ("==", "!=", "<", "<=", ">", ">=", "in"):
            self.take()
            return (v, left, self.atom())
        return ("truthy", left)

    def atom(self):
        k, v = self.peek()
        if k in ("num", "str", "bool"):
            self.take()
            return ("lit", v)
        if k == "var":
            self.take()
            return ("var", v)
        if (k, v) == ("op", "("):
            self.take()
            first = self.expr()
            if self.peek() == ("op", ","):                 # a tuple of literals
                items = [first[1] if first[0] == "truthy" else first]
                while self.peek() == ("op", ","):
                    self.take()
                    items.append(self.atom())
                self.take("op", ")")
                return ("tuple", items)
            self.take("op", ")")
            return first
        raise ExprError("תחביר לא תקין")


def parse(src: str):
    toks = tokenize(src)
    if not toks:
        raise ExprError("תנאי ריק")
    p = _P(toks)
    tree = p.expr()
    if p.peek()[0] != "end":
        raise ExprError("תחביר לא תקין בסוף התנאי")
    return tree


def _ev(n, ctx):
    op = n[0]
    if op == "lit":
        return n[1]
    if op == "var":
        return ctx.get(n[1])
    if op == "tuple":
        return tuple(_ev(x, ctx) for x in n[1])
    if op == "truthy":
        return bool(_ev(n[1], ctx))
    if op == "not":
        return not _ev(n[1], ctx)
    if op == "and":
        return bool(_ev(n[1], ctx)) and bool(_ev(n[2], ctx))
    if op == "or":
        return bool(_ev(n[1], ctx)) or bool(_ev(n[2], ctx))
    a, b = _ev(n[1], ctx), _ev(n[2], ctx)
    try:
        if op == "==":
            return a == b
        if op == "!=":
            return a != b
        if op == "in":
            return a in (b if isinstance(b, tuple) else (b,))
        if a is None or b is None:
            return False
        return {"<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}[op]
    except TypeError:
        return False


def evaluate(src: str, ctx: dict) -> bool:
    return bool(_ev(parse(src), ctx))


def check(src: str) -> str | None:
    """None = fine, otherwise the problem (in Hebrew)."""
    try:
        parse(src)
        return None
    except ExprError as e:
        return str(e)
