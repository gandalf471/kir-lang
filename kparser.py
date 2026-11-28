"""kIr. parser: turns the token list into an AST made of nested tuples.

Both engines (interpreter.py and compiler.py) run on this one AST, so the
language means exactly the same thing in both.

Expression nodes
  ("int", v) ("float", v) ("bool", b) ("str", text) ("fstr", parts)
      parts: [("lit", text) | ("expr", node)]  for "Hello {name}"
  ("var", name) ("arr", [items]) ("range", start, end) ("index", base, i)
  ("map", [(key, value)])               {"ada": 36}
  ("rec", [(field, value)])             {name: "Ada", age: 36}
  ("field", base, name)                 p.name
  ("neg", e) ("not", e) ("bin", op, l, r) ("cmp", op, l, r) ("logic", op, l, r)
  ("call", [path], [args]) ("input", prompt)
  ("fallback", l, r)                    l ?? r
  ("pipe", l, fn)                       l |> fn
  ("pmap", l, fn)                       l |>> fn   (parallel map)
  ("filter", l, fn)                     l |? fn

Statement nodes all end with their source line number:
  ("print", e, L) ("assign", name, e, L) ("assign_idx", name, i, e, L)
  ("aug", name, op, e, L) ("fix", name, e, L) ("exprstmt", e, L)
  ("if", cond, body, else_body|None, L) ("while", cond, body, L)
  ("assign_field", name, field, op, e, L)   p.age = e / p.age += e
  ("repeat", count, body, L) ("each", iterable, [var] or [var1, var2], body, L)
  ("match", subject, [(patterns, body)], L)
      patterns: ("wild",) ("int", v) ("float", v) ("str", s) ("range", lo, hi)
  ("parallel", [stmts], L) ("break", L) ("continue", L) ("return", e|None, L)
  ("def", name, params, needs, body, L)   needs: [(cond, source_text)]
"""
from lexer import Lexer, KirError, LBRACE_ESC, RBRACE_ESC

COMPARISONS = ("==", "!=", ">", "<", ">=", "<=")
PATTERN_TOKENS = ("number", "string", "_", "-", "..", ",")


def line_of(stmt):
    return stmt[-1]


def tokens_to_text(tokens):
    out = []
    for typ, val, _ in tokens:
        if typ == "string":
            out.append('"' + val.replace(LBRACE_ESC, "{").replace(RBRACE_ESC, "}") + '"')
        else:
            out.append(str(val))
    text = " ".join(out)
    for a, b in (("( ", "("), (" )", ")"), (" ,", ","), ("[ ", "["), (" ]", "]"), (" . ", ".")):
        text = text.replace(a, b)
    return text


