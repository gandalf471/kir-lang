"""kIr. command line.

  python kir.py run   file.kir        run with the interpreter (starts instantly)
  python kir.py build file.kir        compile to a native executable through Rust
  python kir.py build file.kir --run  compile, then run it
  python kir.py check file.kir        type-check the whole program without running it
  python kir.py repl                  interactive prompt
  python kir.py test [--compiler]     run the test suite
"""
import os
import sys
import subprocess
import threading

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from lexer import Lexer, KirError                      # noqa: E402
from kparser import Parser, Program, check_body, check_expr, line_of   # noqa: E402
import interpreter                                       # noqa: E402
import compiler                                          # noqa: E402

VERSION = "1.0.0"

USAGE = f"""kIr. {VERSION}

Usage:
  kir run <file.kir>             Run with the interpreter (starts instantly)
  kir build <file.kir> [--run]   Compile to a native executable (needs Rust)
          [-o <exe>] [--rust <file.rs>]
  kir check <file.kir>           Find type errors in the whole program without running it
  kir repl                       Interactive prompt
  kir test [--compiler]          Run the test suite
  kir help                       Show this help
"""


def need_file(argv):
    if len(argv) < 3:
        print("Error: give a .kir file.\n")
        print(USAGE)
        return None
    if not os.path.exists(argv[2]):
        print(f"Error: File '{argv[2]}' not found.", file=sys.stderr)
        return None
    return argv[2]


def option(argv, name):
    if name in argv:
        i = argv.index(name)
        if i + 1 < len(argv):
            return argv[i + 1]
    return None


def cmd_build(argv):
    path = need_file(argv)
    if path is None:
        return 1
    try:
        exe = compiler.build(path, exe_path=option(argv, "-o"), keep_rust=option(argv, "--rust"))
    except KirError as e:
        print(e, file=sys.stderr)
        return 1
    if "--run" in argv:
        sys.stdout.flush()
        return subprocess.call([exe])
    print(f"Built {exe}")
    return 0


def cmd_check(argv):
    path = need_file(argv)
    if path is None:
        return 1
    try:
        compiler.compile_file(path)
    except KirError as e:
        print(e, file=sys.stderr)
        return 1
    print(f"{path}: no errors found.")
    return 0


# ------------------------------------------------------------------ REPL

def balanced(text):
    depth = 0
    in_str = False
    prev = ""
    for c in text:
        if c == '"' and prev != "\\":
            in_str = not in_str
        elif not in_str:
            if c in "{([":
                depth += 1
            elif c in "})]":
                depth -= 1
        prev = c
    return depth <= 0 and not in_str


def repl():
    print(f"kIr. {VERSION} interactive prompt. Type an expression or a statement. 'exit' quits.")
    empty = Program([])
    interp = interpreter.Interpreter(empty)
    frame = interpreter.Frame(is_main=True)
    while True:
        try:
            chunk = input("kir> ")
            while not balanced(chunk):
                chunk += "\n" + input("...> ")
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if chunk.strip() in ("exit", "quit"):
            return 0
        if not chunk.strip():
            continue
        try:
            tokens = Lexer(chunk).tokenize()
            # A bare expression: show its value.
            p = Parser(tokens)
            try:
                node = p.parse_expr()
                is_expr = p.i == len(tokens) and tokens[0][0] not in ("print",)
            except KirError:
                is_expr = False
            if is_expr:
                check_expr(node, 1, interp.funcs)
                v = interp.ev(node, frame)
                if isinstance(v, interpreter.Maybe):
                    v = "(missing)" if v.value is None else interpreter.fmt(v.value, True) + "   (maybe: use ?? to open it)"
                    print(v)
                elif v is not None:
                    print(interpreter.fmt(v, True))
                continue
            stmts = Parser(tokens).parse_program()
            for st in stmts:
                if st[0] == "def":
                    interp.funcs[st[1]] = (st[2], st[3], st[4], line_of(st))
            body = [st for st in stmts if st[0] != "def"]
            check_body(body, False, interp.funcs)
            interp.exec_body(body, frame)
        except KirError as e:
            print(e)
        except interpreter.ReturnSignal:
            pass
        except RecursionError:
            print("Error: Too much recursion (a function keeps calling itself).")


def main(argv):
    if len(argv) < 2 or argv[1] in ("help", "-h", "--help"):
        print(USAGE)
        return 0
    cmd = argv[1]
    if cmd in ("version", "--version"):
        print(f"kIr. {VERSION}")
        return 0
    if cmd == "run":
        path = need_file(argv)
        return 1 if path is None else interpreter.main([argv[0], path])
    if cmd == "build":
        return cmd_build(argv)
    if cmd == "check":
        return cmd_check(argv)
    if cmd == "repl":
        sys.setrecursionlimit(20000)
        return repl()
    if cmd == "test":
        return subprocess.call([sys.executable, os.path.join(ROOT, "run_tests.py")] + argv[2:])
    print(f"Error: unknown command '{cmd}'.\n")
    print(USAGE)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
