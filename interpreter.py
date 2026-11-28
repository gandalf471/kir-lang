"""kIr. interpreter: runs a program straight from the shared AST.

Same rules as the compiler:
  * Functions are isolated. They see only their parameters, global `fix`
    constants and the standard library, never the caller's variables.
    That is what makes `parallel { }` and `|>>` safe without locks.
  * "Maybe" values (int("x"), file.read(...), list[i] ?? ...) must be given
    a default with `??` before they are used.
  * Lists are values: assigning or passing a list copies it.
"""
import os
import sys
import math
import time
import random
import threading
from concurrent.futures import ThreadPoolExecutor

from lexer import KirError
from kparser import load_program, line_of, MODULES, args_error


class ReturnSignal(Exception):
    def __init__(self, value):
        self.value = value


class BreakSignal(Exception):
    pass


class ContinueSignal(Exception):
    pass


MISSING_MSG = "This value may be missing. Add a default with ?? (for example: ... ?? 0)."


class Maybe:
    """A value that may be missing. Only `??` can open it."""
    __slots__ = ("value",)

    def __init__(self, value):
        self.value = value


# ------------------------------------------------------------------ value helpers

def type_name(v):
    if isinstance(v, bool): return "true/false"
    if isinstance(v, int): return "whole number"
    if isinstance(v, float): return "decimal number"
    if isinstance(v, str): return "text"
    if isinstance(v, list): return "list"
    if isinstance(v, Maybe): return "maybe-missing value"
    return "nothing"


def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def fmt_float(f):
    if math.isnan(f): return "NaN"
    if math.isinf(f): return "inf" if f > 0 else "-inf"
    s = repr(f)
    if "e" in s:
        mant, exp = s.split("e")
        s = f"{mant}e{int(exp)}"
    return s


def debug_str(s):
    s = s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t").replace("\r", "\\r")
    return f'"{s}"'


def fmt(v, inner=False):
    if isinstance(v, bool): return "true" if v else "false"
    if isinstance(v, int): return str(v)
    if isinstance(v, float): return fmt_float(v)
    if isinstance(v, str): return debug_str(v) if inner else v
    if isinstance(v, list): return "[" + ", ".join(fmt(x, True) for x in v) + "]"
    return "0"


def truth(v):
    if isinstance(v, Maybe):
        raise KirError(MISSING_MSG)
    if isinstance(v, (bool, int, float, str, list)):
        return bool(v)
    return False


def promote(items):
    """[1, 2.5] is a list of decimal numbers, as in the compiler."""
    if any(isinstance(x, float) for x in items) and all(is_num(x) for x in items):
        return [float(x) for x in items]
    return items


def copy_value(v):
    if isinstance(v, list):
        return [copy_value(x) for x in v]
    return v


def need_int(v, what):
    if isinstance(v, bool) or not isinstance(v, int):
        raise KirError(f"{what} must be a whole number, not {type_name(v)}.")
    return v


def need_num(v, what):
    if not is_num(v):
        raise KirError(f"{what} needs a number, not {type_name(v)}.")
    return v


def need_text(v, what):
    if not isinstance(v, str):
        raise KirError(f"{what} needs text, not {type_name(v)}.")
    return v


I64_MIN, I64_MAX = -2 ** 63, 2 ** 63 - 1


def chk(v):
    """Whole numbers are 64-bit, exactly like the compiled program."""
    if isinstance(v, int) and not isinstance(v, bool) and not I64_MIN <= v <= I64_MAX:
        raise KirError("Whole number overflow (the result is too big).")
    return v


def kir_mod(a, b):
    if b == 0:
        raise KirError("Modulo by zero.")
    return a % abs(b)


