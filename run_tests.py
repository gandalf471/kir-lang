"""Runs every tests/*.kir with both engines and compares against tests/*.expected.

The expected file holds everything the program prints; when the program fails,
the error line (printed to stderr) is expected last. A tests/name.input file,
if present, is fed to the program as keyboard input.

  python run_tests.py              interpreter only
  python run_tests.py --compiler   interpreter and compiler (needs rustc)
"""
import os
import sys
import glob
import shutil
import tempfile
import subprocess
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.abspath(__file__))
TESTS = os.path.join(ROOT, "tests")
ENV = dict(os.environ, PYTHONIOENCODING="utf-8")
sys.path.insert(0, ROOT)


def norm(text):
    return "\n".join(line.rstrip() for line in text.replace("\r\n", "\n").strip().split("\n"))


def run(cmd, stdin, cwd):
    r = subprocess.run(cmd, input=stdin, capture_output=True, text=True, encoding="utf-8",
                       env=ENV, cwd=cwd, timeout=120)
    return norm(r.stdout.rstrip("\n") + ("\n" + r.stderr if r.stderr else ""))


def run_interpreter(path, stdin, cwd):
    return run([sys.executable, os.path.join(ROOT, "interpreter.py"), path], stdin, cwd)


def run_compiler(path, stdin, cwd):
    import compiler
    from lexer import KirError
    exe = os.path.join(cwd, "prog" + (".exe" if os.name == "nt" else ""))
    try:
        compiler.build(path, exe_path=exe)
    except KirError as e:
        return norm(str(e))
    return run([exe], stdin, cwd)


def run_one(path, use_compiler):
    name = os.path.splitext(os.path.basename(path))[0]
    with open(os.path.join(TESTS, name + ".expected"), encoding="utf-8") as f:
        expected = norm(f.read())
    stdin = None
    inp = os.path.join(TESTS, name + ".input")
    if os.path.exists(inp):
        with open(inp, encoding="utf-8") as f:
            stdin = f.read()
    results = []
    with tempfile.TemporaryDirectory() as tmp:
        results.append(("interpreter", run_interpreter(path, stdin, tmp)))
    if use_compiler:
        with tempfile.TemporaryDirectory() as tmp:
            results.append(("compiler   ", run_compiler(path, stdin, tmp)))
    return name, expected, results


def main():
    use_compiler = "--compiler" in sys.argv
    if use_compiler and shutil.which("rustc") is None:
        print("rustc was not found, skipping compiler tests (https://rustup.rs).")
        use_compiler = False
    files = sorted(glob.glob(os.path.join(TESTS, "*.kir")))
    if not files:
        print("No .kir files in tests/.")
        return 1
    with ThreadPoolExecutor(max_workers=max(2, (os.cpu_count() or 2))) as pool:
        outcomes = list(pool.map(lambda p: run_one(p, use_compiler), files))
    passed = {"interpreter": 0, "compiler   ": 0}
    failed = 0
    for name, expected, results in outcomes:
        for engine, got in results:
            if got == expected:
                passed[engine] += 1
                print(f"  PASS  [{engine}] {name}")
            else:
                failed += 1
                print(f"  FAIL  [{engine}] {name}")
                print("        expected:", repr(expected))
                print("        got     :", repr(got))
    n = len(files)
    summary = f"\nInterpreter: {passed['interpreter']}/{n}"
    summary += f"   Compiler: {passed['compiler   ']}/{n}" if use_compiler else "   (add --compiler to test the compiler too)"
    print(summary)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
