"""Regular expressions of a project for a crawler written in JavaScript.

``include``, ``exclude`` and the ignore sets are Python expressions. Most of them mean the same in
JavaScript; :func:`javascript` rewrites what has another form there and refuses the rest, because
an expression that means something else would leave pages out without a word.

The crawler looks for them in the address as a browser writes it, where a letter that is not ASCII
is percent-encoded. So such a letter of an expression also stands for its encoded form.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from urllib.parse import quote

_KNOWN_GROUPS = ("(?:", "(?=", "(?!", "(?<=", "(?<!")
_SAME_ESCAPES = frozenset("dDwWsSbBfnrtv0123456789xu")
_QUANTIFIER = re.compile(r"\{(\d*)(,?)(\d*)\}")
_SPECIAL = re.compile(r"[-/\\^$*+?.()|\[\]{}]")


def escape(text: str) -> str:
    """A text that an expression finds as it is."""
    return _SPECIAL.sub(lambda match: "\\" + match[0], text)


def any_of(patterns: Iterable[str]) -> str:
    """One expression that finds what one of these finds."""
    return "|".join(f"(?:{pattern})" for pattern in patterns)


def javascript(pattern: str) -> str:
    """A Python expression as JavaScript reads it; :class:`ValueError` when it has no such form."""
    try:
        re.compile(pattern)
    except re.error as exc:
        raise ValueError(f"{pattern!r} is not a regular expression: {exc}") from None
    return _Reader(pattern).read()


class _Reader:
    def __init__(self, pattern: str) -> None:
        self.pattern = pattern
        self.at = 0
        self.any_case = pattern.startswith("(?i)")
        if self.any_case:
            self.at = len("(?i)")

    def _refuse(self, what: str) -> ValueError:
        return ValueError(
            f"{self.pattern!r} has {what}, which Browsertrix Crawler cannot read: its expressions "
            "are those of JavaScript"
        )

    def _next(self, *texts: str) -> str | None:
        """The one of these texts that comes now; the place is after it."""
        for text in texts:
            if self.pattern.startswith(text, self.at):
                self.at += len(text)
                return text
        return None

    def read(self) -> str:
        made: list[str] = []
        repeated = False  # a quantifier came last: another sign after it changes how it works
        while self.at < len(self.pattern):
            char = self.pattern[self.at]
            counted = _QUANTIFIER.match(self.pattern, self.at) if char == "{" else None
            if char in "*+?" or (counted is not None and (counted[1] or counted[3])):
                if repeated and char == "+":
                    raise self._refuse("a possessive quantifier")
                lazy = repeated and char == "?"
                made.append(self._quantifier(counted))
                repeated = not lazy
                continue
            repeated = False
            if char == "(":
                made.append(self._group())
            elif char == "[":
                made.append(self._set())
            elif char == "\\":
                made.append(self._escape(in_set=False))
            else:
                self.at += 1
                made.append(self._letter(char))
        return "".join(made)

    def _quantifier(self, counted: re.Match[str] | None) -> str:
        if counted is None:
            self.at += 1
            return self.pattern[self.at - 1]
        self.at = counted.end()
        return f"{{{counted[1] or '0'}{counted[2]}{counted[3]}}}"

    def _group(self) -> str:
        if self._next("(?P<"):
            return "(?<"
        if self._next("(?P="):
            name, _, _ = self.pattern[self.at :].partition(")")
            self.at += len(name) + 1
            return f"\\k<{name}>"
        if self._next("(?#"):
            self.at = self.pattern.index(")", self.at) + 1
            return ""
        known = self._next(*_KNOWN_GROUPS)
        if known is not None:
            return known
        if self._next("(?>"):
            raise self._refuse("an atomic group")
        if self._next("(?("):
            raise self._refuse("a condition (?(1)…)")
        if self._next("(?"):
            raise self._refuse("flags in the middle, such as (?i:…)")
        self.at += 1
        return "("

    def _escape(self, *, in_set: bool) -> str:
        char = self.pattern[self.at + 1]
        self.at += 2
        if char == "A" and not in_set:
            return "^"
        if char == "Z" and not in_set:
            return "$"
        if char == "a":
            return "\\x07"
        if char.isascii() and char.isalnum() and char not in _SAME_ESCAPES:
            raise self._refuse(f"\\{char}")
        return f"\\{char}" if char.isascii() else self._letter(char) if not in_set else char

    def _letter(self, char: str) -> str:
        forms = [char]
        if self.any_case and char.isalpha():
            forms = list(dict.fromkeys((char.lower(), char.upper())))
        if char.isascii():
            return char if len(forms) == 1 else f"[{''.join(forms)}]"
        for form in list(forms):
            encoded = quote(form)
            forms += [encoded, encoded.lower()]
        return f"(?:{'|'.join(dict.fromkeys(forms))})"

    def _set(self) -> str:
        self.at += 1
        made = ["["]
        if self._next("^"):
            made.append("^")
        if self._next("]"):  # the first one is a letter in Python, and the end in JavaScript
            made.append("\\]")
        while not self._next("]"):
            char = self.pattern[self.at]
            if char == "\\":
                made.append(self._escape(in_set=True))
                continue
            span = self.pattern[self.at : self.at + 3]
            if self.any_case and re.fullmatch(r"[a-z]-[a-z]|[A-Z]-[A-Z]", span):
                self.at += 3
                made.append(span.lower() + span.upper())
                continue
            self.at += 1
            both = self.any_case and char.isalpha()
            made.append("".join(dict.fromkeys((char.lower(), char.upper()))) if both else char)
        return "".join([*made, "]"])


__all__ = ["any_of", "escape", "javascript"]