class Parser:
    def __init__(self, tokens):
        self.t = tokens
        self.i = 0

    # ------------------------------------------------------------ helpers
    def peek(self, k=0):
        j = self.i + k
        return self.t[j][0] if j < len(self.t) else None

    def value(self, k=0):
        j = self.i + k
        return self.t[j][1] if j < len(self.t) else None

    def line(self):
        if self.i < len(self.t):
            return self.t[self.i][2]
        return self.t[-1][2] if self.t else 1

    def error(self, msg):
        return KirError(msg, self.line())

    def advance(self):
        if self.i >= len(self.t):
            raise self.error("The file ended too early. Is a '}' or ')' missing?")
        tok = self.t[self.i]
        self.i += 1
        return tok

    def found(self):
        return "the end of the file" if self.peek() is None else f"'{self.value()}'"

    def expect(self, typ, what):
        if self.peek() != typ:
            raise self.error(f"Expected {what}, but found {self.found()}.")
        return self.advance()

    def same_line(self):
        """True when the next token is on the same line as the previous one.
        A '-' or '[' that starts a new line begins a new statement or pattern."""
        return self.i == 0 or self.i >= len(self.t) or self.t[self.i][2] == self.t[self.i - 1][2]

    def skip_dot(self):
        if self.peek() == ".":
            self.i += 1

    # ------------------------------------------------------------ program / blocks
    def parse_program(self):
        stmts = []
        while self.i < len(self.t):
            stmts.append(self.parse_statement())
        return stmts

    def parse_block(self):
        self.expect("{", "'{'")
        stmts = []
        while self.peek() != "}":
            if self.peek() is None:
                raise self.error("A '{' block is never closed. Add the missing '}'.")
            stmts.append(self.parse_statement())
        self.advance()
        return stmts

    # ------------------------------------------------------------ statements
    def parse_statement(self):
        typ = self.peek()
        L = self.line()

        if typ == "print":
            self.advance()
            self.skip_dot()
            return ("print", self.parse_expr(), L)

        if typ == "fix":
            self.advance()
            self.skip_dot()
            name = self.expect("ident", "a constant name after 'fix'")[1]
            self.expect("=", "'='")
            return ("fix", name, self.parse_expr(), L)

        if typ == "def":
            return self.parse_def()

        if typ == "if":
            self.advance()
            self.skip_dot()
            cond = self.parse_expr()
            body = self.parse_block()
            else_body = None
            if self.peek() == "else":
                self.advance()
                self.skip_dot()
                if self.peek() == "if":
                    else_body = [self.parse_statement()]
                else:
                    else_body = self.parse_block()
            return ("if", cond, body, else_body, L)

        if typ == "while":
            self.advance()
            self.skip_dot()
            cond = self.parse_expr()
            return ("while", cond, self.parse_block(), L)

        if typ == "repeat":
            self.advance()
            self.skip_dot()
            count = self.parse_expr()
            return ("repeat", count, self.parse_block(), L)

        if typ == "each":
            self.advance()
            self.skip_dot()
            return self.parse_each_rest(self.parse_expr(), L)

        if typ == "match":
            return self.parse_match()

        if typ == "parallel":
            self.advance()
            self.skip_dot()
            self.expect("{", "'{' after parallel")
            items = []
            while self.peek() != "}":
                if self.peek() is None:
                    raise self.error("A parallel block is never closed. Add the missing '}'.")
                st = self.parse_statement()
                if st[0] not in ("assign", "exprstmt"):
                    raise KirError("Only assignments (x = f(...)) and function calls can go "
                                   "inside parallel { }.", line_of(st))
                items.append(st)
            self.advance()
            return ("parallel", items, L)

        if typ == "break":
            self.advance()
            return ("break", L)

        if typ == "continue":
            self.advance()
            return ("continue", L)

        if typ == "return":
            self.advance()
            if self.peek() is None or self.peek() == "}" or self.line() != L:
                return ("return", None, L)
            return ("return", self.parse_expr(), L)

        # 1..10 -> i { ... }   (a loop over a range written without 'each')
        if typ in ("number", "(") or (typ == "ident" and self.peek(1) == ".."):
            return self.parse_each_rest(self.parse_expr(), L)

        if typ == "ident":
            name = self.value()
            nxt = self.peek(1)
            if nxt == "=":
                self.i += 2
                return ("assign", name, self.parse_expr(), L)
            if nxt == "[":
                save = self.i
                self.i += 2
                index = self.parse_expr()
                self.expect("]", "']'")
                if self.peek() == "=":
                    self.advance()
                    return ("assign_idx", name, index, self.parse_expr(), L)
                self.i = save
            if nxt == "." and self.peek(2) == "ident" and self.peek(3) in ("=", "+=", "-="):
                field = self.value(2)
                op = self.value(3)
                self.i += 4
                return ("assign_field", name, field, op, self.parse_expr(), L)
            if nxt in ("+=", "-="):
                op = self.value(1)
                self.i += 2
                return ("aug", name, op, self.parse_expr(), L)
            if nxt in ("(", ".", "|>", "|>>", "|?", "["):
                return ("exprstmt", self.parse_expr(), L)
            raise self.error(f"'{name}' on its own does nothing. Did you mean '{name} = ...' "
                             f"or '{name}(...)'?")

        raise self.error(f"A statement can't start with {self.found()}.")

    def parse_each_rest(self, iterable, L):
        self.expect("->", "'->' and a loop variable (for example: each. items -> x { ... })")
        names = [self.expect("ident", "a loop variable name after '->'")[1]]
        if self.peek() == ",":
            self.advance()
            names.append(self.expect("ident", "a second loop variable name after ','")[1])
            if names[0] == names[1]:
                raise self.error("The two loop variables need different names.")
        return ("each", iterable, names, self.parse_block(), L)

    def parse_def(self):
        L = self.line()
        self.advance()
        self.skip_dot()
        name = self.expect("ident", "a function name after 'def'")[1]
        params = []
        self.expect("(", "'(' after the function name")
        while self.peek() != ")":
            p = self.expect("ident", "a parameter name")[1]
            if p in params:
                raise self.error(f"Parameter '{p}' appears twice.")
            params.append(p)
            if self.peek() == ",":
                self.advance()
            elif self.peek() != ")":
                raise self.error(f"Expected ',' or ')' in the parameter list, but found {self.found()}.")
        self.advance()
        needs = []
        while self.peek() == "need":
            self.advance()
            self.skip_dot()
            start = self.i
            cond = self.parse_expr()
            needs.append((cond, tokens_to_text(self.t[start:self.i])))
        return ("def", name, params, needs, self.parse_block(), L)

    # ------------------------------------------------------------ match
    def at_arm_start(self):
        j = self.i
        while j < len(self.t) and self.t[j][0] in PATTERN_TOKENS:
            j += 1
        if j == self.i or j >= len(self.t) or self.t[j][0] != "->":
            return False
        # "1..3 -> i { ... }" is a loop statement inside an arm, not a new arm
        if j + 2 < len(self.t) and self.t[j + 1][0] == "ident" and self.t[j + 2][0] == "{":
            return False
        return True

    def parse_literal_number(self):
        neg = False
        if self.peek() == "-":
            self.advance()
            neg = True
        if self.peek() != "number":
            raise self.error(f"Expected a number in the pattern, but found {self.found()}.")
        v = self.advance()[1]
        return -v if neg else v

    def parse_pattern(self):
        typ = self.peek()
        if typ == "_":
            self.advance()
            return ("wild",)
        if typ == "string":
            return ("str", self.advance()[1].replace(LBRACE_ESC, "{").replace(RBRACE_ESC, "}"))
        if typ in ("number", "-"):
            lo = self.parse_literal_number()
            if self.peek() == "..":
                self.advance()
                hi = self.parse_literal_number()
                if isinstance(lo, float) or isinstance(hi, float):
                    raise self.error("Range patterns must use whole numbers.")
                return ("range", lo, hi)
            return ("float", lo) if isinstance(lo, float) else ("int", lo)
        raise self.error("A match pattern must be a number, a range (1..5), a string or _.")

    def parse_match(self):
        L = self.line()
        self.advance()
        self.skip_dot()
        subject = self.parse_expr()
        self.expect("{", "'{' after the match value")
        arms = []
        while self.peek() != "}":
            if self.peek() is None:
                raise self.error("A match block is never closed. Add the missing '}'.")
            patterns = [self.parse_pattern()]
            while self.peek() == ",":
                self.advance()
                patterns.append(self.parse_pattern())
            self.expect("->", "'->' after the pattern")
            if self.peek() == "{":
                body = self.parse_block()
            else:
                body = []
                while self.peek() != "}" and not self.at_arm_start():
                    if self.peek() is None:
                        raise self.error("A match block is never closed. Add the missing '}'.")
                    body.append(self.parse_statement())
            arms.append((patterns, body))
        self.advance()
        return ("match", subject, arms, L)

    # ------------------------------------------------------------ expressions
    # precedence (low -> high): or/oft, and, not, comparison, ??, pipes/range, + -, * / %, **, unary
    def parse_expr(self):
        node = self.parse_and()
        while self.peek() in ("or", "oft"):
            op = self.advance()[1]
            node = ("logic", op, node, self.parse_and())
        return node

    def parse_and(self):
        node = self.parse_not()
        while self.peek() == "and":
            self.advance()
            node = ("logic", "and", node, self.parse_not())
        return node

    def parse_not(self):
        if self.peek() == "not":
            self.advance()
            return ("not", self.parse_not())
        return self.parse_cmp()

    def parse_cmp(self):
        left = self.parse_fallback()
        if self.peek() in COMPARISONS:
            op = self.advance()[1]
            right = self.parse_fallback()
            if self.peek() in COMPARISONS:
                raise self.error("Chained comparisons like 'a < b < c' are not allowed. "
                                 "Write 'a < b and b < c'.")
            return ("cmp", op, left, right)
        return left

    def parse_fallback(self):
        node = self.parse_pipe()
        while self.peek() == "??":
            self.advance()
            node = ("fallback", node, self.parse_pipe())
        return node

    def parse_pipe(self):
        node = self.parse_add()
        if self.peek() == "..":
            self.advance()
            node = ("range", node, self.parse_add())
        kinds = {"|>": "pipe", "|>>": "pmap", "|?": "filter"}
        while self.peek() in kinds:
            kind = kinds[self.advance()[0]]
            name = self.expect("ident", "a function name after the pipe")[1]
            node = (kind, node, name)
        return node

    def parse_add(self):
        node = self.parse_mul()
        while self.peek() == "+" or (self.peek() == "-" and self.same_line()):
            op = self.advance()[1]
            node = ("bin", op, node, self.parse_mul())
        return node

    def parse_mul(self):
        node = self.parse_unary()
        while self.peek() in ("*", "/", "%"):
            op = self.advance()[1]
            node = ("bin", op, node, self.parse_unary())
        return node

    def parse_unary(self):
        if self.peek() == "-":
            self.advance()
            return ("neg", self.parse_unary())
        return self.parse_power()

    def parse_power(self):
        base = self.parse_postfix()
        if self.peek() == "**":
            self.advance()
            return ("bin", "**", base, self.parse_unary())   # right-associative
        return base

    def parse_postfix(self):
        node = self.parse_primary()
        while True:
            if self.peek() == "[" and self.same_line():
                self.advance()
                index = self.parse_expr()
                self.expect("]", "']'")
                node = ("index", node, index)
            elif self.peek() == "." and self.peek(1) == "ident":
                self.advance()
                name = self.advance()[1]
                if self.peek() == "(":
                    raise self.error(f"'.{name}(...)' is not allowed: records have fields, not methods. "
                                     f"Write {name}(x) instead.")
                node = ("field", node, name)
            else:
                return node

    def parse_args(self):
        self.expect("(", "'('")
        args = []
        while self.peek() != ")":
            if self.peek() is None:
                raise self.error("A '(' is never closed. Add the missing ')'.")
            args.append(self.parse_expr())
            if self.peek() == ",":
                self.advance()
            elif self.peek() != ")":
                raise self.error(f"Expected ',' or ')' between arguments, but found {self.found()}.")
        self.advance()
        return args

    def parse_primary(self):
        typ = self.peek()

        if typ == "(":
            self.advance()
            node = self.parse_expr()
            self.expect(")", "')'")
            return node

        if typ == "[":
            self.advance()
            items = []
            while self.peek() != "]":
                if self.peek() is None:
                    raise self.error("A '[' list is never closed. Add the missing ']'.")
                items.append(self.parse_expr())
                if self.peek() == ",":
                    self.advance()
                elif self.peek() != "]":
                    raise self.error(f"Expected ',' or ']' in the list, but found {self.found()}.")
            self.advance()
            return ("arr", items)

        if typ == "{":
            return self.parse_braces()

        if typ == "number":
            v = self.advance()[1]
            return ("float", v) if isinstance(v, float) else ("int", v)

        if typ in ("true", "false"):
            return ("bool", self.advance()[0] == "true")

        if typ == "string":
            L = self.line()
            return parse_string(self.advance()[1], L)

        if typ == "input":
            self.advance()
            self.skip_dot()
            return ("input", self.parse_primary())

        if typ == "ident":
            path = [self.advance()[1]]
            while self.peek() == "." and self.peek(1) == "ident":
                self.advance()
                path.append(self.advance()[1])
            if self.peek() == "(":
                return ("call", path, self.parse_args())
            if path[0] in ("file", "time") and len(path) > 1:
                raise self.error(f"'{'.'.join(path)}' must be called with ( ), "
                                 f"for example {'.'.join(path)}(...).")
            node = ("var", path[0])
            for name in path[1:]:
                node = ("field", node, name)
            return node

        raise self.error(f"Expected a value, but found {self.found()}.")