def binop(op, a, b):
    if op == "+":
        if isinstance(a, str) and isinstance(b, str): return a + b
        if isinstance(a, list) and isinstance(b, list): return promote(a + b)
    if is_num(a) and is_num(b):
        if op == "+": return chk(a + b)
        if op == "-": return chk(a - b)
        if op == "*": return chk(a * b)
        if op == "/":
            if b == 0:
                raise KirError("Division by zero.")
            return a / b
        if op == "%":
            return kir_mod(a, b)
        if op == "**":
            if isinstance(a, int) and isinstance(b, int):
                if b < 0:
                    raise KirError("A whole number can't be raised to a negative power. "
                                   "Use a decimal base, for example 2.0 ** -1.")
                if abs(a) > 1 and b > 64:          # would be far beyond 64 bits
                    raise KirError("Whole number overflow (the result is too big).")
                return chk(a ** b)
            a, b = float(a), float(b)
            if a < 0 and not b.is_integer():
                return math.nan
            try:
                return a ** b
            except (OverflowError, ZeroDivisionError):
                return math.inf
    raise KirError(f"'{op}' can't be used on {type_name(a)} and {type_name(b)}.")


def compare(op, a, b):
    ok = (is_num(a) and is_num(b)) or (isinstance(a, str) and isinstance(b, str))
    if op in ("==", "!="):
        ok = ok or (isinstance(a, bool) and isinstance(b, bool)) or (isinstance(a, list) and isinstance(b, list))
    if not ok:
        raise KirError(f"'{op}' can't compare {type_name(a)} with {type_name(b)}.")
    if op == "==": return a == b
    if op == "!=": return a != b
    if op == ">": return a > b
    if op == "<": return a < b
    if op == ">=": return a >= b
    return a <= b


def index_of(base, i):
    if isinstance(base, Maybe):
        raise KirError(MISSING_MSG)
    if not isinstance(base, list):
        raise KirError(f"Only lists can be indexed, not {type_name(base)}.")
    i = need_int(i, "A list index")
    if 0 <= i < len(base):
        return base[i]
    raise KirError(f"Index {i} is out of range (the list has {len(base)} items). "
                   f"Use ?? to give a default, for example: list[i] ?? 0.")


def parse_number(text, kind):
    t = text.strip()
    if kind is int:
        if not t.lstrip("+-").isdigit() or not t.isascii():
            return None
        v = int(t)
        return v if I64_MIN <= v <= I64_MAX else None
    try:
        return float(t)
    except ValueError:
        return None


# ------------------------------------------------------------------ built-in functions

def b_int(x):
    if isinstance(x, str): return Maybe(parse_number(x, int))
    if is_num(x):
        if isinstance(x, float) and (math.isnan(x) or math.isinf(x)):
            return 0 if math.isnan(x) else (I64_MAX if x > 0 else I64_MIN)
        return max(I64_MIN, min(I64_MAX, int(x)))
    raise KirError(f"int() can't convert {type_name(x)}.")


def b_float(x):
    if isinstance(x, str): return Maybe(parse_number(x, float))
    if is_num(x): return float(x)
    raise KirError(f"float() can't convert {type_name(x)}.")


def b_len(x):
    if isinstance(x, (str, list)): return len(x)
    raise KirError(f"len() needs text or a list, not {type_name(x)}.")


def b_abs(x):
    return chk(abs(need_num(x, "abs()")))


def b_sqrt(x):
    x = need_num(x, "sqrt()")
    if x < 0:
        raise KirError("sqrt() of a negative number.")
    return math.sqrt(x)


def b_minmax(fn, name):
    def f(a, b):
        need_num(a, f"{name}()")
        need_num(b, f"{name}()")
        r = fn(a, b)
        return float(r) if isinstance(a, float) or isinstance(b, float) else r
    return f


def b_sum(xs):
    if not isinstance(xs, list):
        raise KirError(f"sum() needs a list of numbers, not {type_name(xs)}.")
    total = 0
    for x in xs:
        total = chk(total + need_num(x, "sum()"))
    return total


def b_split(s, sep):
    need_text(s, "split()")
    need_text(sep, "split()")
    if sep == "":
        raise KirError("split() needs a non-empty separator.")
    return s.split(sep)


def b_join(xs, sep):
    if not isinstance(xs, list):
        raise KirError(f"join() needs a list, not {type_name(xs)}.")
    need_text(sep, "join()")
    return sep.join(fmt(x) for x in xs)


def b_contains(where, what):
    if isinstance(where, str):
        return need_text(what, "contains()") in where
    if isinstance(where, list):
        return any(type(x) is type(what) and x == what for x in where)
    raise KirError(f"contains() needs text or a list, not {type_name(where)}.")


