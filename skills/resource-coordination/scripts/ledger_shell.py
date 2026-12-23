"""Reads shell text: which commands a tool call runs, and in which directory.

``commands()`` splits a Bash or PowerShell line into the commands it runs, looks through
wrappers (``sudo``, ``env``, ``xargs``), script blocks, ``shell -c`` scripts and
substitutions, and tracks ``cd``. Text that is only quoted, searched or printed is never a
command. Every step scans the text once, and the text and the nesting are capped, so a long
line costs time in proportion to its length.
"""
from __future__ import annotations

import posixpath
import re
import shlex
from typing import Collection, Iterator, Mapping, NamedTuple

MAX_COMMAND = 100_000  # characters read of one tool call
MAX_FOLDER = 4096      # a longer working directory counts as unknown
MAX_NESTING = 5        # substitutions and `shell -c` scripts inside one another
COORDINATOR_SCRIPTS = {"resource_room.py", "guard.py"}

HEREDOC = re.compile(r"""<<-?\s*(?:(?P<q>['"])|(?P<escaped>\\))?(?P<tag>[A-Za-z_][\w.-]*)(?(q)(?P=q))""")
# An unterminated quote runs to the end, so neither pattern ever has to back up.
QUOTED = re.compile(r"""\\.|"(?:[^"\\]|\\.)*(?:"|\\?$)|'[^']*(?:'|$)""", re.S)
WORD = re.compile(r"""\s*((?:"(?:[^"\\]|\\.)*(?:"|\\?$)|'[^']*(?:'|$)|[^\s"']+)+)""", re.S)
KEYWORDS = {"then", "do", "else", "elif", "if", "while", "until", "try", "finally", "exec", "builtin",
            "&", "!", "{", "(", ".", "return", "-not"}
ASSIGNMENT = re.compile(r"(?:[A-Za-z_]\w*\+?=|\$[\w:]+=)")
OPENING = re.compile(r"(?:@\(|\[void\]|[({&!])+")  # brackets and operators before a command word
VARIABLE = re.compile(r"\s*(?:\[[\w.]+(?:\[\])?\]\s*)?\$[\w:.]+(?:\[[^\]\s]*\])?\s*[-+*/]?=\s*")
# Programs that run the command that follows them, with their options that take a value.
WRAPPERS = {"sudo": {"-u", "-nu", "-g", "-h", "-p", "-C", "-D", "-U", "-r", "-t", "--user", "--group", "--host",
                     "--prompt", "--chdir"},
            "uv": {"-p", "--python", "--with", "--project", "--directory", "--group", "--extra", "--env-file",
                   "--package"},
            "gsudo": {"-u"},
            "env": {"-u", "-C", "--chdir"}, "time": {"-o", "-f"}, "nice": {"-n"}, "nohup": set(),
            "sshpass": {"-p", "-f", "-d", "-P"}, "winpty": set(), "setsid": set(), "stdbuf": {"-i", "-o", "-e"}, "command": set(),
            "watch": {"-n", "--interval"}, "npx": {"-p", "--package"},
            "timeout": {"-s", "-k", "--signal", "--kill-after"},
            "xargs": {"-n", "-I", "-P", "-L", "-d", "-E", "-s", "--max-args", "--max-procs", "--delimiter"}}
SHELLS = {"bash", "sh", "zsh", "dash"}
POWERSHELLS = {"pwsh", "powershell"}
SHELL_NAME = re.compile(r"\b(?:ba|z|da)?sh\b", re.I)
INTERPRETER = re.compile(r"python[\d.]*|py|node|" + "|".join(sorted(SHELLS | POWERSHELLS)))
SCRIPT = re.compile(r"[^-].*\.(?:py|js|mjs|cjs|ts|sh|ps1)", re.I | re.S)
BLOCK = re.compile(r"(?<=[\s)])\{(?=\s)")
POWERSHELL_BLOCK = re.compile(r"(?:(?<=[\s)%?])|\b(?:try|else|finally|do))\{", re.I)
QUOTE_IN_QUOTES = "'\"'\"'"  # an apostrophe inside a single-quoted word
BACKSLASHES = re.compile(r"""\\+["']?""")
CD_NAMES = {"cd", "chdir", "sl", "set-location", "pushd", "push-location"}
POPD_NAMES = {"popd", "pop-location"}


