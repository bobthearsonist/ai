"""Create the benchmark template repo and hidden grader tests.

Five Haiku-tier tasks against a tiny Python package. Each task has a
spec (what the worker sees), the files it may need, a visible test
command, and hidden grader tests kept outside the repo.
"""
import json, os, shutil, subprocess, textwrap, sys

ROOT = os.path.dirname(os.path.abspath(__file__))
# Generated files go to BENCH_WORK (default: a temp dir) so nothing lands in the repo.
WORK = os.environ.get("BENCH_WORK") or sys.exit("set BENCH_WORK")
TPL = os.path.join(WORK, "template")
GRADE = os.path.join(WORK, "grader")

def w(base, rel, body):
    p = os.path.join(base, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        f.write(textwrap.dedent(body).lstrip("\n"))

shutil.rmtree(TPL, ignore_errors=True)
shutil.rmtree(GRADE, ignore_errors=True)

# ---------------- package source ----------------
w(TPL, "app/__init__.py", "")
w(TPL, "app/textutils.py", '''
    def slugify(text: str, max_len: int = 50) -> str:
        """See TASK t1."""
        raise NotImplementedError
''')
w(TPL, "app/durations.py", '''
    import re

    _UNITS = {"h": 3600, "m": 60, "s": 1}

    def parse_duration(s: str) -> int:
        """Parse strings like "1h30m", "45s", "2h" into total seconds."""
        total = 0
        for amount, unit in re.findall(r"(\\d+)([hms])", s):
            total = int(amount) * _UNITS[unit]
        return total
''')
w(TPL, "app/money.py", '''
    _SYMBOLS = {"USD": "$", "EUR": "€", "JPY": "¥"}

    def format_price(amount: float, currency: str = "USD") -> str:
        symbol = _SYMBOLS.get(currency, currency + " ")
        return f"{symbol}{amount:,.2f}"
''')
w(TPL, "app/report.py", '''
    from app.money import format_price

    def line_item(name: str, amount: float, currency: str) -> str:
        return f"{name}: {format_price(amount, currency)}"

    def total_line(amounts: list[float], currency: str) -> str:
        return f"TOTAL: {format_price(sum(amounts), currency)}"
''')
w(TPL, "app/lists.py", '''
    def chunk(items: list, n: int) -> list[list]:
        """Split items into consecutive chunks of size n (last may be shorter).

        Raises ValueError if n < 1.
        """
        if n < 1:
            raise ValueError("n must be >= 1")
        return [items[i:i + n] for i in range(0, len(items), n)]
''')
w(TPL, "app/inventory.py", '''
    class Inventory:
        def __init__(self):
            self.stock: dict[str, int] = {}

        def add(self, sku: str, qty: int) -> None:
            if not isinstance(qty, int) or qty <= 0:
                raise ValueError(f"qty must be a positive int, got {qty!r}")
            self.stock[sku] = self.stock.get(sku, 0) + qty

        def remove(self, sku: str, qty: int) -> None:
            if not isinstance(qty, int) or qty <= 0:
                raise ValueError(f"qty must be a positive int, got {qty!r}")
            if self.stock.get(sku, 0) < qty:
                raise ValueError(f"not enough {sku}")
            self.stock[sku] -= qty

        def reserve(self, sku: str, qty: int) -> None:
            if not isinstance(qty, int) or qty <= 0:
                raise ValueError(f"qty must be a positive int, got {qty!r}")
            if self.stock.get(sku, 0) < qty:
                raise ValueError(f"not enough {sku}")
''')
# visible tests (the worker may run these)
w(TPL, "tests/__init__.py", "")
w(TPL, "tests/test_durations.py", '''
    from app.durations import parse_duration

    def test_combined():
        assert parse_duration("1h30m") == 5400

    def test_single():
        assert parse_duration("45s") == 45
''')
w(TPL, "tests/test_money.py", '''
    from app.money import format_price

    def test_usd_default():
        assert format_price(1234.5) == "$1,234.50"
''')
w(TPL, "conftest.py", "")

# ---------------- tasks ----------------
TASKS = {
    "t1_implement": {
        "spec": (
            "Implement slugify(text, max_len=50) in app/textutils.py. Rules: lowercase; "
            "replace every run of characters that are not a-z or 0-9 with a single hyphen; "
            "strip leading and trailing hyphens; if the result is longer than max_len, cut it "
            "to max_len and strip any trailing hyphen again; return '' for input with no "
            "letters or digits. Add tests for it in tests/test_textutils.py."
        ),
        "files": ["app/textutils.py"],
    },
    "t2_bugfix": {
        "spec": (
            "tests/test_durations.py::test_combined fails: parse_duration('1h30m') returns 1800 "
            "instead of 5400. Fix the bug in app/durations.py. Do not change the tests."
        ),
        "files": ["app/durations.py", "tests/test_durations.py"],
    },
    "t3_param": {
        "spec": (
            "Add a keyword parameter decimals: int = 2 to format_price in app/money.py that controls "
            "how many decimal places are shown (keep thousands separators). Then update app/report.py "
            "so both line_item and total_line show 0 decimals when currency == 'JPY' and 2 otherwise. "
            "Existing behaviour for other callers must not change."
        ),
        "files": ["app/money.py", "app/report.py", "tests/test_money.py"],
    },
    "t4_tests": {
        "spec": (
            "Write thorough pytest unit tests for chunk() in app/lists.py, in a new file "
            "tests/test_lists.py. Cover: even split, uneven split (shorter last chunk), n larger "
            "than the list, empty list, n == 1, and the ValueError for n < 1 (including n == 0 and "
            "negative n). Do not change app/lists.py."
        ),
        "files": ["app/lists.py"],
    },
    "t5_refactor": {
        "spec": (
            "Refactor app/inventory.py: the positive-int check on qty is duplicated in add, remove and "
            "reserve. Extract it into a module-level helper function _require_positive(qty) that raises "
            "the same ValueError with the same message, and call it from all three methods. Also extract "
            "the duplicated stock check into a method _require_stock(self, sku, qty) used by remove and "
            "reserve. Behaviour must not change."
        ),
        "files": ["app/inventory.py"],
    },
}
with open(os.path.join(WORK, "tasks.json"), "w") as f:
    json.dump(TASKS, f, indent=2)

# ---------------- hidden grader tests ----------------
w(GRADE, "t1_implement/test_grade.py", '''
    from app.textutils import slugify

    def test_basic():
        assert slugify("Hello, World!") == "hello-world"
    def test_runs():
        assert slugify("  a -- b__c  ") == "a-b-c"
    def test_empty():
        assert slugify("!!!") == ""
        assert slugify("") == ""
    def test_truncate_strips():
        assert slugify("abc def ghi", max_len=4) == "abc"
    def test_truncate_exact():
        assert slugify("abcdef", max_len=3) == "abc"
    def test_unicode_nonascii_is_separator():
        assert slugify("café au lait") == "caf-au-lait"
    def test_default_len():
        assert len(slugify("x" * 80)) == 50
    def test_worker_wrote_tests():
        import os
        assert os.path.exists("tests/test_textutils.py")
''')
w(GRADE, "t2_bugfix/test_grade.py", '''
    from app.durations import parse_duration

    def test_combined():
        assert parse_duration("1h30m") == 5400
    def test_three_units():
        assert parse_duration("2h5m10s") == 7510
    def test_single():
        assert parse_duration("45s") == 45
        assert parse_duration("2h") == 7200
    def test_empty():
        assert parse_duration("") == 0
''')
w(GRADE, "t3_param/test_grade.py", '''
    import inspect
    from app.money import format_price
    from app.report import line_item, total_line

    def test_default_unchanged():
        assert format_price(1234.5) == "$1,234.50"
        assert format_price(3, "EUR") == "€3.00"
    def test_decimals_kw():
        assert format_price(1234.5678, decimals=3) == "$1,234.568"
        assert format_price(1234.5, "USD", decimals=0) == "$1,234"
    def test_signature_default():
        assert inspect.signature(format_price).parameters["decimals"].default == 2
    def test_report_jpy():
        assert line_item("Tea", 1500, "JPY") == "Tea: ¥1,500"
        assert total_line([1000, 250.4], "JPY") == "TOTAL: ¥1,250"
    def test_report_usd():
        assert line_item("Tea", 15, "USD") == "Tea: $15.00"
        assert total_line([1, 2.5], "USD") == "TOTAL: $3.50"
''')
# t4 is graded by mutation: worker tests must pass on the real impl and
# fail on each mutant.
w(GRADE, "t4_tests/mutants.py", '''
    MUTANTS = {
        "drop_last": "def chunk(items, n):\\n    if n < 1:\\n        raise ValueError('n must be >= 1')\\n    return [items[i:i + n] for i in range(0, len(items) - len(items) % n, n)]\\n",
        "no_raise": "def chunk(items, n):\\n    if n < 1:\\n        return []\\n    return [items[i:i + n] for i in range(0, len(items), n)]\\n",
        "zero_ok": "def chunk(items, n):\\n    if n < 0:\\n        raise ValueError('n must be >= 1')\\n    if n == 0:\\n        return [items]\\n    return [items[i:i + n] for i in range(0, len(items), n)]\\n",
        "empty_wrong": "def chunk(items, n):\\n    if n < 1:\\n        raise ValueError('n must be >= 1')\\n    if not items:\\n        return [[]]\\n    return [items[i:i + n] for i in range(0, len(items), n)]\\n",
    }
''')
w(GRADE, "t5_refactor/test_grade.py", '''
    import ast, pytest
    from app.inventory import Inventory
    import app.inventory as inv

    def test_helpers_exist_and_used():
        src = open(inv.__file__).read()
        tree = ast.parse(src)
        fns = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
        assert "_require_positive" in fns
        assert hasattr(Inventory, "_require_stock")
        assert src.count("_require_positive(") >= 4  # def + 3 calls
        assert src.count("_require_stock(") >= 3     # def + 2 calls
        assert src.count("isinstance(qty, int)") == 1
    def test_behaviour():
        i = Inventory()
        i.add("a", 5)
        i.remove("a", 2)
        assert i.stock["a"] == 3
        i.reserve("a", 3)
        with pytest.raises(ValueError, match="positive int"):
            i.add("a", 0)
        with pytest.raises(ValueError, match="positive int"):
            i.remove("a", -1)
        with pytest.raises(ValueError, match="positive int"):
            i.reserve("a", 1.5)
        with pytest.raises(ValueError, match="not enough a"):
            i.remove("a", 99)
        with pytest.raises(ValueError, match="not enough b"):
            i.reserve("b", 1)
''')
print("template and grader written; tasks:", ", ".join(TASKS))
