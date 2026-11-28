# kIr.

**Reads like Python. Compiles to Rust. Parallel without fear.**

kIr. is a small programming language for people who want code that is easy to
write, checked before it runs, and fast when it matters. You never write a type,
yet every program is fully type-checked. You can run it instantly with the
interpreter, or compile the very same file into a native executable through Rust.

> **Development & AI Orchestration Note:**  
> The core language design, syntax philosophy (`print.`, `oft`, `??`, `parallel`, `|>>`), and dual-engine architecture were conceived and directed by me. The implementation, type checker, and test suite were executed through **Multi-Model AI Orchestration** (utilizing Claude Code and cross-model reviews) as an exploration into autonomous agent-driven software engineering.


```kir
def.is_prime(n) {
    if. n < 2 { return false }
    d = 2
    while. d * d <= n {
        if. n % d == 0 { return false }
        d += 1
    }
    return true
}

def.count_block(start) {
    count = 0
    each. start..start + 9999 -> n {
        if. is_prime(n) { count += 1 }
    }
    return count
}

starts = [0, 10000, 20000, 30000]
print.sum(starts |>> count_block)     # |>> runs on every CPU core
```

---

## Why kIr.?

Most languages make you trade one of these away:

| You want…                    | Usually you get                                   | kIr. gives you                                                                 |
|------------------------------|---------------------------------------------------|--------------------------------------------------------------------------------|
| **Easy and fast**            | Python (easy, slow) or Rust/C++ (fast, hard)      | Python-like syntax, compiled to optimized Rust (`kir build`)                  |
| **Easy and parallel**        | Threads, locks and data races, or a steep learning curve | `parallel { }` and `\|>>`, safe by design: functions can't share state |
| **Easy and safe**            | Runtime crashes, or a complex type system         | Full type inference, `??` for missing values, `need.` contracts, overflow checks |

Here is what makes this possible:

* **Functions are isolated.** A function sees only its parameters and global
  `fix` constants, never the caller's variables. So any function call can run in
  parallel without data races or locks.
* **One checker, two engines.** `kir run` and `kir build` share the same parser and type
  checker, and give the same output and the same error messages. The test suite
  checks this on every test.
* **No hidden surprises.** Missing values, out-of-range indexes, division by zero
  and integer overflow are always reported with a line number. They are never
  silently turned into `0`.

---

## Quick start

