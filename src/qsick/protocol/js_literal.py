"""A parser for the JavaScript **object literals** Qzone's older CGIs answer with.

`feeds3_html_more` answers `_preloadCallback({ … })` where the payload is meant to be handed to a
browser callback, not read by a program: keys are unquoted, strings are single-quoted, escapes include
`\\xNN`, and `undefined` appears as a literal. `json.loads` cannot read any of that.

The alternative to this module is `eval` (or a `vm` sandbox in another language). That is rejected on
purpose: the body is remote-controlled, and a sandbox is not a security boundary against a body that
was tampered with in transit. This parser only ever *produces a value* -- it cannot call anything, and
an input it does not understand raises instead of being executed.

Deliberately not supported, because a data parser should not grow an interpreter: function literals,
`new`, template strings, spread, and any operator expression. Encountering one raises.
"""

from __future__ import annotations

from typing import Any


class JsLiteralError(ValueError):
    """The text is not a literal this parser understands."""


_IDENT_START = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_$")
_IDENT_BODY = _IDENT_START | set("0123456789")
_DIGITS = set("0123456789")

#: The only bare words that mean a value. Anything else is either a key or unsupported.
_KEYWORDS = {
    "true": True,
    "false": False,
    "null": None,
    "undefined": None,
    "NaN": None,
    "Infinity": None,
}

_SIMPLE_ESCAPES = {
    "n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f", "v": "\v",
    "0": "\0", "\\": "\\", "'": "'", '"': '"', "/": "/", "\n": "",
}