class Command(NamedTuple):
    program: str     # bare name: no folder, no .exe, lower case
    args: list[str]  # quotes removed, redirections dropped
    cwd: str         # "" when unknown
    given: tuple[list[str], str | None] | None = None  # for a carrier: `expanded_words` of its arguments


def commands(text: str, cwd: str = "", powershell: bool = False,
             programs: Collection[str] | None = None, carriers: Mapping[str, bool] = {}) -> list[Command]:
    """The commands ``text`` runs, in order. ``programs`` limits the result to those bare names.

    ``carriers`` are programs that may run a command somewhere else, and whether a shell there
    reads it. What they carry is not a command of this machine: see ``carried_commands``.

    Calls to the coordinator and the guard are left out, so no rule can stop one.
    """
    text = text[:MAX_COMMAND]
    folded = text.casefold()
    if programs is not None and not any(name in folded for name in programs):
        return []
    found = []
    for head, where in _walk(text, cwd, powershell, 0, _readers(carriers)):
        forms = _forms(head, where, powershell, carriers, programs)
        if not any(form.program in COORDINATOR_SCRIPTS for form in forms):
            found += [form for form in forms if programs is None or form.program in programs]
    return found


def _forms(head: str, cwd: str, powershell: bool, carriers: Mapping[str, bool],
           programs: Collection[str] | None = None) -> list[Command]:
    """The command that starts ``head``, and again without its interpreter when it runs a script."""
    first = WORD.match(head)
    program = bare_name(first.group(1)) if first else ""
    interpreter = INTERPRETER.fullmatch(program) is not None
    if not program or (programs is not None and program not in programs and not interpreter):
        return []
    rest = head[first.end():]
    args = arguments(rest)
    forms = [Command(program, args, cwd, expanded_words(rest, powershell) if program in carriers else None)]
    script = script_index(args) if interpreter else None
    if interpreter and script is None and ("$(" in rest or "`" in rest):
        # `arguments` stops at the bracket of an unquoted `$(pwd)/app.py`.
        words = expanded_words(rest, powershell)[0]
        script = script_index(words)
        args = args if script is None else words
    if script is not None:  # `python3 tools/app.py stop` also reads as `app.py stop`
        name, given = bare_name(args[script]), None
        if name in carriers:
            words, body = expanded_words(rest, powershell)
            at = script_index(words)
            given = (words[at + 1:], body) if at is not None else None
        forms.append(Command(name, args[script + 1:], cwd, given))
    return forms


def _readers(carriers: Mapping[str, bool]) -> frozenset[str]:
    return frozenset(name for name, shell in carriers.items() if shell)


def _walk(text: str, cwd: str, powershell: bool, depth: int, readers: frozenset[str]) -> Iterator[tuple[str, str]]:
    """Every command as (text from its command word, working directory). ``readers`` are the
    carriers whose target runs the text on their standard input."""
    if depth > MAX_NESTING:
        return
    if powershell:
        # A backslash escapes nothing here, so `"C:\data\"` ends at its quote.
        text = BACKSLASHES.sub(lambda m: m.group() if m.group()[-1] == "\\" else m.group().replace("\\", "/"), text)
    stack: list[str] = []
    outer: list[str] = []  # the directory to return to when each open subshell closes

    def brackets(masked: str) -> None:
        """A Bash subshell keeps its directory changes to itself."""
        nonlocal cwd
        opened = 0 if powershell else masked.count("(") - masked.count(")")
        if opened > 0:
            outer.extend([cwd] * opened)
        elif opened < 0 and outer:
            cwd = outer[max(opened, -len(outer))]
            del outer[opened:]

    for part in split_command(text, powershell, readers):
        for inner in substitutions(part, powershell):
            yield from _walk(inner, cwd, powershell, depth + 1, readers)
        masked = QUOTED.sub(lambda m: "_" * len(m.group(0)), part)
        starts = [0] + [m.end() for m in (POWERSHELL_BLOCK if powershell else BLOCK).finditer(masked)]
        for start, end in zip(starts, starts[1:] + [len(part) + 1]):
            head, piped = strip_wrappers(part[start:end - 1])
            command_at = end - 1 - len(head)
            brackets(masked[start:command_at])
            head = trim_brackets(within_block(head))
            moved = change_directory(head, cwd, stack)
            if moved is not None:
                cwd = moved
            elif head:
                # xargs adds arguments nobody can read here.
                yield head + (" $xargs" if piped else ""), cwd
                script = inner_script(head)
                if script:
                    yield from _walk(script[0], cwd, script[1], depth + 1, readers)
            brackets(masked[command_at:end - 1])


