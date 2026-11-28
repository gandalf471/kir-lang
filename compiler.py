"""kIr. -> Rust compiler with full type inference.

Pipeline:  lexer -> kparser (shared AST + checks) -> type inference -> Rust -> rustc -O

Types:     whole number (i64), decimal number (f64), text (String), true/false (bool),
           list (Vec<T>) and "maybe" values (Option<T>) that must be opened with `??`.

You never write a type. Each function is specialized for the argument types it is
called with (calling add(1, 2) and add("a", "b") creates two Rust functions).
"""
import os
import sys
import shutil
import tempfile
import subprocess

from lexer import KirError
from kparser import load_program, line_of
import interpreter

INT, FLOAT, STR, BOOL, UNIT = "int", "float", "str", "bool", "unit"


def arr(t): return ("arr", t)
def opt(t): return ("opt", t)
def is_arr(t): return isinstance(t, tuple) and t[0] == "arr"
def is_opt(t): return isinstance(t, tuple) and t[0] == "opt"
def numeric(t): return t in (INT, FLOAT)


def type_name(t):
    if t == INT: return "whole number"
    if t == FLOAT: return "decimal number"
    if t == STR: return "text"
    if t == BOOL: return "true/false"
    if t == UNIT: return "nothing"
    if is_arr(t): return "list"
    if is_opt(t): return "maybe-missing value"
    return "unknown"


def type_tag(t):
    if t in (INT, FLOAT, STR, BOOL):
        return t[0]
    if is_arr(t): return "l" + type_tag(t[1])
    return "x"


def rust_type(t):
    if t == INT: return "i64"
    if t == FLOAT: return "f64"
    if t == STR: return "String"
    if t == BOOL: return "bool"
    if is_arr(t):
        if t[1] is None:
            raise KirError("The type of an empty list's items is unknown. Put at least one value in it.")
        return f"Vec<{rust_type(t[1])}>"
    raise KirError(f"A {type_name(t)} can't be stored in a variable.")


def join(a, b):
    if a is None: return b
    if b is None: return a
    if a == b: return a
    if {a, b} == {INT, FLOAT}: return FLOAT
    if is_arr(a) and is_arr(b):
        if a[1] is None: return b
        if b[1] is None: return a
        return arr(join(a[1], b[1]))
    raise KirError(f"Type mismatch: a {type_name(a)} and a {type_name(b)} can't be used in the same place.")


def strict_join(old, new, msg):
    """Variables and return values keep one type. Mixing whole and decimal numbers
    is reported instead of silently converting, so both engines print the same."""
    if old is None or old == new:
        return new
    if is_arr(old) and is_arr(new) and (old[1] is None or new[1] is None):
        return join(old, new)
    text = msg.format(old=type_name(old), new=type_name(new))
    if {old, new} == {INT, FLOAT} or (is_arr(old) and is_arr(new)):
        text += " Write 0.0 instead of 0 (or 1.0 instead of 1) to make it a decimal number from the start."
    raise KirError(text)


def rust_str(s):
    out = s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")
    return f'"{out}"'


OVERFLOW = rust_str("Whole number overflow (the result is too big).")
MISSING = "This value may be missing. Add a default with ?? (for example: ... ?? 0)."

PRELUDE = r'''#![allow(unused_mut, unused_variables, unused_parens, unreachable_code, unused_assignments,
         non_upper_case_globals, dead_code, unreachable_patterns, unused_braces, non_snake_case,
         clippy::all)]
use std::io::Write;

fn kfail(msg: &str, line: i64) -> ! {
    std::io::stdout().flush().ok();
    eprintln!("Error on line {}: {}", line, msg);
    std::process::exit(1);
}
fn kget<T: Clone>(v: &[T], i: i64, line: i64) -> T {
    if i >= 0 && (i as usize) < v.len() { return v[i as usize].clone(); }
    kfail(&format!("Index {} is out of range (the list has {} items). Use ?? to give a default, for example: list[i] ?? 0.", i, v.len()), line)
}
fn kget_opt<T: Clone>(v: &[T], i: i64) -> Option<T> {
    if i >= 0 && (i as usize) < v.len() { Some(v[i as usize].clone()) } else { None }
}
fn kset<T>(v: &mut Vec<T>, i: i64, x: T, line: i64) {
    if i >= 0 && (i as usize) < v.len() { v[i as usize] = x; return; }
    kfail(&format!("Index {} is out of range (the list has {} items).", i, v.len()), line)
}
fn kdiv(a: f64, b: f64, line: i64) -> f64 { if b == 0.0 { kfail("Division by zero.", line) } a / b }
fn kmodi(a: i64, b: i64, line: i64) -> i64 { if b == 0 { kfail("Modulo by zero.", line) } a.rem_euclid(b) }
fn kmodf(a: f64, b: f64, line: i64) -> f64 { if b == 0.0 { kfail("Modulo by zero.", line) } a.rem_euclid(b) }
fn kpow(a: i64, b: i64, line: i64) -> i64 {
    if b < 0 { kfail("A whole number can't be raised to a negative power. Use a decimal base, for example 2.0 ** -1.", line) }
    match u32::try_from(b).ok().and_then(|e| a.checked_pow(e)) { Some(v) => v, None => kfail("Whole number overflow (the result is too big).", line) }
}
fn ksqrt(x: f64, line: i64) -> f64 { if x < 0.0 { kfail("sqrt() of a negative number.", line) } x.sqrt() }
fn ksplit(s: &str, sep: &str, line: i64) -> Vec<String> {
    if sep.is_empty() { kfail("split() needs a non-empty separator.", line) }
    s.split(sep).map(|x| x.to_string()).collect()
}
fn kchars(s: &str) -> Vec<String> { s.chars().map(|c| c.to_string()).collect() }
fn krandom(lo: i64, hi: i64, line: i64) -> i64 {
    use std::sync::atomic::{AtomicU64, Ordering};
    static SEED: AtomicU64 = AtomicU64::new(0);
    if lo > hi { kfail("random(lo, hi) needs lo <= hi.", line) }
    let mut x = SEED.load(Ordering::Relaxed);
    if x == 0 {
        x = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_nanos() as u64).unwrap_or(7) | 1;
    }
    x ^= x << 13; x ^= x >> 7; x ^= x << 17;
    SEED.store(x, Ordering::Relaxed);
    let span = (hi.wrapping_sub(lo) as u64).wrapping_add(1);
    if span == 0 { return x as i64; }
    lo.wrapping_add((x % span) as i64)
}
fn kms() -> i64 {
    std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_millis() as i64).unwrap_or(0)
}
fn kinput(prompt: String) -> String {
    print!("{}", prompt);
    std::io::stdout().flush().ok();
    let mut line = String::new();
    std::io::stdin().read_line(&mut line).ok();
    line.trim_end_matches(|c| c == '\n' || c == '\r').to_string()
}
fn kwrite(path: &str, text: String, append: bool, line: i64) {
    let r = if append {
        std::fs::OpenOptions::new().create(true).append(true).open(path).and_then(|mut f| f.write_all(text.as_bytes()))
    } else {
        std::fs::write(path, text)
    };
    if r.is_err() { kfail(&format!("Could not write to '{}'.", path), line) }
}
const KSTACK: usize = 64 << 20;
fn kpmap<T: Sync, R: Send>(v: &[T], f: impl Fn(&T) -> R + Sync) -> Vec<R> {
    let n = std::thread::available_parallelism().map(|n| n.get()).unwrap_or(4);
    if v.len() < 2 || n < 2 { return v.iter().map(|x| f(x)).collect(); }
    let chunk = (v.len() / (n * 8)).max(1);
    let chunks: Vec<&[T]> = v.chunks(chunk).collect();
    let next = std::sync::atomic::AtomicUsize::new(0);
    let (f, chunks, next) = (&f, &chunks, &next);
    let mut parts: Vec<(usize, Vec<R>)> = std::thread::scope(|s| {
        let hs: Vec<_> = (0..n.min(chunks.len())).map(|_| {
            std::thread::Builder::new().stack_size(KSTACK).spawn_scoped(s, move || {
                let mut mine = Vec::new();
                loop {
                    let i = next.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
                    if i >= chunks.len() { break; }
                    mine.push((i, chunks[i].iter().map(|x| f(x)).collect::<Vec<R>>()));
                }
                mine
            }).unwrap()
        }).collect();
        hs.into_iter().flat_map(|h| h.join().unwrap()).collect()
    });
    parts.sort_by_key(|p| p.0);
    parts.into_iter().flat_map(|p| p.1).collect()
}
'''