def b_random(lo, hi):
    lo = need_int(lo, "random()'s lower bound")
    hi = need_int(hi, "random()'s upper bound")
    if lo > hi:
        raise KirError("random(lo, hi) needs lo <= hi.")
    return random.randint(lo, hi)


def m_read(path):
    try:
        with open(need_text(path, "file.read()"), "r", encoding="utf-8") as f:
            return Maybe(f.read())
    except OSError:
        return Maybe(None)


def m_write(path, content, mode="w"):
    try:
        with open(need_text(path, "file.write()"), mode, encoding="utf-8") as f:
            f.write(fmt(content))
    except OSError as e:
        raise KirError(f"Could not write to '{path}': {e.strerror}.")
    return None


BUILTIN_FUNCS = {
    "int": b_int, "float": b_float, "str": lambda x: fmt(x), "len": b_len,
    "abs": b_abs, "sqrt": b_sqrt, "min": b_minmax(min, "min"), "max": b_minmax(max, "max"),
    "sum": b_sum, "upper": lambda s: need_text(s, "upper()").upper(),
    "lower": lambda s: need_text(s, "lower()").lower(), "trim": lambda s: need_text(s, "trim()").strip(),
    "split": b_split, "join": b_join, "contains": b_contains, "random": b_random,
}
MODULE_FUNCS = {
    ("file", "read"): m_read,
    ("file", "write"): m_write,
    ("file", "append"): lambda p, c: m_write(p, c, "a"),
    ("time", "ms"): lambda: int(time.time() * 1000),
    ("time", "sleep"): lambda ms: time.sleep(max(0, need_num(ms, "time.sleep()")) / 1000.0),
}
assert set(MODULE_FUNCS) == set(MODULES)


# ------------------------------------------------------------------ interpreter

class Frame:
    __slots__ = ("vars", "fixed", "is_main")

    def __init__(self, variables=None, is_main=False):
        self.vars = variables or {}
        self.fixed = set()
        self.is_main = is_main


