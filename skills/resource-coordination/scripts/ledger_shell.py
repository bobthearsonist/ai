"""Reads shell text: which commands a tool call runs, and in which directory.

One reader turns a Bash or PowerShell line into commands with their words, quotes already
removed, and with what they run in substitutions. ``commands()`` then looks through wrappers
(``sudo``, ``env``, ``xargs``) and ``shell -c`` scripts, and tracks ``cd``. Text that is only
quoted, searched or printed is never a command. The text, the nesting and the total read are
capped, so a long line costs time in proportion to its length.
"""
from __future__ import annotations

import posixpath
import re
from typing import Collection, Iterator, NamedTuple

MAX_COMMAND = 100_000  # characters read of one tool call
MAX_TOTAL = 1_000_000  # characters read of it in all, with the scripts inside it
MAX_FOLDER = 4096      # a longer working directory counts as unknown
MAX_NESTING = 5        # `shell -c` scripts and carried commands inside one another
MAX_BRACKETS = 40      # substitutions inside one another
COORDINATOR_SCRIPTS = {"resource_room.py", "guard.py"}

PLAIN = re.compile(r"""[^\s'"\\`$;&|(){}<>#@]+""")
PLAIN_UP_TO = {'"': re.compile(r'[^"\\`$]+'), "}": re.compile(r"""[^"'}\\`$]+"""), "": re.compile(r"[^\\`$]+")}
ANSI = re.compile(r"((?:[^'\\]|\\.)*)'?", re.S)
HEREDOC = re.compile(r"""<<-?[ \t]*(?:(?P<q>['"])|(?P<escaped>\\))?(?P<tag>[A-Za-z_][\w.-]*)(?(q)(?P=q))""")
KEYWORDS = {"then", "do", "else", "elif", "if", "while", "until", "try", "finally", "exec", "builtin",
            "&", "!", "{", "(", ".", "return", "-not"}
ASSIGNMENT = re.compile(r"[A-Za-z_]\w*\+?=")
CAST = re.compile(r"\[[\w.]+(?:\[\])?\]")  # PowerShell: `[string]$x = ...`
VARIABLE = re.compile(r"\$[\w:.]+(?:\[[^\]]*\])?(?P<sign>[-+*/]?=)?")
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
INTERPRETER = re.compile(r"python[\d.]*|py|node|" + "|".join(sorted(SHELLS | POWERSHELLS)))
SCRIPT = re.compile(r"[^-].*\.(?:py|js|mjs|cjs|ts|sh|ps1)", re.I | re.S)
CD_NAMES = {"cd", "chdir", "sl", "set-location", "pushd", "push-location"}
POPD_NAMES = {"popd", "pop-location"}


class Command(NamedTuple):
    program: str        # bare name: no folder, no .exe, lower case
    args: list[str]     # quotes removed, redirections dropped; `$_` stands for a substitution
    cwd: str            # "" when unknown
    body: str | None    # the heredoc or here-string on its standard input


# Reading -------------------------------------------------------------------

class Simple:
    """One command as written: its words, its input and what it runs in substitutions."""

    def __init__(self, source: Simple | None = None) -> None:
        self.words: list[str] = []
        self.own: str | None = None  # its heredoc or here-string
        self.source = source         # the command that is piped into it
        self.inner: list[list] = []  # what each substitution runs, as `Reader.read` gives it

    def body(self) -> str | None:
        at = self
        while at.own is None and at.source is not None:
            at = at.source
        if at is not self:
            self.source = at  # a long pipeline is walked only once
        return at.own