class Scope:
    def __init__(self, params=None):
        self.params = dict(params or {})
        self.vars = dict(self.params)
        self.declared = set(self.params)
        self.fixed = set()


class Spec:
    """One function specialized for one combination of argument types."""

    def __init__(self, name, ptypes, params, needs, body, line):
        self.name = name
        self.ptypes = tuple(ptypes)
        self.param_names = params
        self.needs = needs
        self.body = body
        self.line = line
        self.scope = Scope(dict(zip(params, ptypes)))
        self.ret = None
        self.rust_name = f"f_{name}_" + "".join(type_tag(t) for t in ptypes)
        self.has_return = contains_return(body)


def contains_return(body):
    for st in body:
        k = st[0]
        if k == "return" and st[1] is not None:
            return True
        if k == "if" and (contains_return(st[2]) or (st[3] and contains_return(st[3]))):
            return True
        if k in ("while", "repeat") and contains_return(st[2]):
            return True
        if k == "each" and contains_return(st[3]):
            return True
        if k == "match" and any(contains_return(b) for _, b in st[2]):
            return True
    return False


class Compiler:
    def __init__(self, program):
        self.program = program
        self.funcs = program.funcs
        self.consts = {}          # name -> (type, rust literal)
        self.specs = {}
        self.spec_order = []
        self.main = Scope()
        self.line = 0
        self.tmp = 0

    def fresh(self, base):
        self.tmp += 1
        return f"__{base}{self.tmp}"

    # ------------------------------------------------------------------ constants
    def eval_consts(self):
        it = interpreter.Interpreter(self.program)
        for name, expr, line in self.program.consts:
            try:
                v = it.val(expr, interpreter.Frame())
            except KirError as e:
                if e.line is None:
                    e.line = line
                raise
            it.consts[name] = v
            if isinstance(v, bool):
                self.consts[name] = (BOOL, "true" if v else "false")
            elif isinstance(v, int):
                if not -2 ** 63 <= v < 2 ** 63:
                    raise KirError("Whole number overflow (the result is too big).", line)
                self.consts[name] = (INT, f"{v}i64")
            elif isinstance(v, float):
                lit = repr(v)
                if lit in ("inf", "-inf", "nan"):
                    lit = {"inf": "f64::INFINITY", "-inf": "f64::NEG_INFINITY", "nan": "f64::NAN"}[lit]
                else:
                    lit += "f64"
                self.consts[name] = (FLOAT, lit)
            else:
                self.consts[name] = (STR, rust_str(v))

    # ------------------------------------------------------------------ type inference
    def analyze(self):
        self.eval_consts()
        for _ in range(12):
            changed = self.infer_body(self.program.main, self.main, None)
            for spec in list(self.spec_order):
                changed |= self.infer_body(spec.body, spec.scope, spec)
            if not changed:
                break
        for spec in self.spec_order:
            if spec.ret is None:
                if spec.has_return:
                    self.gen_body(spec.body, spec.scope, spec, 0)   # surfaces the real error
                    raise KirError(f"Could not work out what '{spec.name}' returns.", spec.line)
                spec.ret = INT      # a function without a value returns 0, like the interpreter

    def set_var(self, scope, name, t):
        scope.declared.add(name)
        if t is None:
            return False
        if is_opt(t):
            raise KirError(f"'{name}' may be missing a value. Add a default with ?? (for example: ... ?? 0).")
        if t == UNIT:
            raise KirError(f"'{name}' gets no value: the right side returns nothing.")
        if name in scope.fixed or name in self.consts:
            raise KirError(f"Constant '{name}' can't be changed (it was declared with fix).")
        if is_arr(t) and t[1] is None and is_arr(scope.vars.get(name)):
            return False
        old = scope.vars.get(name)
        new = strict_join(old, t, f"'{name}' holds a {{old}}, so it can't also hold a {{new}}.")
        if name in scope.params and new != scope.params[name]:
            raise KirError(f"Parameter '{name}' is a {type_name(scope.params[name])}; "
                           f"it can't become a {type_name(t)} inside the function.")
        if new != old:
            scope.vars[name] = new
            return True
        return False

    def infer_body(self, body, scope, spec):
        changed = False
        for st in body:
            changed |= self.with_line(st, lambda: self.infer_stmt(st, scope, spec))
        return changed

    def with_line(self, st, fn):
        prev = self.line
        self.line = line_of(st)
        try:
            return fn()
        except KirError as e:
            if e.line is None:
                e.line = self.line
            raise
        finally:
            self.line = prev

    def infer_stmt(self, st, scope, spec):
        k = st[0]
        if k == "assign":
            return self.set_var(scope, st[1], self.type_of(st[2], scope))
        if k == "fix":
            scope.fixed.discard(st[1])
            ch = self.set_var(scope, st[1], self.type_of(st[2], scope))
            scope.fixed.add(st[1])
            return ch
        if k == "aug":
            name, op = st[1], st[2]
            if name in self.consts or name in scope.fixed:
                raise KirError(f"Constant '{name}' can't be changed (it was declared with fix).")
            if name not in scope.declared:
                raise self.undefined(name)
            t = self.value_type(st[3], scope)
            old = scope.vars.get(name)
            if t is None or old is None:
                return False
            if is_arr(old):
                if op != "+=" or not is_arr(t):
                    raise KirError(f"'{name} {op}' on a list needs a list on the right, for example {name} += [x].")
                return self.set_var(scope, name, join(old, t))
            return self.set_var(scope, name, self.bin_type(op[0], old, t))
        if k == "assign_idx":
            name = st[1]
            it = self.value_type(st[2], scope)
            vt = self.value_type(st[3], scope)
            if name in self.consts or name in scope.fixed:
                raise KirError(f"Constant '{name}' can't be changed (it was declared with fix).")
            if it is not None and it != INT:
                raise KirError(f"A list index must be a whole number, not {type_name(it)}.")
            cur = scope.vars.get(name)
            if cur is None:
                return False
            if not is_arr(cur):
                raise KirError(f"'{name}' is not a list, so it can't be indexed.")
            return self.set_var(scope, name, arr(vt)) if vt is not None else False
        if k == "print":
            self.value_type(st[1], scope)
            return False
        if k == "exprstmt":
            self.type_of(st[1], scope)
            return False
        if k == "if":
            self.cond_type(st[1], scope)
            ch = self.infer_body(st[2], scope, spec)
            if st[3]:
                ch |= self.infer_body(st[3], scope, spec)
            return ch
        if k == "while":
            self.cond_type(st[1], scope)
            return self.infer_body(st[2], scope, spec)
        if k == "repeat":
            t = self.value_type(st[1], scope)
            if t is not None and t != INT:
                raise KirError(f"The repeat count must be a whole number, not {type_name(t)}.")
            return self.infer_body(st[2], scope, spec)
        if k == "each":
            et = self.each_elem_type(st[1], scope)
            ch = self.set_var(scope, st[2], et)
            return ch | self.infer_body(st[3], scope, spec)
        if k == "match":
            t = self.value_type(st[1], scope)
            if t is not None:
                self.check_match(t, st[2])
            ch = False
            for _, body in st[2]:
                ch |= self.infer_body(body, scope, spec)
            return ch
        if k == "parallel":
            ch = False
            for item in st[1]:
                ch |= self.with_line(item, lambda item=item: self.infer_stmt(item, scope, spec))
            return ch
        if k == "return":
            if st[1] is None:
                return False
            t = self.value_type(st[1], scope)
            if spec is None or t is None:
                return False
            new = strict_join(spec.ret, t, f"'{spec.name}' returns a {{old}} in one place and a {{new}} in another.")
            if new != spec.ret:
                spec.ret = new
                return True
            return False
        return False     # break / continue

    def each_elem_type(self, it, scope):
        t = self.value_type(it, scope)
        if t is None:
            return None
        if t == STR:
            return STR
        if is_arr(t):
            return t[1]
        raise KirError(f"'each' needs a list, text or range, not {type_name(t)}.")

    def check_match(self, t, arms):
        if t not in (INT, STR):
            raise KirError(f"match works on whole numbers and text, not {type_name(t)}.")
        for patterns, _ in arms:
            for p in patterns:
                if p[0] in ("int", "range") and t != INT:
                    raise KirError("A number pattern can only match a whole number.")
                if p[0] == "str" and t != STR:
                    raise KirError("A text pattern can only match text.")
                if p[0] == "float":
                    raise KirError("match can't use decimal-number patterns. Use whole numbers or text.")

    def value_type(self, e, scope):
        t = self.type_of(e, scope)
        if is_opt(t):
            raise KirError(MISSING)
        if t == UNIT:
            raise KirError("This expression returns nothing, so it can't be used as a value.")
        return t

    def cond_type(self, e, scope):
        t = self.value_type(e, scope)
        if t is not None and not (t in (BOOL, INT, FLOAT, STR) or is_arr(t)):
            raise KirError(f"A {type_name(t)} can't be used as a condition.")
        return BOOL

    def var_type(self, name, scope):
        if name in scope.vars:
            return scope.vars[name]
        if name in self.consts:
            return self.consts[name][0]
        return None

    def undefined(self, name):
        return KirError(f"Undefined variable '{name}'. (Functions can't see outside variables; "
                        f"pass it as a parameter or make it a global 'fix' constant.)")

    def bin_type(self, op, lt, rt):
        if lt is None or rt is None:
            return None
        if op == "+" and lt == STR and rt == STR:
            return STR
        if op == "+" and is_arr(lt) and is_arr(rt):
            return join(lt, rt)
        if not (numeric(lt) and numeric(rt)):
            raise KirError(f"'{op}' can't be used on {type_name(lt)} and {type_name(rt)}.")
        if op == "/":
            return FLOAT
        return INT if (lt == INT and rt == INT) else FLOAT

    def cmp_check(self, op, lt, rt):
        ok = (numeric(lt) and numeric(rt)) or (lt == STR and rt == STR)
        if op in ("==", "!="):
            ok = ok or (lt == BOOL and rt == BOOL) or (is_arr(lt) and is_arr(rt))
        if not ok:
            raise KirError(f"'{op}' can't compare {type_name(lt)} with {type_name(rt)}.")
        if is_arr(lt):
            join(lt, rt)

    def type_of(self, e, scope):
        k = e[0]
        if k == "int": return INT
        if k == "float": return FLOAT
        if k == "bool": return BOOL
        if k == "str": return STR
        if k == "fstr":
            for kind, v in e[1]:
                if kind == "expr":
                    self.value_type(v, scope)
            return STR
        if k == "var":
            return self.var_type(e[1], scope)
        if k == "arr":
            elem = None
            for item in e[1]:
                t = self.value_type(item, scope)
                if t is None:
                    return None
                elem = join(elem, t)
            return arr(elem)
        if k == "range":
            for b, what in ((e[1], "A range start"), (e[2], "A range end")):
                t = self.value_type(b, scope)
                if t is not None and t != INT:
                    raise KirError(f"{what} must be a whole number, not {type_name(t)}.")
            return arr(INT)
        if k == "index":
            bt = self.value_type(e[1], scope)
            it = self.value_type(e[2], scope)
            if it is not None and it != INT:
                raise KirError(f"A list index must be a whole number, not {type_name(it)}.")
            if bt is None:
                return None
            if not is_arr(bt):
                raise KirError(f"Only lists can be indexed, not {type_name(bt)}.")
            return bt[1]
        if k == "neg":
            t = self.value_type(e[1], scope)
            if t is not None and not numeric(t):
                raise KirError(f"'-' can't be used on {type_name(t)}.")
            return t
        if k == "not":
            self.cond_type(e[1], scope)
            return BOOL
        if k == "bin":
            return self.bin_type(e[1], self.value_type(e[2], scope), self.value_type(e[3], scope))
        if k == "cmp":
            lt = self.value_type(e[2], scope)
            rt = self.value_type(e[3], scope)
            if lt is not None and rt is not None:
                self.cmp_check(e[1], lt, rt)
            return BOOL
        if k == "logic":
            self.cond_type(e[2], scope)
            self.cond_type(e[3], scope)
            return BOOL
        if k == "fallback":
            rt = self.value_type(e[2], scope)
            if e[1][0] == "index":
                lt = self.type_of(e[1], scope)
                return None if (lt is None or rt is None) else join(lt, rt)
            lt = self.type_of(e[1], scope)
            if lt is None or rt is None:
                return None
            if is_opt(lt):
                return join(lt[1], rt)
            return lt
        if k == "call":
            return self.call_type(e[1], [self.value_type(a, scope) for a in e[2]])
        if k == "pipe":
            return self.call_type([e[2]], [self.value_type(e[1], scope)])
        if k in ("pmap", "filter"):
            lt = self.value_type(e[1], scope)
            if lt is None:
                return None
            op = "|>>" if k == "pmap" else "|?"
            if lt == STR:
                lt = arr(STR)
            if not is_arr(lt):
                raise KirError(f"'{op}' needs a list on its left, not {type_name(lt)}.")
            if lt[1] is None:
                return lt
            rt = self.call_type([e[2]], [lt[1]])
            if rt is None:
                return None
            if is_opt(rt):
                raise KirError(f"'{e[2]}' may return a missing value, so it can't be used with '|>>' or '|?'. "
                               f"Wrap it in a function that uses ??.")
            if k == "filter":
                return lt
            rust_type(rt)
            return arr(rt)
        if k == "input":
            self.value_type(e[1], scope)
            return STR
        raise KirError(f"Unknown expression '{k}'.")

    def call_type(self, path, ts):
        if len(path) == 2:
            key = tuple(path)
            if key == ("file", "read"):
                self.need(ts[0], STR, "file.read()")
                return opt(STR)
            if key in (("file", "write"), ("file", "append")):
                self.need(ts[0], STR, f"file.{path[1]}()")
                return UNIT
            if key == ("time", "ms"):
                return INT
            if key == ("time", "sleep"):
                self.need_numeric(ts[0], "time.sleep()")
                return UNIT
        name = path[0]
        if any(t is None for t in ts):
            return None
        if name in ("int", "float"):
            t = ts[0]
            if numeric(t): return INT if name == "int" else FLOAT
            if t == STR: return opt(INT if name == "int" else FLOAT)
            raise KirError(f"{name}() can't convert {type_name(t)}.")
        if name == "str":
            return STR
        if name == "len":
            if ts[0] == STR or is_arr(ts[0]):
                return INT
            raise KirError(f"len() needs text or a list, not {type_name(ts[0])}.")
        if name == "abs":
            self.need_numeric(ts[0], "abs()")
            return ts[0]
        if name == "sqrt":
            self.need_numeric(ts[0], "sqrt()")
            return FLOAT
        if name in ("min", "max"):
            self.need_numeric(ts[0], f"{name}()")
            self.need_numeric(ts[1], f"{name}()")
            return INT if ts[0] == ts[1] == INT else FLOAT
        if name == "sum":
            t = ts[0]
            if is_arr(t) and (t[1] is None or numeric(t[1])):
                return t[1] or INT
            raise KirError(f"sum() needs a list of numbers, not {type_name(t)}.")
        if name in ("upper", "lower", "trim"):
            self.need(ts[0], STR, f"{name}()")
            return STR
        if name == "split":
            self.need(ts[0], STR, "split()")
            self.need(ts[1], STR, "split()")
            return arr(STR)
        if name == "join":
            if not is_arr(ts[0]):
                raise KirError(f"join() needs a list, not {type_name(ts[0])}.")
            self.need(ts[1], STR, "join()")
            return STR
        if name == "contains":
            if ts[0] == STR:
                self.need(ts[1], STR, "contains()")
            elif is_arr(ts[0]):
                if ts[0][1] is not None:
                    join(ts[0][1], ts[1])
            else:
                raise KirError(f"contains() needs text or a list, not {type_name(ts[0])}.")
            return BOOL
        if name == "random":
            for t, w in ((ts[0], "random()'s lower bound"), (ts[1], "random()'s upper bound")):
                if t != INT:
                    raise KirError(f"{w} must be a whole number, not {type_name(t)}.")
            return INT
        return self.get_spec(name, tuple(ts)).ret

    def need(self, got, want, what):
        if got is not None and got != want:
            raise KirError(f"{what} needs {type_name(want)}, not {type_name(got)}.")

    def need_numeric(self, got, what):
        if got is not None and not numeric(got):
            raise KirError(f"{what} needs a number, not {type_name(got)}.")

    def get_spec(self, name, types):
        key = (name, types)
        if key in self.specs:
            return self.specs[key]
        params, needs, body, line = self.funcs[name]
        for t in types:
            if is_arr(t) and t[1] is None:
                raise KirError(f"An empty list [] can't be passed to '{name}' because its item type is unknown.")
        spec = Spec(name, types, params, needs, body, line)
        self.specs[key] = spec
        self.spec_order.append(spec)
        prev = self.line
        self.line = line
        try:
            for cond, _ in needs:
                self.cond_type(cond, spec.scope)
        except KirError as e:
            if e.line is None:
                e.line = line
            raise
        finally:
            self.line = prev
        self.infer_body(body, spec.scope, spec)
        return spec

    # ------------------------------------------------------------------ Rust code generation
    def coerce(self, code, frm, to):
        if frm == to or to is None:
            return code
        if frm == INT and to == FLOAT:
            return f"({code} as f64)"
        if is_arr(frm) and is_arr(to):
            if frm[1] is None or frm[1] == to[1]:
                return code
            if frm[1] == INT and to[1] == FLOAT:
                return f"({code}).into_iter().map(|x| x as f64).collect::<Vec<f64>>()"
        raise KirError(f"A {type_name(frm)} can't be used where a {type_name(to)} is needed.")

    def gen_v(self, e, scope, expect=None):
        code, t = self.gen(e, scope, expect)
        if is_opt(t):
            raise KirError(MISSING)
        if t == UNIT:
            raise KirError("This expression returns nothing, so it can't be used as a value.")
        return code, t

    def truth(self, code, t):
        if t == BOOL: return code
        if t == INT: return f"({code} != 0)"
        if t == FLOAT: return f"({code} != 0.0)"
        return f"(!({code}).is_empty())"

    def gen_cond(self, e, scope):
        code, t = self.gen_v(e, scope)
        return self.truth(code, t)

    def to_text(self, code, t):
        if t == STR: return code
        if t in (INT, BOOL): return f"({code}).to_string()"
        return f"format!(\"{{:?}}\", {code})"

    def borrow(self, e, scope):
        """A cheap reference to a list (no copy when it is a plain variable)."""
        if e[0] == "var" and e[1] in scope.vars:
            return f"&k_{e[1]}", scope.vars[e[1]]
        c, t = self.gen_v(e, scope)
        return f"&({c})", t

    def gen(self, e, scope, expect=None):
        k = e[0]
        L = self.line
        if k == "int":
            return f"{e[1]}i64", INT
        if k == "float":
            return f"{float(e[1])!r}f64", FLOAT
        if k == "bool":
            return ("true" if e[1] else "false"), BOOL
        if k == "str":
            return f"String::from({rust_str(e[1])})", STR
        if k == "fstr":
            fmt, args = "", []
            for kind, v in e[1]:
                if kind == "lit":
                    fmt += v.replace("{", "{{").replace("}", "}}")
                else:
                    c, t = self.gen_v(v, scope)
                    fmt += "{:?}" if (t == FLOAT or is_arr(t)) else "{}"
                    args.append(c)
            return f"format!({rust_str(fmt)}" + "".join(", " + a for a in args) + ")", STR
        if k == "var":
            name = e[1]
            if name in scope.vars:
                t = scope.vars[name]
                return (f"k_{name}.clone()" if (t == STR or is_arr(t)) else f"k_{name}"), t
            if name in self.consts:
                t, _ = self.consts[name]
                return (f"String::from(C_{name})" if t == STR else f"C_{name}"), t
            raise self.undefined(name)
        if k == "arr":
            items = [self.gen_v(x, scope) for x in e[1]]
            if not items:
                return "Vec::new()", arr(expect[1] if is_arr(expect) else None)
            elem = None
            for _, t in items:
                elem = join(elem, t)
            if is_arr(expect) and expect[1] is not None:
                elem = join(elem, expect[1])
            return "vec![" + ", ".join(self.coerce(c, t, elem) for c, t in items) + "]", arr(elem)
        if k == "range":
            a, _ = self.gen_v(e[1], scope)
            b, _ = self.gen_v(e[2], scope)
            return f"(({a})..=({b})).collect::<Vec<i64>>()", arr(INT)
        if k == "index":
            base, bt = self.borrow(e[1], scope)
            if not is_arr(bt):
                raise KirError(f"Only lists can be indexed, not {type_name(bt)}.")
            ic, _ = self.gen_v(e[2], scope)
            return f"kget({base}, {ic}, {L})", bt[1]
        if k == "neg":
            c, t = self.gen_v(e[1], scope)
            if t == INT:
                return f"({c}).checked_neg().unwrap_or_else(|| kfail({OVERFLOW}, {L}))", INT
            return f"(-{c})", t
        if k == "not":
            return f"(!{self.gen_cond(e[1], scope)})", BOOL
        if k == "bin":
            return self.gen_bin(e[1], self.gen_v(e[2], scope), self.gen_v(e[3], scope))
        if k == "cmp":
            lc, lt = self.gen_v(e[2], scope)
            rc, rt = self.gen_v(e[3], scope)
            self.cmp_check(e[1], lt, rt)
            if lt != rt:
                t = join(lt, rt)
                lc, rc = self.coerce(lc, lt, t), self.coerce(rc, rt, t)
            return f"({lc} {e[1]} {rc})", BOOL
        if k == "logic":
            l = self.gen_cond(e[2], scope)
            r = self.gen_cond(e[3], scope)
            return f"({l} {dict(zip(('and', 'or', 'oft'), ('&&', '||', '^')))[e[1]]} {r})", BOOL
        if k == "fallback":
            rc, rt = self.gen_v(e[2], scope)
            if e[1][0] == "index":
                base, bt = self.borrow(e[1][1], scope)
                if not is_arr(bt):
                    raise KirError(f"Only lists can be indexed, not {type_name(bt)}.")
                ic, _ = self.gen_v(e[1][2], scope)
                left, elem = f"kget_opt({base}, {ic})", bt[1]
            else:
                left, lt = self.gen(e[1], scope)
                if not is_opt(lt):
                    return left, lt
                elem = lt[1]
            t = join(elem, rt)
            if elem != t:
                left = f"({left}).map(|v| v as f64)"
            return f"({left}).unwrap_or_else(|| {self.coerce(rc, rt, t)})", t
        if k == "call":
            return self.gen_call(e[1], [self.gen_v(a, scope) for a in e[2]])
        if k == "pipe":
            return self.gen_call([e[2]], [self.gen_v(e[1], scope)])
        if k in ("pmap", "filter"):
            base, lt = self.borrow(e[1], scope)
            if lt == STR:
                base, lt = f"&kchars({base})", arr(STR)
            if lt[1] is None:
                return "Vec::new()", lt
            call, rt = self.gen_call([e[2]], [("(*__x).clone()", lt[1])])
            if k == "pmap":
                return f"kpmap({base}, |__x| {call})", arr(rt)
            return (f"({base}).iter().filter(|__x| {self.truth(call, rt)}).cloned()"
                    f".collect::<Vec<{rust_type(lt[1])}>>()"), lt
        if k == "input":
            c, t = self.gen_v(e[1], scope)
            return f"kinput({self.to_text(c, t)})", STR
        raise KirError(f"Unknown expression '{k}'.")

    def gen_bin(self, op, left, right):
        (lc, lt), (rc, rt) = left, right
        L = self.line
        t = self.bin_type(op, lt, rt)
        if op == "+" and t == STR:
            return f"({lc} + &({rc}))", STR
        if op == "+" and is_arr(t):
            v = self.fresh("v")
            return f"{{ let mut {v} = {self.coerce(lc, lt, t)}; {v}.extend({self.coerce(rc, rt, t)}); {v} }}", t
        if op == "/":
            return f"kdiv({self.coerce(lc, lt, FLOAT)}, {self.coerce(rc, rt, FLOAT)}, {L})", FLOAT
        if t == INT:
            if op == "**":
                return f"kpow({lc}, {rc}, {L})", INT
            if op == "%":
                return f"kmodi({lc}, {rc}, {L})", INT
            fn = {"+": "checked_add", "-": "checked_sub", "*": "checked_mul"}[op]
            return f"({lc}).{fn}({rc}).unwrap_or_else(|| kfail({OVERFLOW}, {L}))", INT
        a, b = self.coerce(lc, lt, FLOAT), self.coerce(rc, rt, FLOAT)
        if op == "**":
            return f"({a}).powf({b})", FLOAT
        if op == "%":
            return f"kmodf({a}, {b}, {L})", FLOAT
        return f"({a} {op} {b})", FLOAT

    def gen_call(self, path, args):
        L = self.line
        ts = [t for _, t in args]
        rt = self.call_type(path, ts)
        cs = [c for c, _ in args]
        if len(path) == 2:
            key = tuple(path)
            if key == ("file", "read"):
                return f"std::fs::read_to_string(&({cs[0]})).ok()", rt
            if key == ("file", "write"):
                return f"kwrite(&({cs[0]}), {self.to_text(cs[1], ts[1])}, false, {L})", UNIT
            if key == ("file", "append"):
                return f"kwrite(&({cs[0]}), {self.to_text(cs[1], ts[1])}, true, {L})", UNIT
            if key == ("time", "ms"):
                return "kms()", INT
            return f"std::thread::sleep(std::time::Duration::from_millis(({self.coerce(cs[0], ts[0], FLOAT)}).max(0.0) as u64))", UNIT
        name = path[0]
        c = cs[0] if cs else None
        t = ts[0] if ts else None
        if name == "int":
            if t == INT: return c, INT
            if t == FLOAT: return f"({c} as i64)", INT
            return f"({c}).trim().parse::<i64>().ok()", rt
        if name == "float":
            if t == FLOAT: return c, FLOAT
            if t == INT: return f"({c} as f64)", FLOAT
            return f"({c}).trim().parse::<f64>().ok()", rt
        if name == "str":
            return self.to_text(c, t), STR
        if name == "len":
            if t == STR:
                return f"(({c}).chars().count() as i64)", INT
            return f"(({c}).len() as i64)", INT
        if name == "abs":
            if t == INT:
                return f"({c}).checked_abs().unwrap_or_else(|| kfail({OVERFLOW}, {L}))", INT
            return f"({c}).abs()", FLOAT
        if name == "sqrt":
            return f"ksqrt({self.coerce(c, t, FLOAT)}, {L})", FLOAT
        if name in ("min", "max"):
            if rt == INT:
                return f"std::cmp::{name}({cs[0]}, {cs[1]})", INT
            return f"({self.coerce(cs[0], ts[0], FLOAT)}).{name}({self.coerce(cs[1], ts[1], FLOAT)})", FLOAT
        if name == "sum":
            if rt == FLOAT:
                return f"({c}).iter().sum::<f64>()", FLOAT
            return (f"({c}).iter().try_fold(0i64, |a, &b| a.checked_add(b))"
                    f".unwrap_or_else(|| kfail({OVERFLOW}, {L}))"), INT
        if name == "upper":
            return f"({c}).to_uppercase()", STR
        if name == "lower":
            return f"({c}).to_lowercase()", STR
        if name == "trim":
            return f"({c}).trim().to_string()", STR
        if name == "split":
            return f"ksplit(&({cs[0]}), &({cs[1]}), {L})", rt
        if name == "join":
            elem = t[1] or STR
            return (f"({c}).iter().map(|x| {self.to_text('x.clone()', elem)})"
                    f".collect::<Vec<String>>().join(&({cs[1]}))"), STR
        if name == "contains":
            if t == STR:
                return f"({c}).contains(&({cs[1]}) as &str)", BOOL
            if t[1] is None:
                return f"{{ let _ = {cs[1]}; false }}", BOOL
            elem = join(t[1], ts[1])
            return f"({self.coerce(c, t, arr(elem))}).contains(&{self.coerce(cs[1], ts[1], elem)})", BOOL
        if name == "random":
            return f"krandom({cs[0]}, {cs[1]}, {L})", INT
        spec = self.get_spec(name, tuple(ts))
        parts = [self.coerce(c, t, pt) for (c, t), pt in zip(args, spec.ptypes)]
        return f"{spec.rust_name}({', '.join(parts)})", spec.ret

    def hoist(self, scope, ind):
        return [f"{' ' * ind}let mut k_{name}: {rust_type(t)} = Default::default();"
                for name, t in scope.vars.items() if name not in scope.params]

    def gen_body(self, body, scope, spec, ind):
        out = []
        for st in body:
            out += self.with_line(st, lambda st=st: self.gen_stmt(st, scope, spec, ind))
        return out

    def target_type(self, scope, name, expr):
        t = scope.vars.get(name)
        if t is None:
            self.gen_v(expr, scope)          # reports the real cause (e.g. undefined variable)
            raise KirError(f"Could not work out the type of '{name}'.")
        return t

    def gen_stmt(self, st, scope, spec, ind):
        pad = " " * ind
        k = st[0]
        L = self.line

        if k == "print":
            c, t = self.gen_v(st[1], scope)
            fmt = "{:?}" if (t == FLOAT or is_arr(t)) else "{}"
            return [f'{pad}println!("{fmt}", {c});']

        if k in ("assign", "fix"):
            target = self.target_type(scope, st[1], st[2])
            c, t = self.gen_v(st[2], scope, expect=target)
            return [f"{pad}k_{st[1]} = {self.coerce(c, t, target)};"]

        if k == "aug":
            name, op = st[1], st[2]
            target = self.target_type(scope, name, st[3])
            c, t = self.gen_v(st[3], scope)
            tmp = self.fresh("t")
            if target == STR:
                return [f"{pad}{{ let {tmp} = {c}; k_{name} += &{tmp}; }}"]
            if is_arr(target):
                return [f"{pad}{{ let {tmp} = {self.coerce(c, t, target)}; k_{name}.extend({tmp}); }}"]
            code, rt = self.gen_bin(op[0], (f"k_{name}", target), (tmp, t))
            return [f"{pad}{{ let {tmp} = {c}; k_{name} = {self.coerce(code, rt, target)}; }}"]

        if k == "assign_idx":
            target = scope.vars.get(st[1])
            if not is_arr(target):
                raise KirError(f"'{st[1]}' is not a list, so it can't be indexed.")
            ic, _ = self.gen_v(st[2], scope)
            vc, vt = self.gen_v(st[3], scope)
            tmp = self.fresh("t")
            return [f"{pad}{{ let {tmp} = ({ic}, {self.coerce(vc, vt, target[1])}); "
                    f"kset(&mut k_{st[1]}, {tmp}.0, {tmp}.1, {L}); }}"]

        if k == "exprstmt":
            c, t = self.gen(st[1], scope)
            return [f"{pad}{c};"] if t == UNIT else [f"{pad}let _ = {c};"]

        if k == "if":
            lines = [f"{pad}if {self.gen_cond(st[1], scope)} {{"]
            lines += self.gen_body(st[2], scope, spec, ind + 4)
            if st[3] is not None:
                lines.append(f"{pad}}} else {{")
                lines += self.gen_body(st[3], scope, spec, ind + 4)
            lines.append(f"{pad}}}")
            return lines

        if k == "while":
            return ([f"{pad}while {self.gen_cond(st[1], scope)} {{"]
                    + self.gen_body(st[2], scope, spec, ind + 4) + [f"{pad}}}"])

        if k == "repeat":
            c, _ = self.gen_v(st[1], scope)
            return ([f"{pad}for _ in 0..({c}) {{"]
                    + self.gen_body(st[2], scope, spec, ind + 4) + [f"{pad}}}"])

        if k == "each":
            it, var = st[1], st[2]
            v = self.fresh("e")
            if it[0] == "range":
                a, _ = self.gen_v(it[1], scope)
                b, _ = self.gen_v(it[2], scope)
                head = f"for {v} in ({a})..=({b}) {{"
            else:
                c, t = self.gen_v(it, scope)
                head = f"for {v} in kchars(&({c})) {{" if t == STR else f"for {v} in {c} {{"
            return ([f"{pad}{head}", f"{pad}    k_{var} = {v};"]
                    + self.gen_body(st[3], scope, spec, ind + 4) + [f"{pad}}}"])

        if k == "match":
            sc, t = self.gen_v(st[1], scope)
            self.check_match(t, st[2])
            lines = [f"{pad}match {'(' + sc + ').as_str()' if t == STR else sc} {{"]
            has_wild = False
            for patterns, body in st[2]:
                pats = []
                for p in patterns:
                    if p[0] == "wild":
                        has_wild = True
                        pats.append("_")
                    elif p[0] == "int":
                        pats.append(f"{p[1]}i64")
                    elif p[0] == "range":
                        pats.append(f"{p[1]}i64..={p[2]}i64")
                    else:
                        pats.append(rust_str(p[1]))
                lines.append(f"{pad}    {' | '.join(pats)} => {{")
                lines += self.gen_body(body, scope, spec, ind + 8)
                lines.append(f"{pad}    }}")
            if not has_wild:
                lines.append(f"{pad}    _ => {{}}")
            lines.append(f"{pad}}}")
            return lines

        if k == "parallel":
            return self.gen_parallel(st, scope, pad)

        if k == "break":
            return [f"{pad}break;"]
        if k == "continue":
            return [f"{pad}continue;"]

        if k == "return":
            if spec is None:
                return [f"{pad}return;"]
            if st[1] is None:
                return [f"{pad}return Default::default();"]
            c, t = self.gen_v(st[1], scope)
            return [f"{pad}return {self.coerce(c, t, spec.ret)};"]

        raise KirError(f"Unknown statement '{k}'.")

    def gen_parallel(self, st, scope, pad):
        spawns, joins, assigns = [], [], []
        r = self.fresh("r")
        for n, item in enumerate(st[1]):
            def one(item=item, n=n):
                if item[0] == "assign":
                    target = self.target_type(scope, item[1], item[2])
                    c, t = self.gen_v(item[2], scope, expect=target)
                    assigns.append(f"{pad}    k_{item[1]} = {r}.{n};")
                    return self.coerce(c, t, target)
                c, _ = self.gen(item[1], scope)
                return f"{{ let _ = {c}; }}"
            code = self.with_line(item, one)
            spawns.append(f"{pad}        let h{n} = std::thread::Builder::new().stack_size(KSTACK)"
                          f".spawn_scoped(s, || {code}).unwrap();")
            joins.append(f"h{n}.join().unwrap()")
        return ([f"{pad}{{", f"{pad}    let {r} = std::thread::scope(|s| {{"] + spawns
                + [f"{pad}        ({', '.join(joins)},)", f"{pad}    }});"] + assigns + [f"{pad}}}"])

    def gen_needs(self, spec):
        lines = []
        prev = self.line
        self.line = spec.line
        try:
            for cond, text in spec.needs:
                c = self.gen_cond(cond, spec.scope)
                if spec.param_names:
                    shown = ", ".join(f"{p} = {{:?}}" for p in spec.param_names)
                    args = "".join(f", k_{p}" for p in spec.param_names)
                    msg = f"format!({rust_str(spec.name + '() needs ' + text.replace('{', '{{').replace('}', '}}') + ', but it was called with ' + shown + '.')}{args})"
                else:
                    msg = f"String::from({rust_str(spec.name + '() needs ' + text + '.')})"
                lines.append(f"    if !{c} {{ kfail(&{msg}, {spec.line}); }}")
        except KirError as e:
            if e.line is None:
                e.line = spec.line
            raise
        finally:
            self.line = prev
        return lines

    def generate(self):
        self.analyze()
        out = [PRELUDE]
        for name, (t, code) in self.consts.items():
            rt = "&str" if t == STR else rust_type(t)
            out.append(f"const C_{name}: {rt} = {code};")
        main_lines = self.hoist(self.main, 4) + self.gen_body(self.program.main, self.main, None, 4)
        done = 0
        while done < len(self.spec_order):     # generating bodies can create new specializations
            spec = self.spec_order[done]
            done += 1
            params = ", ".join(f"mut k_{n}: {rust_type(t)}" for n, t in zip(spec.param_names, spec.ptypes))
            body = (self.gen_needs(spec) + self.hoist(spec.scope, 4)
                    + self.gen_body(spec.body, spec.scope, spec, 4) + ["    Default::default()"])
            out.append(f"fn {spec.rust_name}({params}) -> {rust_type(spec.ret)} {{\n" + "\n".join(body) + "\n}\n")
        out.append("fn kmain() {")
        out += main_lines
        out.append("}\n")
        out.append("fn main() {\n"
                   "    let h = std::thread::Builder::new().stack_size(256 << 20).spawn(kmain).unwrap();\n"
                   "    if h.join().is_err() { std::process::exit(101); }\n"
                   "}")
        return "\n".join(out) + "\n"


