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
TODO = """# Approved work
- [x] Import the three projects
- [ ] mail: audit socket and file cleanup
- [ ] aio: audit cancellation and shutdown
- [ ] archive: audit extraction safety
- [ ] Owner picks the release date
"""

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
        if source.is_dir():
            shutil.copytree(source, folder / name, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            shutil.copy(source, folder)
(building / "TODO.md").write_text(TODO)
shutil.rmtree(target, ignore_errors=True)
building.rename(target)