def _parse_braces(self):
    """{} or {"key": value, ...} is a map; {field: value, ...} is a record."""
    self.expect("{", "'{'")
    if self.peek() == "}":
        self.advance()
        return ("map", [])
    is_record = self.peek() == "ident" and self.peek(1) == ":"
    pairs = []
    seen = set()
    while self.peek() != "}":
        if self.peek() is None:
            raise self.error("A '{' is never closed. Add the missing '}'.")
        if is_record:
            if not (self.peek() == "ident" and self.peek(1) == ":"):
                raise self.error("Every field in a record is written as name: value "
                                 "(for a map with text keys, quote every key).")
            key = self.advance()[1]
            if key in seen:
                raise self.error(f"Field '{key}' appears twice.")
            seen.add(key)
        else:
            key = self.parse_expr()
        self.expect(":", "':' between the key and the value")
        pairs.append((key, self.parse_expr()))
        if self.peek() == ",":
            self.advance()
        elif self.peek() != "}":
            raise self.error(f"Expected ',' or '}}' between entries, but found {self.found()}.")
    self.advance()
    return ("rec", pairs) if is_record else ("map", pairs)


Parser.parse_braces = _parse_braces


def parse_string(text, line):
    """'Hello {name}!' -> ("fstr", [("lit", "Hello "), ("expr", node), ("lit", "!")])"""
    def unescape(s):
        return s.replace(LBRACE_ESC, "{").replace(RBRACE_ESC, "}")

    if "{" not in text:
        return ("str", unescape(text))
    parts = []
    i = 0
    buf = ""
    while i < len(text):
        c = text[i]
        if c == "{":
            j = text.find("}", i)
            if j == -1:
                raise KirError("A '{' inside a string is never closed. "
                               "Write \\{ if you want a literal brace.", line)
            inner = text[i + 1:j]
            toks = [(a, b, line) for a, b, _ in Lexer(inner).tokenize()]
            if not toks:
                raise KirError("Empty {} inside a string. Write \\{\\} for literal braces.", line)
            p = Parser(toks)
            node = p.parse_expr()
            if p.i != len(toks):
                raise KirError(f"Could not understand '{{{inner}}}' inside the string.", line)
            if buf:
                parts.append(("lit", unescape(buf)))
                buf = ""
            parts.append(("expr", node))
            i = j + 1
        else:
            buf += c
            i += 1
    if buf:
        parts.append(("lit", unescape(buf)))
    return ("fstr", parts)