class _Parser:
    def __init__(self, text: str) -> None:
        self.text = text
        self.pos = 0

    # ------------------------------------------------------------------ scanning
    def error(self, message: str) -> JsLiteralError:
        snippet = self.text[max(0, self.pos - 24):self.pos + 24].replace("\n", " ")
        return JsLiteralError(f"{message} at offset {self.pos}: …{snippet}…")

    def skip_space(self) -> None:
        text = self.text
        while self.pos < len(text):
            character = text[self.pos]
            if character in " \t\r\n\f\v\u00a0\ufeff":
                self.pos += 1
                continue
            # Comments are legal between tokens in a JS literal.
            if character == "/" and self.pos + 1 < len(text):
                following = text[self.pos + 1]
                if following == "/":
                    end = text.find("\n", self.pos)
                    self.pos = len(text) if end < 0 else end + 1
                    continue
                if following == "*":
                    end = text.find("*/", self.pos + 2)
                    if end < 0:
                        raise self.error("unterminated comment")
                    self.pos = end + 2
                    continue
            return

    def peek(self) -> str:
        return self.text[self.pos] if self.pos < len(self.text) else ""

    # ------------------------------------------------------------------ values
    def value(self) -> Any:
        self.skip_space()
        character = self.peek()
        if character == "{":
            return self.object()
        if character == "[":
            return self.array()
        if character in ("'", '"'):
            return self.string(character)
        if character and (character in _DIGITS or character in "+-."):
            return self.number()
        if character and character in _IDENT_START:
            word = self.identifier()
            if word in _KEYWORDS:
                return _KEYWORDS[word]
            raise self.error(f"bare word {word!r} is not a literal value")
        if not character:
            raise self.error("unexpected end of input")
        raise self.error(f"unexpected character {character!r}")

    def object(self) -> dict[str, Any]:
        self.pos += 1  # {
        result: dict[str, Any] = {}
        while True:
            self.skip_space()
            character = self.peek()
            if character == "}":
                self.pos += 1
                return result
            if not character:
                raise self.error("unterminated object")
            if character in ("'", '"'):
                key = self.string(character)
            elif character in _IDENT_START:
                key = self.identifier()
            elif character in _DIGITS:
                key = self.identifier() if False else str(self.number())
            else:
                raise self.error(f"unexpected character {character!r} where a key was expected")
            self.skip_space()
            if self.peek() != ":":
                raise self.error("expected ':' after an object key")
            self.pos += 1
            result[key] = self.value()
            self.skip_space()
            character = self.peek()
            if character == ",":
                self.pos += 1
                continue
            if character == "}":
                self.pos += 1
                return result
            raise self.error("expected ',' or '}' in an object")

    def array(self) -> list[Any]:
        self.pos += 1  # [
        result: list[Any] = []
        while True:
            self.skip_space()
            character = self.peek()
            if character == "]":
                self.pos += 1
                return result
            if not character:
                raise self.error("unterminated array")
            result.append(self.value())
            self.skip_space()
            character = self.peek()
            if character == ",":
                self.pos += 1
                continue
            if character == "]":
                self.pos += 1
                return result
            raise self.error("expected ',' or ']' in an array")

    def identifier(self) -> str:
        start = self.pos
        text = self.text
        while self.pos < len(text) and text[self.pos] in _IDENT_BODY:
            self.pos += 1
        if self.pos == start:
            raise self.error("expected an identifier")
        return text[start:self.pos]

    def number(self) -> Any:
        start = self.pos
        text = self.text
        if self.peek() in "+-":
            self.pos += 1
        while self.pos < len(text) and (text[self.pos] in _DIGITS or text[self.pos] == "."):
            self.pos += 1
        # Exponent form: 1e3, 1E-3
        if self.pos < len(text) and text[self.pos] in "eE":
            mark = self.pos
            self.pos += 1
            if self.peek() in "+-":
                self.pos += 1
            if self.peek() in _DIGITS:
                while self.pos < len(text) and text[self.pos] in _DIGITS:
                    self.pos += 1
            else:
                self.pos = mark
        raw = text[start:self.pos]
        if not raw or raw in "+-" or not any(c in _DIGITS for c in raw):
            raise self.error("expected a number")
        try:
            if "." in raw or "e" in raw or "E" in raw:
                return float(raw)
            return int(raw)
        except ValueError:
            raise self.error(f"{raw!r} is not a number") from None

    def string(self, quote: str) -> str:
        self.pos += 1  # opening quote
        text = self.text
        pieces: list[str] = []
        while True:
            if self.pos >= len(text):
                raise self.error("unterminated string")
            character = text[self.pos]
            if character == quote:
                self.pos += 1
                return "".join(pieces)
            if character != "\\":
                pieces.append(character)
                self.pos += 1
                continue
            self.pos += 1
            if self.pos >= len(text):
                raise self.error("unterminated escape")
            escape = text[self.pos]
            self.pos += 1
            if escape == "x":
                hexpart = text[self.pos:self.pos + 2]
                if len(hexpart) != 2 or any(c not in "0123456789abcdefABCDEF" for c in hexpart):
                    raise self.error("\\x needs two hex digits")
                pieces.append(chr(int(hexpart, 16)))
                self.pos += 2
                continue
            if escape == "u":
                if text[self.pos:self.pos + 1] == "{":
                    end = text.find("}", self.pos)
                    if end < 0:
                        raise self.error("unterminated \\u{")
                    hexpart = text[self.pos + 1:end]
                    self.pos = end + 1
                else:
                    hexpart = text[self.pos:self.pos + 4]
                    self.pos += 4
                if not hexpart or any(c not in "0123456789abcdefABCDEF" for c in hexpart):
                    raise self.error("\\u needs hex digits")
                pieces.append(chr(int(hexpart, 16)))
                continue
            if escape in _SIMPLE_ESCAPES:
                pieces.append(_SIMPLE_ESCAPES[escape])
                continue
            # Unknown escape: JavaScript keeps the character itself.
            pieces.append(escape)


def parse(text: str) -> Any:
    """Parse one JavaScript literal and return plain Python data.

    Trailing content is an error: a literal followed by more code means the caller handed in
    something other than what this parser reads, and silently returning the first value would hide
    that. A single trailing `;` is tolerated because the CGIs sometimes send it.
    """
    parser = _Parser(text)
    value = parser.value()
    parser.skip_space()
    if parser.pos < len(parser.text):
        if parser.text[parser.pos:] .strip() not in (";", ""):
            raise parser.error("trailing content after the literal")
    return value


def parse_callback(text: str, *, name: str = "") -> Any:
    """Parse a JSONP-shaped answer: `callback({ … })`, `callback({ … });`, or a bare literal.

    `name`, when given, is the callback the caller expects. A mismatch raises: a body naming some
    other callback is not this endpoint's answer, and treating it as one would hide that.
    """
    stripped = (text or "").strip()
    if not stripped:
        raise JsLiteralError("empty body")
    if name and not stripped.startswith(name):
        raise JsLiteralError(f"body does not start with {name!r}: {stripped[:40]!r}")
    opening = stripped.find("(")
    closing = stripped.rfind(")")
    if opening >= 0 and closing > opening:
        # `cb({…})` / `cb({…});` — the argument is the literal.
        return parse(stripped[opening + 1:closing])
    return parse(stripped)