# Splitting -----------------------------------------------------------------

def split_command(command: str, powershell: bool = False, readers: frozenset[str] = frozenset()) -> list[str]:
    """Split a shell command on unquoted ; & | and newlines, so each part is judged alone.

    Line continuations are joined and comments dropped. A heredoc or here-string body is
    handed to the shell (or one of ``readers``) that opens it or that it is piped to, as a here-string, so
    `bash <<EOF ... EOF` reads as `bash <<<'<body>'`; any other program only reads it as text.
    """
    parts, unterminated = _split(command, powershell, False, readers)
    if unterminated and not powershell:
        # `"C:\dir\"` is a Windows path, not an escaped quote that swallows the rest.
        parts = _split(command, powershell, True, readers)[0]
    return parts


def _split(command: str, powershell: bool, windows_paths: bool, readers: frozenset[str]) -> tuple[list[str], bool]:
    parts, current, quote, i = [], [], None, 0
    piped: list[bool] = []  # per part, whether its output feeds the next one
    opened_at = 0   # where the current quoted string began
    arithmetic = False  # after `((`, where `<<` is a shift
    heredocs, extra = [], []
    added: dict[int, list[str]] = {}  # heredoc bodies by the part whose shell reads them, last first
    continuation = "`" if powershell else "\\"

    def flush(pipe: bool = False):
        nonlocal arithmetic
        parts.append("".join(current))
        piped.append(pipe)
        current.clear()
        arithmetic = False

    def fold(bodies: list[tuple[int, str]]):
        """Hand each body to the shells in its opener's pipeline: `bash <<A` or `cat <<A | bash`."""
        fed: list[int] = []
        at = len(parts)
        for opened, body in reversed(bodies):
            while at > opened:
                at -= 1
                fed = [at] * reads_scripts(parts[at], readers) + (fed if piped[at] else [])
            for reader in fed[:max(1, 4 * MAX_COMMAND // (len(body) + 1))]:  # each of them reads it all again
                added.setdefault(reader, []).append(" <<<" + quoted_word(body))

    while i < len(command):
        char = command[i]
        if quote:
            escapes = (quote == '"' and char == continuation) or (quote == "$'" and char == "\\")
            if escapes and windows_paths and command[i + 1:i + 2] == '"' \
                    and re.match(r"[A-Za-z]:\\|\\\\", command[opened_at:opened_at + 3]) \
                    and (i + 2 >= len(command) or command[i + 2] in " \t\r\n;&|)"):
                escapes = False
            if escapes and i + 1 < len(command):
                current.append(command[i:i + 2])
                i += 2
                continue
            if quote == '"' and command.startswith("$(", i):
                # Quotes and newlines inside a substitution do not end the outer string.
                end = closing(command, i + 2, powershell)
                current.append(command[i:end + 1])
                i = end + 1
                continue
            current.append(char)
            if char == quote[-1]:
                quote = None
        elif char == continuation and command.startswith(("\n", "\r\n"), i + 1):
            if powershell:
                current.append(" ")
            i += 2 if command[i + 1] == "\n" else 3
            continue
        elif powershell and command[i:i + 2] in ("@'", '@"') and command[i + 2:i + 4].lstrip("\r").startswith("\n"):
            mark = command[i + 1]
            end = command.find("\n" + mark + "@", i + 2)
            end = len(command) if end < 0 else end
            body = command[command.index("\n", i) + 1:end]
            if mark == '"':
                extra += [p for inner in substitutions(body, True, quoted=True) for p in split_command(inner, True, readers)]
            current.append(quoted_word(body))
            i = end + 3
            continue
        elif powershell and command.startswith("<#", i):
            end = command.find("#>", i + 2)
            i = len(command) if end < 0 else end + 2
            continue
        elif not powershell and char == "'" and current and current[-1] == "$":
            quote = "$'"
            current.append(char)
        elif char in "'\"":
            quote, opened_at = char, i + 1
            current.append(char)
        elif char == continuation and i + 1 < len(command):
            current.append(command[i:i + 2])
            i += 1
        elif char == "#" and (not current or current[-1][-1:].isspace()):
            end = command.find("\n", i)
            i = len(command) if end < 0 else end
            continue
        elif not powershell and command.startswith("<<", i) and command[i + 2:i + 3] != "<" \
                and command[i - 1:i] != "<" and not arithmetic and HEREDOC.match(command, i):
            opener = HEREDOC.match(command, i)
            heredocs.append((opener.group("tag"), bool(opener.group("q") or opener.group("escaped")), len(parts)))
            i = opener.end()
            continue
        elif char == "\n":
            flush()
            if heredocs:
                bodies = []
                for tag, quoted, opened in heredocs:
                    body = []
                    while i + 1 < len(command):
                        end = command.find("\n", i + 1)
                        end = len(command) if end < 0 else end
                        line, i = command[i + 1:end], end
                        if line.strip() == tag:
                            break
                        body.append(line)
                    if not quoted:  # the shell runs substitutions in an unquoted heredoc
                        extra += [p for inner in substitutions("\n".join(body), False, quoted=True)
                                  for p in split_command(inner, False, readers)]
                    bodies.append((opened, "\n".join(body) if quoted else expanded_heredoc("\n".join(body))))
                fold(bodies)
                heredocs = []
        elif char == "&" and (command[i - 1:i] in ("<", ">") or command[i + 1:i + 2] == ">"):
            current.append(char)  # part of a redirection, as in `2>&1`
        elif char in ";&|":
            flush(char == "|" and "|" not in (command[i - 1:i], command[i + 1:i + 2]))
        else:
            arithmetic = arithmetic or (char == "(" and current[-1:] == ["("])
            current.append(char)
        i += 1
    flush()
    for index, bodies in added.items():
        parts[index] += "".join(reversed(bodies))
    return [part.strip() for part in parts if part.strip()] + extra, quote is not None


def reads_scripts(part: str, readers: frozenset[str]) -> bool:
    """Whether a command may run what it reads: a shell anywhere in it, or one of ``readers`` as its program."""
    if SHELL_NAME.search(part):
        return True
    folded = part.casefold()
    if not any(name in folded for name in readers):
        return False
    first = WORD.match(strip_wrappers(part.rsplit("$(", 1)[-1])[0])
    return first is not None and bare_name(first.group(1)) in readers


def quoted_word(text: str) -> str:
    """``text`` as one single-quoted word; ``inner_script`` undoes it."""
    return "'" + text.replace("'", QUOTE_IN_QUOTES) + "'"


def plain_word(text: str) -> str:
    """``text`` as one word, quoted only when a shell would read it differently."""
    return text if re.fullmatch(r"[\w@%+=:,./-]+", text) else quoted_word(text)


def within_block(head: str) -> str:
    """``head`` up to the brace that closes the block it is in, as in `stop web } catch {}`."""
    depth = 0
    for brace in re.finditer(r"[{}]", QUOTED.sub(lambda m: "_" * len(m.group(0)), head)):
        depth += 1 if brace.group() == "{" else -1
        if depth < 0:
            return head[:brace.start()]
    return head


def trim_brackets(part: str) -> str:
    """Drop closing brackets at the end that nothing in the part opened."""
    bare = QUOTED.sub("", part)
    surplus = {shut: bare.count(shut) - bare.count(opening) for opening, shut in ("()", "{}")}
    end = len(part)
    while end and (part[end - 1].isspace() or surplus.get(part[end - 1], 0) > 0):
        end -= 1
        if not part[end].isspace():
            surplus[part[end]] -= 1
    return part[:end].strip()


def closing(text: str, start: int, powershell: bool) -> int:
    """The index of the `)` that closes a substitution opened just before `start`."""
    depth, quote, i, heredocs = 1, None, start, []
    escape = "`" if powershell else "\\"
    while i < len(text):
        char = text[i]
        if quote:
            if char == escape and quote == '"':
                i += 1
            elif quote == '"' and text.startswith("$(", i):
                i = closing(text, i + 2, powershell)
            elif char == quote:
                quote = None
        elif char == escape:
            i += 1
        elif char in "'\"":
            quote = char
        elif not powershell and text.startswith("<<", i) and HEREDOC.match(text, i):
            opener = HEREDOC.match(text, i)
            heredocs.append(opener.group("tag"))
            i = opener.end()
            continue
        elif char == "\n" and heredocs:
            for tag in heredocs:
                end = re.compile(rf"^[ \t]*{re.escape(tag)}[ \t\r]*$", re.M).search(text, i + 1)
                i = end.end() if end else len(text)
            heredocs = []
            continue
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if not depth:
                return i
        i += 1
    return len(text)


def substitutions(text: str, powershell: bool, quoted: bool = False) -> list[str]:
    """The commands a part runs inside `$(...)`, backticks and `<(...)`. Single quotes make
    them plain text; `quoted` treats the whole text as inside double quotes."""
    found, double, i = [], False, 0
    escape = "`" if powershell else "\\"
    while i < len(text):
        char = text[i]
        if char == escape:
            i += 2
            continue
        if char == "'" and not double and not quoted:
            if not powershell and text[i - 1:i] == "$":
                i += 1
                while i < len(text) and text[i] != "'":
                    i += 2 if text[i] == "\\" else 1
            else:
                end = text.find("'", i + 1)
                i = len(text) if end < 0 else end
        elif char == '"' and not quoted:
            double = not double
        elif text.startswith("$(", i) or (not powershell and not double and not quoted
                                          and text[i:i + 2] in ("<(", ">(")):
            end = closing(text, i + 2, powershell)
            found.append(text[i + 2:end])
            i = end
        elif char == "`" and not powershell:
            end = i + 1
            while end < len(text) and text[end] != "`":
                end += 2 if text[end] == "\\" else 1
            found.append(text[i + 1:end])
            i = end
        i += 1
    return found


# Command position ----------------------------------------------------------

def bare_name(word: str) -> str:
    name = re.split(r"[\\/]", word.strip("\"'"))[-1]
    return re.sub(r"\.(?:exe|cmd|bat|ps1)$", "", name, flags=re.I).casefold()


def end_of_word(text: str, i: int) -> int:
    """Where a word ends whose `$(...)` may hold spaces and quotes, as in `X="$(date +%F)"`."""
    double = False
    while i < len(text) and (double or not text[i].isspace()):
        if text.startswith("$(", i):
            i = closing(text, i + 2, False)
        elif text[i] == "\\":
            i += 1
        elif text[i] == '"':
            double = not double
        elif text[i] == "`" or (text[i] == "'" and not double):
            i = text.find(text[i], i + 1)
            if i < 0:
                return len(text)
        i += 1
    return min(i, len(text))


def strip_wrappers(text: str) -> tuple[str, bool]:
    """``text`` from the first word that is not a keyword, assignment or wrapper, and
    whether xargs feeds it."""
    pos, piped = 0, False
    while True:
        found = WORD.match(text, pos)
        if not found:
            return text[pos:].strip(), piped
        word = found.group(1)
        variable = VARIABLE.match(text, pos)
        if variable:
            pos = variable.end()
            continue
        opening = OPENING.match(text, found.start(1))
        if opening:
            pos = opening.end()
            continue
        assigned = ASSIGNMENT.match(word)
        if assigned:
            pos = end_of_word(text, found.start(1))
            continue
        if word in KEYWORDS:
            pos = found.end()
            continue
        name = bare_name(word)
        if name not in WRAPPERS:
            return text[found.start(1):], piped
        piped = piped or name == "xargs"
        pos, takes, duration = found.end(), WRAPPERS[name], name == "timeout"
        while (option := WORD.match(text, pos)):
            value = option.group(1)
            if value.startswith("-"):
                if name == "command" and value in ("-v", "-V"):
                    return "", piped  # a lookup runs nothing
                pos = option.end()
                if value in takes and (skipped := WORD.match(text, pos)):
                    pos = skipped.end()
            elif duration or (name == "uv" and value == "run"):
                pos, duration = option.end(), False
            else:
                break


def inner_script(head: str) -> tuple[str, bool] | None:
    """The script a shell is handed as an argument, and whether it is PowerShell."""
    first = WORD.match(head)
    name = bare_name(first.group(1)) if first else ""
    if name not in SHELLS | POWERSHELLS | {"cmd"}:
        return None
    args = WORD.findall(head, first.end())
    flags = {"cmd": ("/c", "/k", "//c")}.get(name, ("-c", "-command"))
    if name in SHELLS:
        flag = next((n for n, w in enumerate(args) if re.fullmatch(r"-[a-z]*c", w)), None)
        if flag is not None:
            rest = args[flag + 1:flag + 2]
        else:  # a script on stdin, unless the shell is given a script file
            words, body = expanded_words(head[first.end():], False)
            stdin = "-s" in words or all(word.startswith("-") or re.fullmatch(r"-\w*o", before)
                                         for before, word in zip(["", *words], words))
            return (body, False) if body and stdin else None
    else:
        flag = next((n for n, w in enumerate(args) if w.casefold() in flags), None)
        rest = [] if flag is None else args[flag + 1:]
    script = " ".join(rest)
    script = script[1:] if script.startswith("$'") else script
    if len(rest) == 1 and len(script) > 1 and script[0] == script[-1] and script[0] in "'\"":
        script = script[1:-1].replace(*(('\\"', '"') if script[0] == '"' else (QUOTE_IN_QUOTES, "'")))
    # Backslashes are literal in cmd as they are in PowerShell.
    return (script, name not in SHELLS) if script else None


def carried_commands(words: list[str], body: str | None, shell: bool, carriers: Mapping[str, bool],
                     depth: int = 1) -> list[Command]:
    """The commands that a carrier such as `ssh <host>` or `kubectl exec <pod>` runs on its target.

    ``words`` follow the target. With ``shell``, a shell there reads them again, joined by
    spaces, or reads ``body`` (a heredoc or here-string) when there are none.
    """
    if depth > MAX_NESTING:
        return []
    script = " ".join(words if shell else map(plain_word, words))
    if body is not None:
        script = script.rstrip(" \t\r\n;&")
        script = f"{script} <<<{quoted_word(body)}" if script else body if shell else ""
    found = []
    for head, folder in _walk(script, "", False, depth, _readers(carriers)):
        folder = "" if folder.startswith("~") else folder  # the home folder there is not the one here
        for form in _forms(head, folder, False, carriers):
            args = ["$HOME" + arg[1:] if arg.startswith("~") else arg for arg in form.args]
            found.append(form._replace(args=args))
    return found


def script_index(args: list[str]) -> int | None:
    """Where an interpreter's arguments name the script file it runs."""
    for index, word in enumerate(args):
        if word.casefold() in ("-c", "-m", "-e", "-command"):
            return None
        if SCRIPT.fullmatch(word):
            return index
    return None


# Words and directories -----------------------------------------------------

def shell_words(text: str) -> list[str] | None:
    """Words as a shell reads them (quotes removed); None when the text does not parse.
    Backslashes stay literal so Windows paths survive; `2>file` and `*>file` lose their stream."""
    text = re.sub(r"(?<=\s)[\d*](?=[<>])", "", text)
    try:
        lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        lexer.escape = lexer.commenters = ""
        return list(lexer)
    except ValueError:
        return None


def expanded_words(text: str, powershell: bool) -> tuple[list[str], str | None]:
    """The words a program is given, with quotes and escapes resolved and redirections
    dropped, and the text of a heredoc or here-string. A substitution becomes `$_`."""
    words: list[str] = []
    word: list[str] | None = None
    body, target = None, ""  # target: the redirection whose word comes next
    escape = "`" if powershell else "\\"
    double, i = False, 0

    def finish() -> None:
        nonlocal word, body, target
        if word is not None:
            if target == "<<<":
                body = "".join(word)
            elif not target:
                words.append("".join(word))
            word, target = None, ""

    while i < len(text):
        char = text[i]
        if not double and (char.isspace() or char in "()"):  # a bracket here closes a subshell
            finish()
            i += 1
            continue
        if not double and (char in "<>" or text.startswith("&>", i)) and text[i + 1:i + 2] != "(":
            if word and "".join(word).isdigit() or word == ["*"]:
                word = None  # the stream of `2>file`
            finish()
            end = i
            while end < len(text) and text[end] in "<>&":
                end += 1
            target, i = text[i:end], end
            continue
        word = [] if word is None else word
        end = substitution_end(text, i, powershell, double)
        if end is not None:
            word.append("$_")
            i = end
        elif char == escape and i + 1 < len(text):
            following = text[i + 1]
            word.append(following if powershell or not double or following in '"\\$`' else char + following)
            i += 2
        elif char == '"':
            double = not double
            i += 1
        elif char == "'" and not double:
            ansi = not powershell and word[-1:] == ["$"]
            if ansi:
                word.pop()
            i += 1
            while i < len(text) and text[i] != "'":
                if ansi and text[i] == "\\":
                    i += 1
                    word.append({"n": "\n", "t": "\t"}.get(text[i:i + 1], text[i:i + 1]))
                else:
                    word.append(text[i])
                i += 1
            i += 1
        else:
            word.append(char)
            i += 1
    finish()
    return words, body


def substitution_end(text: str, i: int, powershell: bool, quoted: bool) -> int | None:
    """The index after the substitution that starts at ``i``, or None when none does."""
    if text.startswith("$(", i) or (not powershell and not quoted and text[i:i + 2] in ("<(", ">(")):
        return closing(text, i + 2, powershell) + 1
    if text[i] != "`" or powershell:
        return None
    i += 1
    while i < len(text) and text[i] != "`":
        i += 2 if text[i] == "\\" else 1
    return i + 1


def expanded_heredoc(body: str) -> str:
    """An unquoted heredoc's body as its reader sees it, with `$_` for each substitution."""
    kept, i = [], 0
    while i < len(body):
        if body[i] == "\\" and body[i + 1:i + 2] in ("$", "`", "\\"):
            kept.append(body[i + 1])
            i += 2
            continue
        end = substitution_end(body, i, False, True)
        kept.append(body[i] if end is None else "$_")
        i = i + 1 if end is None else end
    return "".join(kept)


def arguments(text: str) -> list[str]:
    """The arguments of one command, without redirections and their targets."""
    words = shell_words(text)
    if words is None:
        words = text.split()
    kept, skip = [], False
    for word in words:
        if skip:
            skip = False
        elif word and not word.strip("();<>|&"):
            if "<" not in word and ">" not in word:
                break  # a control operator ends the command
            skip = True
        else:
            kept.append(word)
    return kept


def absolute(path: str) -> bool:
    return path.startswith(("/", "~", "\\")) or re.match(r"[A-Za-z]:", path) is not None


def resolve(path: str, cwd: str) -> str:
    """``path`` as the command sees it, or "" when its directory is unknown."""
    if absolute(path):
        return path
    if not absolute(cwd) or len(cwd) > MAX_FOLDER:
        return ""
    return posixpath.normpath(f"{cwd}/{path}".replace("\\", "/"))


def change_directory(part: str, cwd: str, stack: list[str]) -> str | None:
    """The working directory after `part` ("" for unknown), or None when `part` is no `cd`."""
    first = WORD.match(part)
    name = first.group(1).casefold() if first else ""
    if name in POPD_NAMES:
        return stack.pop() if stack else ""
    if name not in CD_NAMES:
        return None
    if name.startswith("push"):
        stack.append(cwd)
    paths = [word for word in arguments(part[first.end():]) if word == "-" or not re.match(r"-|/d$", word, re.I)]
    if len(paths) != 1 or paths[0] == "-" or "$" in paths[0]:
        return ""
    return resolve(paths[0], cwd)