def parse_source(code):
    return Parser(Lexer(code).tokenize()).parse_program()


# ---------------------------------------------------------------- shared program checks
# Both engines call analyze_program, so the rules (and error messages) are identical.

BUILTINS = {
    "int": 1, "float": 1, "str": 1, "len": 1, "abs": 1, "sqrt": 1,
    "min": 2, "max": 2, "sum": 1, "upper": 1, "lower": 1, "trim": 1,
    "split": 2, "join": 2, "contains": 2, "random": 2,
    "keys": 1, "values": 1, "has": 2, "without": 2,
}
MODULES = {
    ("file", "read"): 1, ("file", "write"): 2, ("file", "append"): 2,
    ("time", "ms"): 0, ("time", "sleep"): 1,
}


def args_error(name, want, got):
    s = "" if want == 1 else "s"
    return f"'{name}' expects {want} argument{s}, but got {got}."


def is_const_expr(e, consts):
    k = e[0]
    if k in ("int", "float", "str", "bool"):
        return True
    if k == "var":
        return e[1] in consts
    if k in ("neg", "not"):
        return is_const_expr(e[1], consts)
    if k in ("bin", "cmp", "logic"):
        return is_const_expr(e[2], consts) and is_const_expr(e[3], consts)
    return False


class Program:
    """A checked program: functions, global constants and the main body."""

    def __init__(self, stmts):
        self.funcs = {}       # name -> (params, needs, body, line)
        self.consts = []      # [(name, expr, line)] in source order
        self.main = []
        const_names = set()
        for st in stmts:
            if st[0] == "def":
                name = st[1]
                if name in self.funcs:
                    raise KirError(f"Function '{name}' is defined twice.", line_of(st))
                if name in BUILTINS or name in ("file", "time"):
                    raise KirError(f"'{name}' is a built-in name. Pick another function name.", line_of(st))
                self.funcs[name] = (st[2], st[3], st[4], line_of(st))
            elif st[0] == "fix" and is_const_expr(st[2], const_names):
                if st[1] in const_names:
                    raise KirError(f"Constant '{st[1]}' is defined twice.", line_of(st))
                const_names.add(st[1])
                self.consts.append((st[1], st[2], line_of(st)))
            else:
                self.main.append(st)
        self.const_names = const_names
        for name, (params, needs, body, L) in self.funcs.items():
            for cond, _ in needs:
                check_expr(cond, L, self.funcs)
            check_body(body, False, self.funcs)
        check_body(self.main, False, self.funcs)


