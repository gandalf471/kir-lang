"""kIr. lexer: turns source text into a list of (type, value, line) tokens."""


class KirError(Exception):
    """Every error kIr. reports to the user (syntax, type, or runtime)."""

    def __init__(self, message, line=None):
        super().__init__(message)
        self.message = message
        self.line = line

    def __str__(self):
        if self.line is not None:
            return f"Error on line {self.line}: {self.message}"
        return f"Error: {self.message}"


# Placeholders for escaped braces (\{ and \}) inside strings, so they are not
# mistaken for {expression} interpolation. The parser turns them back into braces.
LBRACE_ESC = ""
RBRACE_ESC = ""

KEYWORDS = {
    "print", "input", "repeat", "while", "each", "def", "need", "return",
    "if", "else", "match", "parallel", "break", "continue", "fix",
    "and", "or", "oft", "not", "true", "false",
}

# Multi-character operators first so that the longest match wins.
OPERATORS = [
    "|>>", "|>", "|?", "??", "..", "->", "**", "==", "!=", ">=", "<=", "+=", "-=",
    "+", "-", "*", "/", "%", ">", "<", "=", ".", ",", ":", "(", ")", "[", "]", "{", "}",
]

ESCAPES = {"n": "\n", "t": "\t", '"': '"', "\\": "\\", "{": LBRACE_ESC, "}": RBRACE_ESC}


class Lexer:
    def __init__(self, text):
        self.text = text

    def tokenize(self):
        text = self.text
        tokens = []
        i, line, n = 0, 1, len(text)
        while i < n:
            c = text[i]
            if c == "\n":
                line += 1
                i += 1
                continue
            if c.isspace():
                i += 1
                continue
            if c == "#":
                while i < n and text[i] != "\n":
                    i += 1
                continue

            if c.isalpha() or (c == "_" and i + 1 < n and (text[i + 1].isalnum() or text[i + 1] == "_")):
                j = i
                while j < n and (text[j].isalnum() or text[j] == "_"):
                    j += 1
                word = text[i:j]
                tokens.append((word if word in KEYWORDS else "ident", word, line))
                i = j
                continue

            if c == "_":
                tokens.append(("_", "_", line))
                i += 1
                continue

            if c.isdigit():
                j = i
                is_float = False
                while j < n and (text[j].isdigit() or text[j] == "_"):
                    j += 1
                if j + 1 < n and text[j] == "." and text[j + 1].isdigit():
                    is_float = True
                    j += 1
                    while j < n and text[j].isdigit():
                        j += 1
                raw = text[i:j].replace("_", "")
                value = float(raw) if is_float else int(raw)
                if not is_float and value > 2 ** 63 - 1:
                    raise KirError("This number is too big for a whole number "
                                   "(the largest is 9223372036854775807).", line)
                tokens.append(("number", value, line))
                i = j
                continue

            if c == '"':
                start_line = line
                j = i + 1
                out = []
                while j < n and text[j] != '"':
                    if text[j] == "\\" and j + 1 < n:
                        esc = text[j + 1]
                        if esc not in ESCAPES:
                            raise KirError(f"Unknown escape '\\{esc}' in string. "
                                           "Use \\n, \\t, \\\", \\\\, \\{ or \\}.", line)
                        out.append(ESCAPES[esc])
                        j += 2
                        continue
                    if text[j] == "\n":
                        line += 1
                    out.append(text[j])
                    j += 1
                if j >= n:
                    raise KirError('This string is never closed. Add the missing ".', start_line)
                tokens.append(("string", "".join(out), start_line))
                i = j + 1
                continue

            for op in OPERATORS:
                if text.startswith(op, i):
                    tokens.append((op, op, line))
                    i += len(op)
                    break
            else:
                if c == "!":
                    raise KirError("A lone '!' is not allowed. Use 'not' or '!='.", line)
                if c == "|":
                    raise KirError("A lone '|' is not allowed. Did you mean '|>', '|>>' or '|?'?", line)
                if c == "?":
                    raise KirError("A lone '?' is not allowed. Did you mean '??'?", line)
                raise KirError(f"Unknown character '{c}'.", line)
        return tokens