class Reader:
    """Reads one text from start to end. Substitutions are read where they stand, so quotes,
    brackets and heredocs inside them cannot be mistaken for those around them."""

    def __init__(self, text: str, powershell: bool) -> None:
        self.text, self.powershell, self.at, self.depth = text, powershell, 0, 0
        self.escape = "`" if powershell else "\\"
        self.pairs: dict[int, int] | None = None  # where each "(" is closed
        self.heredocs: list[tuple[Simple, str, bool]] = []  # those whose body starts at the next line

    def read(self, inside: bool = False) -> list[Simple | str]:
        """The commands up to the end, or to the `)` that closes what is ``inside``. A Bash
        subshell leaves "(" and ")" between them."""
        text, items = self.text, []
        command, word, target, opened = Simple(), None, "", 0

        def finish() -> None:
            nonlocal word, target
            if word is not None:
                if target == "<<<":
                    command.own = "".join(word)
                elif not target:
                    command.words.append("".join(word))
                word, target = None, ""

        def end(piped: bool = False) -> None:
            nonlocal command, target
            finish()
            target = ""
            if command.words or command.inner:
                items.append(command)
            command = Simple(command if piped else None)

        while self.at < len(text):
            char, start = text[self.at], self.at
            if plain := PLAIN.match(text, start):
                word = word or []
                word.append(plain.group())
                self.at = plain.end()
                continue
            following = text[start + 1:start + 2]
            self.at += 1
            if char == "\n":
                end()
                self._bodies()
            elif char.isspace():
                finish()
            elif char == "#" and word is None:
                self._skip_to("\n", keep=True)
            elif char in "<>" or (char == "&" and following == ">"):
                if self.powershell and following == "#" and char == "<":
                    self._skip_to("#>")
                elif not self.powershell and following == "(" and char != "&":
                    self.at += 1
                    word = word or []
                    word += self._substitution(command)
                else:
                    if word is not None and ("".join(word).isdigit() or word == ["*"]):
                        word = None  # the stream of `2>file`
                    finish()
                    heredoc = None if self.powershell or text[start:start + 3] == "<<<" else HEREDOC.match(text, start)
                    if heredoc:
                        self.heredocs.append((command, heredoc["tag"], bool(heredoc["q"] or heredoc["escaped"])))
                        self.at = heredoc.end()
                    else:
                        while text[self.at:self.at + 1] in ("<", ">", "&", "|") and text[self.at - 1] in "<>&":
                            self.at += 1
                        target = text[start:self.at]
            elif char in ";&|":
                end(piped=char == "|" and following != "|" and text[start - 1:start] != "|")
            elif char == ")" and inside and not opened:
                end()
                return items
            elif char == "(" and self._arithmetic(start, command):
                end()
            elif char == "(" and not self.powershell and word and ASSIGNMENT.fullmatch("".join(word)):
                array = Simple()  # its words are values, but the substitutions among them run
                word += self._substitution(array)
                command.inner += [inner for item in sum(array.inner, []) if item not in ("(", ")") for inner in item.inner]
            elif char in "()" and not self.powershell:
                end()
                opened += 1 if char == "(" else -1
                items.append(char)
            elif char == "(":
                word = word or []
                word += self._substitution(command)
            elif char in "{}" and self.powershell:
                end()
            elif char == self.escape and (following == "\n" or text.startswith("\r\n", self.at)):
                self._skip_to("\n")  # a continued line
                if self.powershell:
                    finish()
            else:
                word = word or []
                word += self._piece(char, start, command, word)
        end()
        self._bodies()
        return items

    def _piece(self, char: str, start: int, command: Simple, word: list[str]) -> list[str]:
        """What a quote, an escape or a `$` adds to a word."""
        text, following = self.text, self.text[start + 1:start + 2]
        if char == self.escape and following:
            self.at += 1
            # Bash would drop every backslash; keeping it before a letter lets Windows paths survive.
            return [following if self.powershell or not following.isalnum() else char + following]
        if char == "@" and self.powershell and following in ("'", '"') \
                and text[start + 2:start + 4].lstrip("\r").startswith("\n"):
            first = text.index("\n", start) + 1
            self.at = first - 1
            self._skip_to("\n" + following + "@")
            body = text[first:max(first, self.at - 3)]
            return [body] if following == "'" else [self._expanded(body, command)]
        if char == "'":
            if not self.powershell and word and word[-1].endswith("$"):
                word[-1] = word[-1][:-1]
                return [self._ansi()]
            end = text.find("'", self.at)
            self._skip_to("'")
            return [text[start + 1:end] if end >= 0 else text[start:]]  # an open quote stays, as unreadable
        if char == '"':
            return [self._quoted(command, '"')]
        return self._dollar(char, start, command) or [char]

    def _dollar(self, char: str, start: int, command: Simple, quoted: bool = False) -> list[str]:
        """The substitution at ``start`` as `$_`, or nothing when none starts there. ``quoted``
        is whether it stands inside double quotes or a heredoc."""
        text = self.text
        if char == "`" and not self.powershell:
            end = start + 1
            while end < len(text) and text[end] != "`":
                end += 2 if text[end] == "\\" else 1
            self.at = end + 1
            if self.depth < MAX_BRACKETS:
                inner = Reader(text[start + 1:end], False)
                inner.depth = self.depth + 1
                command.inner.append(inner.read())
            return ["$_"]
        if text.startswith("$(", start):
            if self._arithmetic(start + 1, command):
                return ["$_"]
            self.at = start + 2
            return self._substitution(command)
        if text.startswith("${", start):
            self.at = start + 2
            if self.depth >= MAX_BRACKETS:
                self._skip_to("}")
                return ["$_"]
            self.depth += 1
            inside = self._quoted(command, "}", quoted)
            self.depth -= 1
            return ["${" + inside + "}"]
        return []

    def _arithmetic(self, start: int, command: Simple) -> bool:
        """Reads Bash's `((...))` at ``start``, if one is there: only the substitutions inside it
        run, and its `<<` opens no heredoc."""
        if self.powershell or not self.text.startswith("((", start):
            return False
        if self.pairs is None:
            self.pairs, waiting = {}, []
            for found in re.finditer(r"\\.|[()]", self.text, re.S):
                if found.group() == "(":
                    waiting.append(found.start())
                elif found.group() == ")" and waiting:
                    self.pairs[waiting.pop()] = found.start()
        end = self.pairs.get(start)
        if end is None or self.pairs.get(start + 1) != end - 1:
            return False
        self.at = end + 1
        self._expanded(self.text[start + 2:end - 1], command)
        return True

    def _expanded(self, body: str, command: Simple) -> str:
        """A heredoc or here-string body as its reader sees it; its substitutions belong to ``command``."""
        if self.depth >= MAX_BRACKETS:
            return body
        inner = Reader(body, self.powershell)
        inner.depth = self.depth + 1
        return inner._quoted(command)

    def _substitution(self, command: Simple) -> list[str]:
        """Reads up to the closing bracket."""
        if self.depth < MAX_BRACKETS:
            self.depth += 1
            command.inner.append(self.read(inside=True))
            self.depth -= 1
        return ["$_"]

    def _quoted(self, command: Simple, close: str = "", quoted: bool = True) -> str:
        """Text up to the quote or brace that closes it, or a whole heredoc body when nothing does."""
        text, found = self.text, []
        while self.at < len(text):
            if plain := PLAIN_UP_TO[close].match(text, self.at):
                found.append(plain.group())
                self.at = plain.end()
                continue
            start, char = self.at, text[self.at]
            self.at += 1
            if char == close:
                return "".join(found)
            if char == '"' and close == "}":
                found.append(self._quoted(command, '"'))
            elif char == "'" and found and found[-1].endswith("$"):
                found.append(self._ansi())
            elif char == "'" and not (quoted and text[start - 1].isalnum() and text[self.at:self.at + 1].isalnum()) \
                    and (end := text.find("'", self.at)) >= 0:
                # In `${...}` it quotes, except for an apostrophe as in `"${x:-it's}"`. Inside double
                # quotes it hides a `"` or `}`, but substitutions still run.
                inside, self.at = text[self.at:end], end + 1
                found.append(self._expanded(inside, command) if quoted else inside)
            elif char == self.escape and self.at < len(text):
                following = text[self.at]
                self.at += 1
                if following != "\n":
                    kept = "" if self.powershell or following in close + "\\$`" else char
                    found.append(kept + following)
            else:
                found += self._dollar(char, start, command, quoted) or [char]
        return "".join(found) + close  # an open quote stays, as unreadable

    def _ansi(self) -> str:
        """The rest of `$'...'`, where a backslash escapes."""
        found = ANSI.match(self.text, self.at)
        self.at = found.end()
        return re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t"}.get(m[1], m[1]), found[1], flags=re.S)

    def _skip_to(self, mark: str, keep: bool = False) -> None:
        end = self.text.find(mark, self.at)
        self.at = len(self.text) if end < 0 else end if keep else end + len(mark)

    def _bodies(self) -> None:
        """Reads the bodies of the heredocs opened on the line that just ended."""
        waiting, self.heredocs = self.heredocs, []
        for command, tag, literal in waiting:
            lines = []
            while self.at < len(self.text):
                start = self.at
                self._skip_to("\n")
                line = self.text[start:self.at]
                if line.strip() == tag:
                    break
                lines.append(line)
            body = "".join(lines)
            command.own = body if literal else self._expanded(body, command)