def compile_source(code):
    return Compiler(load_program(code)).generate()


def compile_file(path):
    with open(path, "r", encoding="utf-8") as f:
        return compile_source(f.read())


def build(path, exe_path=None, keep_rust=None):
    """Compile a .kir file to a native executable. Returns the executable path."""
    rust_code = compile_file(path)
    if shutil.which("rustc") is None:
        raise KirError("'rustc' was not found. Install Rust from https://rustup.rs and try again.")
    base = os.path.splitext(os.path.basename(path))[0]
    if exe_path is None:
        exe_path = os.path.abspath(base + (".exe" if os.name == "nt" else ""))
    with tempfile.TemporaryDirectory() as tmp:
        rs_path = os.path.join(tmp, base + ".rs")
        with open(rs_path, "w", encoding="utf-8") as f:
            f.write(rust_code)
        if keep_rust:
            shutil.copy(rs_path, keep_rust)
        result = subprocess.run(["rustc", "-O", "--edition", "2021", "-C", "debuginfo=0",
                                 rs_path, "-o", exe_path], capture_output=True, text=True, cwd=tmp)
        if result.returncode != 0:
            raise KirError("Internal compiler error: the generated Rust did not compile.\n" + result.stderr)
    pdb = os.path.splitext(exe_path)[0] + ".pdb"
    if os.path.exists(pdb):
        os.remove(pdb)
    return exe_path


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python compiler.py file.kir")
        sys.exit(1)
    try:
        print(build(sys.argv[1]))
    except KirError as e:
        print(e, file=sys.stderr)
        sys.exit(1)