You need **Python 3.9+**. To build native executables you also need
**Rust** ([rustup.rs](https://rustup.rs)).

```
python kir.py run examples/hello.kir           # run instantly (interpreter)
python kir.py build examples/primes.kir --run  # compile to a native exe, then run
python kir.py check myprogram.kir              # find type errors without running
python kir.py repl                             # interactive prompt
python kir.py test --compiler                  # run the test suite on both engines
```

Your first program, `hello.kir`:

```kir
print."Hello, world!"
name = input."What's your name? "
print."Nice to meet you, {name}."
```

---

## A tour of the language

### The dot rule

Built-in statements take a dot: `print.`, `input.`, `if.`, `while.`, `each.`,
`repeat.`, `match.`, `def.`, `need.`. The dot reads as "do this:".
For `if`, `while`, `def` and the others the dot is optional. `print.` and
`input.` are the classic style.

There are no semicolons. Blocks use `{ }` and comments start with `#`.

### Values

```kir
age = 36                 # whole number (64-bit)
price = 9.99             # decimal number
name = "Ada"             # text
ready = true             # true / false
scores = [90, 85, 77]    # list
big = 1_000_000          # underscores are allowed in numbers
```

You never write types, but kIr. always knows them. A variable keeps one type for
its whole life. If a counter should hold decimals, start it at `0.0`:

```kir
total = 0.0
each. [1.5, 2.5] -> x { total += x }
```

### Text

```kir
name = "Ada"
print."Hello, {name}! You have {len(name)} letters."   # {expressions} inside text
print."Tabs\tand\nnew lines, and literal \{braces\}"
print.upper(name) + lower("ABC") + trim("  x  ")
words = split("a,b,c", ",")          # ["a", "b", "c"]
print.join(words, " - ")             # a - b - c
print.contains("kirmizi", "miz")     # true
```

### Math

`+ - * / % **`. `/` always gives a decimal (`7 / 2` is `3.5`). `%` is never
negative (`-7 % 3` is `2`). `**` is exponentiation and binds tightest
(`-2 ** 2` is `-4`).

### Conditions

```kir
if. age >= 18 and not banned {
    print."welcome"
} else if. age >= 13 {
    print."ask a parent"
} else {
    print."too young"
}

if. has_card oft has_cash { print."exactly one way to pay" }
```

`and` binds tighter than `or`. **`oft`** ("one of them") is exclusive or: it is
true when exactly one side is true. Comparisons give `true`/`false` values you can
store: `adult = age >= 18`.

### Loops

```kir
repeat. 3 { print."hi" }

1..5 -> i { print.i }               # 1 2 3 4 5 (both ends included)

each. ["red", "green"] -> c { print.c }
each. "abc" -> ch { print.ch }      # letters of a text

n = 0
while. n < 10 {
    n += 1
    if. n == 3 { continue }
    if. n == 8 { break }
}
```

### Lists

```kir
nums = [3, 1, 2]
nums[0] = 30
nums += [4, 5]          # append
both = nums + [6]       # join two lists
print.len(nums)
print.nums[99] ?? 0     # out of range? use the default
copy = nums             # lists are values: changing copy never changes nums
r = 1..10               # [1, 2, ..., 10]
```

Reading an index that does not exist is an error (with the line number),
unless you give a default with `??`.

### Functions

```kir
def.add(a, b) {
    return a + b
}

print.add(2, 3)            # 5
print.add("kI", "r.")      # kIr.   (the same function works for many types)
print.add(1.5, 2)          # 3.5
```

A function without `return` gives `0`. Functions can call themselves, and each
one is compiled separately for every combination of argument types it is
called with.

**Isolation:** a function can't read or change variables from outside. Pass them
in as parameters, or make them global constants with `fix`. This is the rule
that makes parallel code safe.

### Constants

```kir
fix MAX_USERS = 100        # can't be changed; visible inside functions
fix GREETING = "hi"
```

### `match`

```kir
match. score {
    100 -> print."perfect"
    90..99 -> print."great"          # ranges
    0, 1, 2 -> print."ouch"          # several patterns
    _ -> {                           # _ matches anything
        print."score: {score}"
    }
}
```

`match` works on whole numbers and text. The first matching arm runs.

### Pipes

```kir
def.double(x) { return x * 2 }
def.is_odd(n) { return n % 2 == 1 }
def.square(x) { return x * x }

print.5 |> double |> double          # 20: pass a value through functions
print.1..10 |? is_odd                # [1, 3, 5, 7, 9]: keep matching items
print.1..10 |>> square               # [1, 4, 9, ...]: map, on all CPU cores
print.sum(1..100 |? is_odd |>> square)
```

| Pipe   | Meaning                                             |
|--------|-----------------------------------------------------|
| `\|>`  | `x \|> f` is `f(x)`                                 |
| `\|?`  | keep the items where `f(item)` is true (filter)     |
| `\|>>` | `f` applied to every item **in parallel**, order kept (parallel map) |

`|>>` is safe because `f` can't touch shared state (isolation). The compiled
version spreads the work over all cores with work stealing.

### `parallel { }`

Run independent jobs at the same time and wait for all of them:

```kir
parallel {
    users = load_users("users.txt")
    stats = compute_stats(2025)
    report = build_report("summary")
}
print."{len(users)} users"
```

Only assignments and function calls are allowed inside. The variables are
assigned when every job has finished.

### Maybe-values and `??`

Some operations can fail: turning text into a number, reading a file, or reading a list
index that might not exist. Their result is a *maybe-value*. kIr. won't let you
use one until you say what should happen when the value is missing:

```kir
age = int(input."Age: ") ?? 0          # 0 when the input is not a number
text = file.read("notes.txt") ?? ""    # "" when the file can't be read
first = names[0] ?? "nobody"           # default for a missing index
n = int("42")                          # error: 'n' may be missing a value
```

This error is reported **before the program runs**, even if the value would
have been fine this time.

### Contracts with `need.`

A function can state what it requires. kIr. checks it on every call:

```kir
def.withdraw(balance, amount)
    need. amount > 0
    need. amount <= balance
{
    return balance - amount
}

withdraw(100, 500)
# Error on line 1: withdraw() needs amount <= balance, but it was called with balance = 100, amount = 500.
```

### Input, files and time

```kir
name = input."Name: "                  # always text
file.write("log.txt", "started\n")
file.append("log.txt", "more\n")
content = file.read("log.txt") ?? ""
start = time.ms()                      # milliseconds, for timing
time.sleep(250)                        # pause 250 ms
dice = random(1, 6)
```

---

## Built-in functions

| Function             | Result                                                    |
|----------------------|-----------------------------------------------------------|
| `int(x)` `float(x)`  | convert; from text it is a maybe-value (use `??`)         |
| `str(x)`             | any value as text                                         |
| `len(x)`             | length of a text (in letters) or a list                   |
| `abs(x)` `sqrt(x)`   | absolute value, square root                               |
| `min(a, b)` `max(a, b)` | smaller / larger number                                |
| `sum(list)`          | sum of a list of numbers                                  |
| `upper(s)` `lower(s)` `trim(s)` | text case and surrounding spaces               |
| `split(s, sep)`      | list of pieces                                            |
| `join(list, sep)`    | one text from a list                                      |
| `contains(x, item)`  | `true` if a text contains a piece, or a list contains an item |
| `random(lo, hi)`     | random whole number from `lo` to `hi`, both included      |
| `file.read(path)`    | file contents (maybe-value)                               |
| `file.write(path, x)` `file.append(path, x)` | write / add to a file             |
| `time.ms()` `time.sleep(ms)` | clock in milliseconds, pause                      |

---

## Errors that help

Every error has a line number and says what to do next:

```
Error on line 3: Index 3 is out of range (the list has 3 items). Use ?? to give a default, for example: list[i] ?? 0.
Error on line 2: 'count' holds a whole number, so it can't also hold a decimal number. Write 0.0 instead of 0 (or 1.0 instead of 1) to make it a decimal number from the start.
Error on line 2: Undefined variable 'secret'. (Functions can't see outside variables; pass it as a parameter or make it a global 'fix' constant.)
Error on line 1: A lone '!' is not allowed. Use 'not' or '!='.
Error on line 3: Whole number overflow (the result is too big).
```

Type errors are found before the program starts, both with `kir run` and with
`kir build`. `kir check` finds them without running anything.

---

## Speed

Counting the primes below 2 000 000 with [examples/primes.kir](examples/primes.kir),
measured on a 16-thread Windows PC:

| How                                    | Time        |
|----------------------------------------|-------------|
| kIr. compiled, one core (`each`)       | **242 ms**  |
| kIr. compiled, all cores (`\|>>`)      | **36 ms**   |
| The same algorithm in plain Python     | 10 629 ms   |

The interpreter is for instant feedback while you write and learn. It is much
slower than compiled code (about 6.8 s for one tenth of this job), so use
`kir build` when speed matters. Both always give the same results.

---

## Command line

```
kir run <file.kir>              Type-check, then run with the interpreter
kir build <file.kir> [--run]    Compile to a native executable (needs Rust)
         [-o app.exe]           choose the output file
         [--rust out.rs]        also keep the generated Rust code
kir check <file.kir>            Type-check only
kir repl                        Interactive prompt (expressions show their value)
kir test [--compiler]           Run tests/ with the interpreter (and the compiler)
```

(`kir` here means `python kir.py`.)

---

## Examples

| File | Shows |
|------|-------|
| [examples/hello.kir](examples/hello.kir) | output, input, text interpolation |
| [examples/guess.kir](examples/guess.kir) | `random`, `while`, `match` with ranges, `??` |
| [examples/primes.kir](examples/primes.kir) | `\|>>` parallel map, timing, speed-up on all cores |
| [examples/parallel_jobs.kir](examples/parallel_jobs.kir) | `parallel { }` |
| [examples/words.kir](examples/words.kir) | files, `split`, `\|?`, `join`, `contains` |
| [examples/bank.kir](examples/bank.kir) | `need.` contracts |

---

## Language reference

**Keywords:** `print input if else while repeat each match def need return break
continue fix parallel and or oft not true false`

**Operators, from lowest to highest precedence:**

| Level | Operators |
|-------|-----------|
| 1 | `or` `oft` |
| 2 | `and` |
| 3 | `not` |
| 4 | `==` `!=` `<` `<=` `>` `>=` (no chaining: write `a < b and b < c`) |
| 5 | `??` |
| 6 | `..` (range), then `\|>` `\|?` `\|>>` |
| 7 | `+` `-` |
| 8 | `*` `/` `%` |
| 9 | unary `-` |
| 10 | `**` (right-associative) |
| 11 | `x[i]`, calls `f(x)` |

**Statements:** `x = e`, `x += e`, `x -= e`, `xs[i] = e`, `fix X = e`,
`print.e`, `if. c { } else if. c { } else { }`, `while. c { }`, `repeat. n { }`,
`each. xs -> x { }`, `a..b -> i { }`, `match. e { pattern -> ... }`,
`def.name(params) need. c { }`, `parallel { }`, `return e`, `break`, `continue`.

**Rules worth knowing**

* An operator at the start of a new line (`-`, `[`) starts a new statement, so
  `x = a` followed by a line `-5..-1 -> ...` is never read as `a - 5`.
* Text escapes: `\n \t \" \\ \{ \}`.
* `true`/`false`, numbers, text and lists can be used as conditions: `0`, `0.0`,
  `""` and `[]` count as false.
* Functions are defined only at the top level of a file, and can be called before
  their definition.

---

## How it works

```
source.kir ──► lexer.py ──► kparser.py ──► shared checks ──┬──► interpreter.py  (closure-compiled, instant start)
                                     (AST)                 └──► compiler.py     (type inference ──► Rust ──► rustc -O)
```

* `lexer.py`: tokens with line numbers, and friendly syntax errors.
* `kparser.py`: one AST for both engines, plus the shared checks (unknown
  functions, argument counts, `break` outside loops, global constants).
* `compiler.py`: type inference (with a specialized Rust function for each
  combination of argument types), Rust code generation, and calling `rustc`.
  `kir run` uses this checker too.
* `interpreter.py`: turns the AST into Python closures once, then runs them.
* `run_tests.py`: runs every program in `tests/` through both engines and
  compares the output (including errors) with the `.expected` file.

---

## Roadmap

kIr. 1.0 is small on purpose. Ideas for later:

* dictionaries / maps and records (`{name: "Ada", age: 36}`)
* modules (`use "math.kir"`)
* typed channels for streaming data between parallel jobs
* a faster interpreter (generating Python bytecode directly)