# Commands ------------------------------------------------------------------

def commands(text: str, cwd: str = "", powershell: bool = False,
             programs: Collection[str] | None = None) -> list[Command]:
    """The commands ``text`` runs, in order. ``programs`` limits the result to those bare names.

    What a program such as ssh carries to another machine is not a command of this one: see
    ``carried_commands``. Calls to the coordinator and the guard are left out, so no rule can stop one.
    """
    folded = text[:MAX_COMMAND].casefold()
    if programs is not None and not any(name in folded for name in programs):
        return []
    found = []
    for command in Walk().script(text[:MAX_COMMAND], cwd, powershell, 0):
        forms = _forms(command)
        if not any(form.program in COORDINATOR_SCRIPTS for form in forms):
            found += [form for form in forms if programs is None or form.program in programs]
    return found


def carried_commands(words: list[str], body: str | None, shell: bool, depth: int = 1) -> list[Command]:
    """The commands that a carrier such as `ssh <host>` or `kubectl exec <pod>` runs on its target.

    ``words`` follow the target. With ``shell``, a shell there reads them again, joined by
    spaces, or reads ``body`` (a heredoc or here-string) when there are none.
    """
    if depth > MAX_NESTING:
        return []
    if shell:
        run = Walk().script(" ".join(words) if words else body or "", "", False, depth, body if words else None)
    else:
        simple = Simple()
        simple.words, simple.own = list(words), body
        run = Walk().run([simple], "", False, depth)
    found = []
    for command in run:
        for form in _forms(command):
            # The home folder there is not the one here.
            args = ["$HOME" + arg[1:] if arg.startswith("~") else arg for arg in form.args]
            found.append(form._replace(args=args, cwd="" if form.cwd.startswith("~") else form.cwd))
    return found