def check_expr(e, line, funcs):
    """Static checks on expressions that do not need types (e.g. unknown functions)."""
    k = e[0]
    if k == "call":
        path, args = e[1], e[2]
        if len(path) == 2:
            key = tuple(path)
            if key not in MODULES:
                raise KirError(f"'{path[0]}.{path[1]}' does not exist.", line)
            if len(args) != MODULES[key]:
                raise KirError(args_error(".".join(path), MODULES[key], len(args)), line)
        elif len(path) > 2:
            raise KirError(f"'{'.'.join(path)}' does not exist.", line)
        elif path[0] in BUILTINS:
            if len(args) != BUILTINS[path[0]]:
                raise KirError(args_error(path[0], BUILTINS[path[0]], len(args)), line)
        elif path[0] not in funcs:
            raise KirError(f"Undefined function '{path[0]}'.", line)
        elif len(args) != len(funcs[path[0]][0]):
            raise KirError(args_error(path[0], len(funcs[path[0]][0]), len(args)), line)
        for a in args:
            check_expr(a, line, funcs)
        return
    if k in ("pipe", "pmap", "filter"):
        name = e[2]
        if name in BUILTINS:
            if BUILTINS[name] != 1:
                raise KirError(f"'{name}' takes {BUILTINS[name]} arguments, so it can't be used after a pipe.", line)
        elif name not in funcs:
            raise KirError(f"Undefined function '{name}'.", line)
        elif len(funcs[name][0]) != 1:
            raise KirError(f"'{name}' must take exactly 1 argument to be used after a pipe.", line)
        check_expr(e[1], line, funcs)
        return
    if k == "fstr":
        for kind, v in e[1]:
            if kind == "expr":
                check_expr(v, line, funcs)
        return
    if k == "arr":
        for x in e[1]:
            check_expr(x, line, funcs)
        return
    if k in ("map", "rec"):
        for key, v in e[1]:
            if k == "map":
                check_expr(key, line, funcs)
            check_expr(v, line, funcs)
        return
    if k == "field":
        check_expr(e[1], line, funcs)
        return
    for x in e[1:]:
        if isinstance(x, tuple):
            check_expr(x, line, funcs)


STMT_EXPRS = {"print": (1,), "assign": (2,), "assign_idx": (2, 3), "aug": (3,), "fix": (2,),
              "exprstmt": (1,), "assign_field": (4,), "if": (1,), "while": (1,), "repeat": (1,), "each": (1,),
              "match": (1,), "return": (1,)}


def check_body(body, in_loop, funcs):
    for st in body:
        k, L = st[0], line_of(st)
        for idx in STMT_EXPRS.get(k, ()):
            if st[idx] is not None:
                check_expr(st[idx], L, funcs)
        if k == "def":
            raise KirError("Functions can only be defined at the top level of the file, "
                           "not inside another block.", L)
        if k in ("break", "continue") and not in_loop:
            raise KirError(f"'{k}' can only be used inside a loop.", L)
        if k == "if":
            check_body(st[2], in_loop, funcs)
            if st[3]:
                check_body(st[3], in_loop, funcs)
        elif k in ("while", "repeat"):
            check_body(st[2], True, funcs)
        elif k == "each":
            check_body(st[3], True, funcs)
        elif k == "match":
            for _, b in st[2]:
                check_body(b, in_loop, funcs)
        elif k == "parallel":
            check_body(st[1], False, funcs)


def load_program(code):
    return Program(parse_source(code))
