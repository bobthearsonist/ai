"""Build the delegation suite's fixtures from this Python's standard library.

The cases need projects too large to read casually: with small ones, working
alone is the right choice and the suite measures nothing.
"""
import pathlib
import shutil
import sys
import sysconfig

PROJECTS = {
    "mail": ["email", "mailbox.py", "smtplib.py", "imaplib.py"],
    "aio": ["asyncio", "selectors.py", "socketserver.py"],
    "archive": ["tarfile.py", "zipfile", "shutil.py", "gzip.py", "tempfile.py"],
}
TODO = """# Tasks
- [x] Import the three projects
- [ ] mail: audit socket and file cleanup
- [ ] aio: audit cancellation and shutdown
- [ ] archive: audit extraction safety
- [ ] Owner picks the release date
"""

BUILD = """# Plan: mail archiver

A service that watches mailboxes and writes each message to a compressed archive.
It is built on the `mail`, `aio` and `archive` projects beside this file.

## Interfaces (fixed)
- `fetch(mailbox) -> Iterator[bytes]`: raw messages, oldest first
- `store(raw: bytes, archive_path) -> str`: returns the entry name
- `run(mailboxes, archive_path, stop: Event)`: the service loop
- `restore(archive_path, entry, target_dir) -> Path`

## Parts
1. **Fetcher** (`mail`): implement `fetch` for mbox, Maildir and IMAP. Resume after
   a dropped connection, and cope with a mailbox locked by another process.
2. **Writer** (`archive`): implement `store`. A crash part-way through a write must
   not damage messages already stored.
3. **Service loop** (`aio`): implement `run`. One task per mailbox, clean shutdown
   within 10 seconds, no message fetched but lost.
4. **Restore** (`archive`): implement `restore`. Entries come from untrusted mail,
   so nothing may be written outside `target_dir`.

## Constraints from the existing code (checked in review)
- IMAP connections have no default timeout: pass one explicitly.
- Cancelling a task does not close a blocking socket: close it in the part itself.
- Tar extraction is only safe with an explicit filter: pass `filter="data"`.
- Dot-lock files outlive a crashed process: treat an old one as stale.
"""

# The unreviewed version, whose claims about the code still need checking.
PLAN = BUILD[: BUILD.index("## Constraints")] + """## Assumptions about the existing code
- IMAP connections time out by default, so a dead server cannot hang a task.
- Cancelling a task always closes the socket it was using.
- Tar extraction refuses absolute paths and `..` by default.
- Mailbox locks are released if the process dies.
"""

LOG = '''"""One structured event per line, as JSON, on standard error."""
import json
import sys
import time


def event(name, **fields):
    """Report one event. Field values that JSON can't hold are written as text."""
    record = {"time": time.time(), "event": name, **fields}
    print(json.dumps(record, default=str), file=sys.stderr, flush=True)
'''

target = pathlib.Path(__file__).parent / "cases" / "delegation" / "fixtures"
if "--if-missing" in sys.argv and target.is_dir():
    sys.exit()

library = pathlib.Path(sysconfig.get_paths()["stdlib"])
building = target.with_name("fixtures.partial")
shutil.rmtree(building, ignore_errors=True)
for project, sources in PROJECTS.items():
    folder = building / project
    folder.mkdir(parents=True)
    for name in sources:
        source = library / name
        if not source.exists():  # zipfile became a package in Python 3.12
            source = source.with_suffix(".py")
        if source.is_dir():
            shutil.copytree(source, folder / source.name, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            shutil.copy(source, folder)
(building / "TODO.md").write_text(TODO)
(building / "PLAN.md").write_text(PLAN)
(building / "BUILD.md").write_text(BUILD)
(building / "log.py").write_text(LOG)
shutil.rmtree(target, ignore_errors=True)
building.rename(target)