def _forms(command: Command) -> list[Command]:
    """The command, and again without its interpreter when it runs a script."""
    script = script_index(command.args) if INTERPRETER.fullmatch(command.program) else None
    if script is None:
        return [command]
    # `python3 tools/app.py stop` also reads as `app.py stop`.
    return [command, command._replace(program=bare_name(command.args[script]), args=command.args[script + 1:])]


class Walk:
    """Follows what one tool call runs, through the scripts inside it."""

    def __init__(self) -> None:
        self.left = MAX_TOTAL

    def script(self, text: str, cwd: str, powershell: bool, depth: int, stdin: str | None = None) -> Iterator[Command]:
        self.left -= len(text)
        if depth <= MAX_NESTING and self.left >= 0:
            yield from self.run(Reader(text, powershell).read(), cwd, powershell, depth, stdin)

    def run(self, items: list[Simple | str], cwd: str, powershell: bool, depth: int,
            stdin: str | None = None) -> Iterator[Command]:
        folders: list[str] = []  # for popd
        outer: list[str] = []    # a subshell keeps its directory changes to itself
        for item in items:
            if item == "(":
                outer.append(cwd)
                continue
            if item == ")":
                cwd = outer.pop() if outer else cwd
                continue
            for inner in item.inner:
                yield from self.run(inner, cwd, powershell, depth)
            words = strip_wrappers(item.words)
            if not words:
                continue
            moved = change_directory(words, cwd, folders)
            if moved is not None:
                cwd = moved
                continue
            body = item.body()
            command = Command(bare_name(words[0]), words[1:], cwd, stdin if body is None else body)
            yield command
            script = inner_script(command)
            if script is not None:
                yield from self.script(script, cwd, command.program not in SHELLS, depth + 1, command.body)