class Interpreter:
    """Turns every AST node into a Python closure once, then runs the closures.

    This is much faster than walking the tree on every step. Most type errors
    were already ruled out by the type checker, so the closures take fast paths
    for the common cases and fall back to the fully checked helpers otherwise.
    """

    def __init__(self, program, input_fn=input):
        self.program = program
        self.funcs = program.funcs
        self.consts = {}
        self.input_fn = input_fn
        self.print_lock = threading.Lock()
        self.workers = max(2, os.cpu_count() or 2)
        self.cache = {}           # id(node) -> (node, closure)
        self.compiled_funcs = {}  # name -> (params, need checks, body closure, line)

    # ---------------------------------------------------------- public API
    def run(self):
        for name, expr, line in self.program.consts:
            try:
                self.consts[name] = self.val(expr, Frame())
            except KirError as e:
                if e.line is None:
                    e.line = line
                raise
        main = Frame(is_main=True)
        try:
            self.exec_body(self.program.main, main)
        except ReturnSignal:
            pass
        return main

    def exec_body(self, body, frame):
        self.body_fn(body)(frame)

    def ev(self, e, frame):
        return self.expr_fn(e)(frame)

    def val(self, e, frame):
        return self.strict(self.expr_fn(e))(frame)

    # ---------------------------------------------------------- caching
    def expr_fn(self, e):
        hit = self.cache.get(id(e))
        if hit is not None and hit[0] is e:
            return hit[1]
        fn = self.cx(e)
        self.cache[id(e)] = (e, fn)
        return fn

    def body_fn(self, body):
        hit = self.cache.get(id(body))
        if hit is not None and hit[0] is body:
            return hit[1]
        fn = self.cb(body)
        self.cache[id(body)] = (body, fn)
        return fn

    @staticmethod
    def strict(fn):
        def f(fr):
            v = fn(fr)
            if v is None:
                raise KirError("This expression returns nothing, so it can't be used as a value.")
            if type(v) is Maybe:
                raise KirError(MISSING_MSG)
            return v
        return f

    def sval(self, e):
        """Closure for an expression whose value is used. Only calls can return
        'nothing' or a maybe-value, so only they pay for the check."""
        fn = self.expr_fn(e)
        if e[0] in ("call", "pipe", "fallback", "input"):
            return self.strict(fn)
        return fn

    # ---------------------------------------------------------- statements
    def cb(self, body):
        steps = []
        for st in body:
            steps.append((self.cs(st), line_of(st)))
        if len(steps) == 1:
            (only, L), = steps

            def run_one(fr):
                try:
                    only(fr)
                except KirError as e:
                    if e.line is None:
                        e.line = L
                    raise
            return run_one

        def run(fr):
            for fn, L in steps:
                try:
                    fn(fr)
                except KirError as e:
                    if e.line is None:
                        e.line = L
                    raise
        return run

    def assigner(self, name):
        consts = self.consts

        def assign(fr, v):
            if type(v) is Maybe:
                raise KirError(f"'{name}' may be missing a value. Add a default with ?? (for example: ... ?? 0).")
            if v is None:
                raise KirError(f"'{name}' gets no value: the right side returns nothing.")
            if (fr.fixed and name in fr.fixed) or name in consts:
                raise KirError(f"Constant '{name}' can't be changed (it was declared with fix).")
            fr.vars[name] = v
        return assign

    def cs(self, st):
        k = st[0]
        consts = self.consts

        if k == "print":
            fn = self.sval(st[1])
            lock = self.print_lock

            def do_print(fr):
                s = fmt(fn(fr))
                with lock:
                    print(s, flush=True)
            return do_print

        if k in ("assign", "fix"):
            name = st[1]
            fn = self.expr_fn(st[2])
            aliasing = st[2][0] in ("var", "index")
            assign = self.assigner(name)
            fixed = k == "fix"

            def do_assign(fr):
                v = fn(fr)
                if aliasing and type(v) is list:
                    v = copy_value(v)
                if type(v) in (int, float, str, bool, list) and not fr.fixed and name not in consts:
                    fr.vars[name] = v
                else:
                    assign(fr, v)
                if fixed:
                    fr.fixed.add(name)
            return do_assign

        if k == "aug" and st[3][0] == "int" and len(st) == 5:
            name, sym, c = st[1], st[2][0], st[3][1]
            slow = self.cs(("aug", name, st[2], ("int", c), "slow", line_of(st)))

            def do_aug_const(fr):
                vs = fr.vars
                cur = vs.get(name)
                if type(cur) is int and not fr.fixed:
                    r = cur + c if sym == "+" else cur - c
                    if I64_MIN <= r <= I64_MAX:
                        vs[name] = r
                        return
                slow(fr)
            return do_aug_const

        if k == "aug":
            name, op = st[1], st[2]
            rhs = self.sval(st[3])
            aliasing = st[3][0] in ("var", "index")
            get = self.var_getter(name)
            assign = self.assigner(name)
            sym = op[0]

            def do_aug(fr):
                cur = get(fr)
                v = rhs(fr)
                tc = type(cur)
                if tc is int and type(v) is int:
                    r = cur + v if sym == "+" else cur - v
                    if not I64_MIN <= r <= I64_MAX:
                        raise KirError("Whole number overflow (the result is too big).")
                    if (fr.fixed and name in fr.fixed) or name in consts:
                        assign(fr, r)
                    fr.vars[name] = r
                    return
                if tc is list and sym == "+":
                    if type(v) is not list:
                        raise KirError(f"'{name} +=' on a list needs a list on the right, for example {name} += [x].")
                    if (fr.fixed and name in fr.fixed) or name in consts:
                        raise KirError(f"Constant '{name}' can't be changed (it was declared with fix).")
                    cur.extend(copy_value(v) if aliasing else v)
                    return
                assign(fr, binop(sym, cur, v))
            return do_aug

        if k == "assign_idx":
            name = st[1]
            get = self.var_getter(name)
            idx = self.sval(st[2])
            rhs = self.sval(st[3])
            aliasing = st[3][0] in ("var", "index")

            def do_set(fr):
                lst = get(fr)
                if type(lst) is not list:
                    raise KirError(f"'{name}' is not a list, so it can't be indexed.")
                if (fr.fixed and name in fr.fixed) or name in consts:
                    raise KirError(f"Constant '{name}' can't be changed (it was declared with fix).")
                i = need_int(idx(fr), "A list index")
                v = rhs(fr)
                if not 0 <= i < len(lst):
                    raise KirError(f"Index {i} is out of range (the list has {len(lst)} items).")
                lst[i] = copy_value(v) if aliasing else v
            return do_set

        if k == "exprstmt":
            fn = self.expr_fn(st[1])
            return lambda fr: (fn(fr), None)[1]

        if k == "if":
            cond = self.cond_fn(st[1])
            then = self.body_fn(st[2])
            other = self.body_fn(st[3]) if st[3] is not None else None

            def do_if(fr):
                if cond(fr):
                    then(fr)
                elif other is not None:
                    other(fr)
            return do_if

        if k == "while":
            cond = self.cond_fn(st[1])
            body = self.body_fn(st[2])

            def do_while(fr):
                while cond(fr):
                    try:
                        body(fr)
                    except BreakSignal:
                        break
                    except ContinueSignal:
                        continue
            return do_while

        if k == "repeat":
            count = self.sval(st[1])
            body = self.body_fn(st[2])

            def do_repeat(fr):
                for _ in range(need_int(count(fr), "The repeat count")):
                    try:
                        body(fr)
                    except BreakSignal:
                        break
                    except ContinueSignal:
                        continue
            return do_repeat

        if k == "each":
            return self.c_each(st)

        if k == "match":
            return self.c_match(st)

        if k == "parallel":
            return self.c_parallel(st)

        if k == "break":
            def do_break(fr):
                raise BreakSignal()
            return do_break

        if k == "continue":
            def do_continue(fr):
                raise ContinueSignal()
            return do_continue

        if k == "return":
            if st[1] is None:
                def do_return_none(fr):
                    raise ReturnSignal(None)
                return do_return_none
            fn = self.sval(st[1])

            def do_return(fr):
                raise ReturnSignal(fn(fr))
            return do_return

        raise KirError(f"Unknown statement '{k}'.")

    def c_each(self, st):
        it, var, body_ast = st[1], st[2], st[3]
        body = self.body_fn(body_ast)
        assign = self.assigner(var)
        consts = self.consts

        def loop(fr, items):
            vs = fr.vars
            fast = not fr.fixed and var not in consts
            for x in items:
                if fast:
                    vs[var] = x
                else:
                    assign(fr, x)
                try:
                    body(fr)
                except BreakSignal:
                    break
                except ContinueSignal:
                    continue

        if it[0] == "range":
            lo_fn, hi_fn = self.sval(it[1]), self.sval(it[2])

            def do_each_range(fr):
                lo = need_int(lo_fn(fr), "A range start")
                hi = need_int(hi_fn(fr), "A range end")
                loop(fr, range(lo, hi + 1))
            return do_each_range

        src = self.sval(it)

        def do_each(fr):
            v = src(fr)
            if type(v) is str:
                loop(fr, list(v))
            elif type(v) is list:
                loop(fr, [copy_value(x) for x in v])
            else:
                raise KirError(f"'each' needs a list, text or range, not {type_name(v)}.")
        return do_each

    def c_match(self, st):
        subject = self.sval(st[1])
        arms = []
        for patterns, body in st[2]:
            arms.append((patterns, self.body_fn(body)))

        def hit(p, v):
            kind = p[0]
            if kind == "wild":
                return True
            if kind == "range":
                return is_num(v) and p[1] <= v <= p[2]
            if kind == "str":
                return type(v) is str and v == p[1]
            return is_num(v) and v == p[1]

        def do_match(fr):
            v = subject(fr)
            for patterns, body in arms:
                for p in patterns:
                    if hit(p, v):
                        body(fr)
                        return
        return do_match

    def c_parallel(self, st):
        items = st[1]
        jobs = []
        for item in items:
            expr = item[2] if item[0] == "assign" else item[1]
            fn = self.expr_fn(expr)
            target = self.assigner(item[1]) if item[0] == "assign" else None
            jobs.append((fn, target, line_of(item)))

        def do_parallel(fr):
            results = [None] * len(jobs)
            errors = [None] * len(jobs)

            def work(n, fn, L):
                try:
                    results[n] = fn(fr)
                except KirError as e:
                    if e.line is None:
                        e.line = L
                    errors[n] = e
                except RecursionError:
                    errors[n] = KirError("Too much recursion (a function keeps calling itself).", L)

            threads = [threading.Thread(target=work, args=(n, fn, L)) for n, (fn, _, L) in enumerate(jobs)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            for e in errors:
                if e is not None:
                    raise e
            for (fn, target, L), r in zip(jobs, results):
                if target is not None:
                    try:
                        target(fr, r)
                    except KirError as e:
                        if e.line is None:
                            e.line = L
                        raise
        return do_parallel

    # ---------------------------------------------------------- expressions
    def var_getter(self, name):
        consts = self.consts
        msg = (f"Undefined variable '{name}'. (Functions can't see outside variables; "
               f"pass it as a parameter or make it a global 'fix' constant.)")

        def get(fr):
            try:
                return fr.vars[name]
            except KeyError:
                if name in consts:
                    return consts[name]
                raise KirError(msg) from None
        return get

    def cond_fn(self, e):
        fn = self.sval(e)
        if e[0] in ("cmp", "logic", "not", "bool"):
            return fn          # these always produce true/false

        def cond(fr):
            v = fn(fr)
            if v is True:
                return True
            if v is False:
                return False
            return truth(v)
        return cond

    def cx(self, e):
        k = e[0]
        if k in ("int", "float", "bool", "str"):
            v = e[1]
            return lambda fr: v
        if k == "fstr":
            parts = []
            for kind, p in e[1]:
                if kind == "lit":
                    parts.append((True, p))
                else:
                    parts.append((False, self.sval(p)))

            def do_fstr(fr):
                return "".join(p if lit else fmt(p(fr)) for lit, p in parts)
            return do_fstr
        if k == "var":
            return self.var_getter(e[1])
        if k == "arr":
            items = []
            for x in e[1]:
                fn = self.sval(x)
                if x[0] in ("var", "index"):
                    fn = (lambda f: lambda fr: copy_value(f(fr)))(fn)
                items.append(fn)
            return lambda fr: promote([f(fr) for f in items])
        if k == "range":
            lo, hi = self.sval(e[1]), self.sval(e[2])
            return lambda fr: list(range(need_int(lo(fr), "A range start"), need_int(hi(fr), "A range end") + 1))
        if k == "index":
            base, idx = self.sval(e[1]), self.sval(e[2])

            def do_index(fr):
                b = base(fr)
                i = idx(fr)
                if type(b) is list and type(i) is int and 0 <= i < len(b):
                    return b[i]
                return index_of(b, i)
            return do_index
        if k == "neg":
            fn = self.sval(e[1])

            def do_neg(fr):
                v = fn(fr)
                if not is_num(v):
                    raise KirError(f"'-' can't be used on {type_name(v)}.")
                return chk(-v)
            return do_neg
        if k == "not":
            c = self.cond_fn(e[1])
            return lambda fr: not c(fr)
        if k == "bin":
            return self.c_bin(e[1], self.operand(e[2]), self.operand(e[3]))
        if k == "cmp":
            fast = self.c_cmp_fast(e)
            if fast is not None:
                return fast
            return self.c_cmp(e[1], self.sval(e[2]), self.sval(e[3]))
        if k == "logic":
            l, r = self.cond_fn(e[2]), self.cond_fn(e[3])
            if e[1] == "and":
                return lambda fr: l(fr) and r(fr)
            if e[1] == "or":
                return lambda fr: l(fr) or r(fr)
            return lambda fr: l(fr) != r(fr)
        if k == "fallback":
            right = self.sval(e[2])
            if e[1][0] == "index":
                base, idx = self.sval(e[1][1]), self.sval(e[1][2])

                def do_fallback_index(fr):
                    b = base(fr)
                    i = idx(fr)
                    if type(b) is list and type(i) is int:
                        return b[i] if 0 <= i < len(b) else right(fr)
                    return index_of(b, i)
                return do_fallback_index
            left = self.expr_fn(e[1])

            def do_fallback(fr):
                v = left(fr)
                if type(v) is Maybe:
                    return right(fr) if v.value is None else v.value
                return v
            return do_fallback
        if k == "call":
            return self.c_call(e[1], [self.sval(a) for a in e[2]])
        if k == "pipe":
            return self.c_call([e[2]], [self.sval(e[1])])
        if k in ("pmap", "filter"):
            src = self.sval(e[1])
            call1 = self.c_call([e[2]], [lambda x: x])     # called with the item itself as "frame"
            fname = e[2]
            op = "|>>" if k == "pmap" else "|?"

            def one(x):
                v = call1(x)
                if type(v) is Maybe:
                    raise KirError(f"'{fname}' may return a missing value, so it can't be used with "
                                   f"'|>>' or '|?'. Wrap it in a function that uses ??.")
                return v

            def items_of(fr):
                v = src(fr)
                if type(v) is str:
                    return list(v)
                if type(v) is not list:
                    raise KirError(f"'{op}' needs a list on its left, not {type_name(v)}.")
                return v

            if k == "filter":
                return lambda fr: [x for x in items_of(fr) if truth(one(x))]
            workers = self.workers

            def do_pmap(fr):
                items = items_of(fr)
                if len(items) < 2:
                    return [one(x) for x in items]
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    return list(pool.map(one, items))
            return do_pmap
        if k == "input":
            prompt = self.sval(e[1])

            def do_input(fr):
                p = fmt(prompt(fr))
                try:
                    return self.input_fn(p)
                except EOFError:
                    return ""
            return do_input
        raise KirError(f"Unknown expression '{k}'.")

    def operand(self, e):
        """Like sval, but reads plain variables without an extra helper call."""
        if e[0] == "var":
            name = e[1]
            get = self.var_getter(name)

            def read(fr):
                vs = fr.vars
                if name in vs:
                    return vs[name]
                return get(fr)
            return read
        return self.sval(e)

    def c_cmp_fast(self, e):
        """var <op> var / var <op> literal on whole numbers: the hot case in loops."""
        op, a, b = e[1], e[2], e[3]
        if op not in ("<", "<=", ">", ">=", "==", "!=") or a[0] != "var":
            return None
        slow = self.c_cmp(op, self.operand(a), self.operand(b))
        x = a[1]
        if b[0] == "int":
            c = b[1]
            if op == "<":
                return lambda fr: (fr.vars[x] < c) if type(fr.vars.get(x)) is int else slow(fr)
            if op == "<=":
                return lambda fr: (fr.vars[x] <= c) if type(fr.vars.get(x)) is int else slow(fr)
            if op == ">":
                return lambda fr: (fr.vars[x] > c) if type(fr.vars.get(x)) is int else slow(fr)
            if op == ">=":
                return lambda fr: (fr.vars[x] >= c) if type(fr.vars.get(x)) is int else slow(fr)
            if op == "==":
                return lambda fr: (fr.vars[x] == c) if type(fr.vars.get(x)) is int else slow(fr)
            return lambda fr: (fr.vars[x] != c) if type(fr.vars.get(x)) is int else slow(fr)
        return None

    def c_bin(self, op, l, r):
        M0, M1 = I64_MIN, I64_MAX
        if op == "+":
            def add(fr):
                a, b = l(fr), r(fr)
                if type(a) is int and type(b) is int:
                    v = a + b
                    if M0 <= v <= M1:
                        return v
                    raise KirError("Whole number overflow (the result is too big).")
                if type(a) is float and type(b) is float:
                    return a + b
                return binop("+", a, b)
            return add
        if op == "-":
            def sub(fr):
                a, b = l(fr), r(fr)
                if type(a) is int and type(b) is int:
                    v = a - b
                    if M0 <= v <= M1:
                        return v
                    raise KirError("Whole number overflow (the result is too big).")
                return binop("-", a, b)
            return sub
        if op == "*":
            def mul(fr):
                a, b = l(fr), r(fr)
                if type(a) is int and type(b) is int:
                    v = a * b
                    if M0 <= v <= M1:
                        return v
                    raise KirError("Whole number overflow (the result is too big).")
                return binop("*", a, b)
            return mul
        if op == "%":
            def mod(fr):
                a, b = l(fr), r(fr)
                if type(a) is int and type(b) is int and b > 0:
                    return a % b
                return binop("%", a, b)
            return mod
        return lambda fr: binop(op, l(fr), r(fr))

    def c_cmp(self, op, l, r):
        import operator
        pyop = {"==": operator.eq, "!=": operator.ne, ">": operator.gt,
                "<": operator.lt, ">=": operator.ge, "<=": operator.le}[op]

        def cmp(fr):
            a, b = l(fr), r(fr)
            ta, tb = type(a), type(b)
            if ta is tb and ta in (int, float, str):
                return pyop(a, b)
            return compare(op, a, b)
        return cmp

    def c_call(self, path, arg_fns):
        if len(path) == 2:
            f = MODULE_FUNCS[tuple(path)]
            return lambda fr: f(*[a(fr) for a in arg_fns])
        name = path[0]
        if name in BUILTIN_FUNCS:
            f = BUILTIN_FUNCS[name]
            if len(arg_fns) == 1:
                a0 = arg_fns[0]
                return lambda fr: f(a0(fr))
            return lambda fr: f(*[a(fr) for a in arg_fns])
        call = self.user_call(name)
        if len(arg_fns) == 1:
            a0 = arg_fns[0]
            return lambda fr: call([a0(fr)])
        return lambda fr: call([a(fr) for a in arg_fns])

    def user_call(self, name):
        """Returns call(args) for a user function; the body is compiled on first use."""
        state = {}

        def call(args):
            fn = state.get("fn")
            if fn is None:
                fn = state["fn"] = self.build_function(name)
            return fn(args)
        return call

    def build_function(self, name):
        params, needs, body_ast, line = self.funcs[name]
        body = self.body_fn(body_ast)
        checks = [(self.cond_fn(c), text) for c, text in needs]
        n = len(params)

        def run(args):
            if len(args) != n:
                raise KirError(args_error(name, n, len(args)))
            frame = Frame({p: (copy_value(a) if type(a) is list else a) for p, a in zip(params, args)})
            for check, text in checks:
                try:
                    ok = check(frame)
                except KirError as e:
                    if e.line is None:
                        e.line = line
                    raise
                if not ok:
                    if not params:
                        raise KirError(f"{name}() needs {text}.", line)
                    shown = ", ".join(f"{p} = {fmt(a, True)}" for p, a in zip(params, args))
                    raise KirError(f"{name}() needs {text}, but it was called with {shown}.", line)
            try:
                body(frame)
            except ReturnSignal as r:
                return 0 if r.value is None else r.value
            return 0
        return run


def run_file(path, check=True):
    with open(path, "r", encoding="utf-8") as f:
        code = f.read()
    program = load_program(code)
    if check:
        # Type-check the whole program first (the same checker the compiler uses),
        # so mistakes are reported before anything runs, and every program that
        # runs here also compiles.
        from compiler import Compiler
        Compiler(program).generate()
    Interpreter(program).run()


def main(argv):
    if len(argv) < 2:
        print("Usage: python interpreter.py file.kir")
        return 1
    sys.setrecursionlimit(200000)
    threading.stack_size(255 * 1024 * 1024)   # deep recursion needs a big stack
    status = [0]

    def target():
        try:
            run_file(argv[1])
        except KirError as e:
            sys.stdout.flush()
            print(e, file=sys.stderr)
            status[0] = 1
        except RecursionError:
            sys.stdout.flush()
            print("Error: Too much recursion (a function keeps calling itself).", file=sys.stderr)
            status[0] = 1
        except FileNotFoundError:
            print(f"Error: File '{argv[1]}' not found.", file=sys.stderr)
            status[0] = 1

    t = threading.Thread(target=target)
    t.start()
    threading.stack_size(16 * 1024 * 1024)    # worker threads for parallel / |>>
    t.join()
    return status[0]


if __name__ == "__main__":
    sys.exit(main(sys.argv))
