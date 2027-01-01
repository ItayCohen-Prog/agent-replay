"""Split a shell command line into the commands it runs, so a check can tell running from mentioning."""

from __future__ import annotations

import re
import shlex
from os.path import basename

_HEREDOC = re.compile(
    r"<<-?[ \t]*(['\"]?)([\w.-]+)\1([^\n]*)\n.*?(?:\n[ \t]*\2[ \t]*(?=\n|\Z|\))|\Z)", re.S
)
_COMMENT = re.compile(r"(?m)(?:^|(?<=[\s;]))#[^\n]*$")
_NESTED = re.compile(r"\$\(((?:[^()]|\([^()]*\))*)\)|`([^`]*)`")
_ASSIGN = re.compile(r"[A-Za-z_]\w*\+?=")
_KEYWORDS = {"do", "then", "else", "elif", "if", "while", "until", "!", "{", "}", "time"}
_WRAPPERS = {"sudo", "env", "nohup", "command", "exec", "nice", "timeout", "stdbuf", "xargs", "setsid"}
_SHELLS = {"bash", "sh", "zsh", "dash"}


def _words(line: str) -> list[str]:
    lexer = shlex.shlex(line, posix=True, punctuation_chars=";&|()\n")
    lexer.whitespace, lexer.whitespace_split, lexer.commenters = " \t\r", True, ""
    return list(lexer)


def _unwrap(words: list[str]) -> list[str]:
    """Drop what comes before the program: assignments, keywords and wrappers such as timeout 60."""
    while words:
        if words[0] in _KEYWORDS or _ASSIGN.match(words[0]):
            words = words[1:]
        elif basename(words[0]) in _WRAPPERS:
            words = words[1:]
            while words and (
                words[0].startswith("-") or re.fullmatch(r"\d+(?:\.\d+)?[smhd]?", words[0])
            ):
                words = words[1:]
        else:
            break
    return words


def simple_commands(line: str, depth: int = 0) -> list[str]:
    """Return each command as its words joined by single spaces. Quoted text and heredocs are data."""
    if depth > 3:
        return []
    line = _HEREDOC.sub(lambda m: m.group(3) + "\n", line.replace("\\\n", " "))
    line = re.sub(r"\d?>&\d|&(?=>)", " ", line)
    nested = [a or b for a, b in _NESTED.findall(line)]
    try:
        words = _words(line)
    except ValueError:
        try:
            words = _words(_COMMENT.sub("", line))
        except ValueError:
            # Unbalanced quotes: fall back to separators alone.
            words = [
                w for part in re.split(r"([;&|()\n]+)", line) for w in (part.split(" ") or [part]) if w
            ]
    found, current = [], []
    for word in [*words, ";"]:
        if word and not set(word) - set(";&|()\n"):
            if program := _unwrap(current):
                found.append(" ".join([basename(program[0]), *program[1:]]))
                flags = [i for i, w in enumerate(program) if re.fullmatch(r"-\w*c", w)]
                if basename(program[0]) in _SHELLS and flags and len(program) > flags[0] + 1:
                    found += simple_commands(program[flags[0] + 1], depth + 1)
            current = []
        else:
            current.append(word)
    for inner in nested:
        found += simple_commands(inner, depth + 1)
    return list(dict.fromkeys(found))