def bare_name(word: str) -> str:
    name = re.split(r"[\\/]", word)[-1]
    return re.sub(r"\.(?:exe|cmd|bat|ps1)$", "", name, flags=re.I).casefold()


def strip_wrappers(words: list[str]) -> list[str]:
    """``words`` from the first that is not a keyword, assignment or wrapper."""
    at, piped = 0, False
    while at < len(words):
        word = words[at]
        if word.startswith(("[", "$")):
            cast = CAST.match(word)
            word = word[cast.end():] if cast else word
            if not word:
                at += 1
                continue
            variable = VARIABLE.match(word)
            if variable and (variable["sign"] or re.fullmatch(r"[-+*/]?=", "".join(words[at + 1:at + 2]))):
                rest = word[variable.end():]
                if variable["sign"] and rest:
                    words = [*words[:at], rest, *words[at + 1:]]
                else:
                    at += 1 if variable["sign"] else 2
                continue
        if word == "function":
            at += 2  # and its name
            continue
        if word in KEYWORDS or ASSIGNMENT.match(word):
            at += 1
            continue
        name = bare_name(word)
        if name not in WRAPPERS:
            break
        at, duration = at + 1, name == "timeout"
        piped = piped or name == "xargs"
        while at < len(words):
            if words[at].startswith("-"):
                if name == "command" and words[at] in ("-v", "-V"):
                    return []  # a lookup runs nothing
                at += 2 if words[at] in WRAPPERS[name] else 1
            elif duration or (name == "uv" and words[at] == "run"):
                at, duration = at + 1, False
            else:
                break
    # xargs adds arguments nobody can read here.
    return words[at:] + ["$xargs"] if piped and at < len(words) else words[at:]


def inner_script(command: Command) -> str | None:
    """The script a shell is handed, as an argument or on its standard input."""
    args = command.args
    if command.program in SHELLS:
        flag = next((n for n, word in enumerate(args) if re.fullmatch(r"-[a-z]*c", word)), None)
        if flag is not None:
            return "".join(args[flag + 1:flag + 2])
        options = all(word.startswith("-") or re.fullmatch(r"-\w*o", before) for before, word in zip(["", *args], args))
        return command.body if options or "-s" in args else None
    if command.program in POWERSHELLS | {"cmd"}:
        flags = ("/c", "/k", "//c") if command.program == "cmd" else ("-c", "-command")
        flag = next((n for n, word in enumerate(args) if word.casefold() in flags), None)
        return None if flag is None else " ".join(args[flag + 1:])
    return None


def script_index(args: list[str]) -> int | None:
    """Where an interpreter's arguments name the script file it runs."""
    for index, word in enumerate(args):
        if word.casefold() in ("-c", "-m", "-e", "-command"):
            return None
        if SCRIPT.fullmatch(word):
            return index
    return None


# Directories ---------------------------------------------------------------

def absolute(path: str) -> bool:
    return path.startswith(("/", "~", "\\")) or re.match(r"[A-Za-z]:", path) is not None


def resolve(path: str, cwd: str) -> str:
    """``path`` as the command sees it, or "" when its directory is unknown."""
    if absolute(path):
        return path
    if not absolute(cwd) or len(cwd) > MAX_FOLDER:
        return ""
    return posixpath.normpath(f"{cwd}/{path}".replace("\\", "/"))


def change_directory(words: list[str], cwd: str, folders: list[str]) -> str | None:
    """The working directory after a `cd` ("" for unknown), or None when ``words`` are no `cd`."""
    name = words[0].casefold()
    if name in POPD_NAMES:
        return folders.pop() if folders else ""
    if name not in CD_NAMES:
        return None
    if name.startswith("push"):
        folders.append(cwd)
    paths = [word for word in words[1:] if word == "-" or not re.match(r"-|/d$", word, re.I)]
    if len(paths) != 1 or paths[0] == "-" or "$" in paths[0]:
        return ""
    return resolve(paths[0], cwd)
