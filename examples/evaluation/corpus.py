"""Project-owned Python defects and held-out acceptance tests."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from textwrap import dedent

from fixforge.intelligence import read_sources
from fixforge.store import digest

HERE = Path(__file__).resolve().parent


@dataclass(frozen=True)
class Probe:
    arguments: tuple
    expected: object = None
    error: str | None = None
    preserve_arguments: bool = False


@dataclass(frozen=True)
class Case:
    category: str
    title: str
    issue: str
    files: dict[str, str]
    example_test: str
    acceptance: str
    reference: dict[str, str]


def unittest_module(module: str, function: str, probes: tuple[Probe, ...], name: str) -> str:
    lines = ["import unittest", f"from {module} import {function}", "", "", f"class {name}(unittest.TestCase):"]
    for number, probe in enumerate(probes, 1):
        lines.extend(("", f"    def test_behavior_{number}(self):", f"        args = {probe.arguments!r}"))
        if probe.error:
            lines.extend((f"        with self.assertRaises({probe.error}):", f"            {function}(*args)"))
        else:
            lines.append(f"        self.assertEqual({function}(*args), {probe.expected!r})")
        if probe.preserve_arguments:
            lines.append(f"        self.assertEqual(args, {probe.arguments!r})")
    return "\n".join(lines) + "\n"


def fixture(category: str, name: str, title: str, description: str, source: str,
            wrong: str, right: str, public: tuple[Probe, ...], example: Probe, hidden: tuple[Probe, ...]) -> Case:
    source = dedent(source).strip() + "\n"
    if source.count(wrong) != 1:
        raise ValueError(f"Reference edit is ambiguous for {name}")
    return Case(category, title, description, {
        "operation.py": source,
        "service.py": f'"""Public service adapter for {name}."""\nfrom operation import {name}\n',
        "presentation.py": '"""Display helpers used by the customer dashboard."""\n\n'
                           'def display_label(label):\n    return " ".join(label.split()).title()\n\n'
                           'def page_title(section, product="Workbench"):\n    return f"{section} | {product}"\n',
        "tests/__init__.py": "",
        "tests/test_public.py": unittest_module("service", name, public, "PublicContract"),
    }, unittest_module("service", name, (example,), "IssueRegression"),
       unittest_module("service", name, hidden, "IndependentAcceptance"),
       {"operation.py": source.replace(wrong, right)})


def legacy(category: str, repository: str, name: str, module: str, title: str, issue: str,
           example: Probe, wrong: str, right: str) -> Case:
    files = read_sources(HERE / "repositories" / repository)
    path = f"{module}.py"
    if files[path].count(wrong) != 1:
        raise ValueError(f"Reference edit is ambiguous for {name}")
    return Case(category, title, issue, files, unittest_module(module, name, (example,), "IssueRegression"),
                (HERE / "acceptance" / f"{name}.py").read_text(encoding="utf-8"),
                {path: files[path].replace(wrong, right)})


P = Probe
CASES = {
    "shipment_count": legacy(
        "logic", "inventory", "shipment_count", "stock", "A partial shipment is dropped",
        "shipment_count(13, 4) returns 3 but needs 4 shipments. Count a partially filled shipment. "
        "Preserve zero units, exact multiples, and validation.",
        P((13, 4), 4), "return units // capacity", "return (units + capacity - 1) // capacity",
    ),
    "restock_queue": legacy(
        "logic", "inventory", "restock_queue", "stock", "The restock queue reorders ties",
        'restock_queue([("alpha", 2), ("beta", 2), ("urgent", 3)]) should put urgent first, then alpha and beta. '
        "Keep arrival order among equal priorities and leave the input list intact.",
        P(([("alpha", 2), ("beta", 2), ("urgent", 3)],), [("urgent", 3), ("alpha", 2), ("beta", 2)]),
        "key=lambda item: (item[1], item[0])", "key=lambda item: item[1]",
    ),
    "normalize_zone": legacy(
        "edge", "dispatch", "normalize_zone", "routing", "Mixed whitespace produces invalid zone labels",
        "normalize_zone(' north  west\\tbay ') should return 'NORTH-WEST-BAY'. Collapse whitespace runs, "
        "preserve existing hyphens, and reject a blank label.",
        P((" north  west\tbay ",), "NORTH-WEST-BAY"), 'return label.replace(" ", "-")', 'return "-".join(label.split())',
    ),
    "next_departure": legacy(
        "edge", "dispatch", "next_departure", "routing", "Orders miss departures at their ready hour",
        "next_departure(10, [18, 9, 10]) returns 18 but should return 10. The ready hour is inclusive. "
        "Keep the earliest suitable hour, None when unavailable, and hour validation.",
        P((10, [18, 9, 10]), 10), "if hour > ready_hour", "if hour >= ready_hour",
    ),
    "invoice_total": fixture(
        "logic", "invoice_total", "Invoice ignores line quantities",
        "invoice_total([(125, 3), (50, 2)]) should return 475 cents. Each line contains unit price and quantity.",
        """
        def invoice_total(lines):
            return sum(price for price, quantity in lines)
        """, "sum(price for", "sum(price * quantity for", (P(([(5, 1), (8, 1)],), 13), P(([],), 0)),
        P(([(125, 3), (50, 2)],), 475), (P(([(3, 0), (4, 7)],), 28), P(([(999999, 12)],), 11999988)),
    ),
    "overlap_minutes": fixture(
        "logic", "overlap_minutes", "Contained reservations overstate their overlap",
        "overlap_minutes((0, 20), (5, 10)) should return 5. Measure the shared duration of half-open intervals.",
        """
        def overlap_minutes(first, second):
            a, b = first
            c, d = second
            if b <= c or d <= a:
                return 0
            return max(b, d) - max(a, c)
        """, "max(b, d) - max(a, c)", "min(b, d) - max(a, c)",
        (P(((0, 3), (3, 8)), 0), P(((2, 8), (2, 8)), 6)), P(((0, 20), (5, 10)), 5),
        (P(((9, 12), (6, 19)), 3), P(((3, 8), (7, 13)), 1)),
    ),
    "eligible_orders": fixture(
        "logic", "eligible_orders", "Pending or under-minimum orders enter dispatch",
        "eligible_orders([('A', 'ready', 9), ('B', 'pending', 50)], 10) should return []. "
        "Return order IDs in input order when status is ready and total meets the minimum.",
        """
        def eligible_orders(orders, minimum):
            return [key for key, state, total in orders if state == "ready" or total >= minimum]
        """, '"ready" or', '"ready" and', (P(([("A", "ready", 10), ("B", "pending", 3)], 9), ["A"]),),
        P(([("A", "ready", 9), ("B", "pending", 50)], 10), []),
        (P(([("X", "ready", 4), ("Y", "void", 100), ("Z", "ready", 5)], 5), ["Z"]),
         P(([("N", "pending", 0), ("K", "ready", 0)], 0), ["K"])),
    ),
    "weighted_average": fixture(
        "logic", "weighted_average", "Weighted scores use the number of entries",
        "weighted_average([(20, 3), (80, 1)]) should return 35. Divide the weighted total by the sum of weights.",
        """
        def weighted_average(scores):
            if not scores or not any(weight for _, weight in scores):
                return None
            return sum(score * weight for score, weight in scores) / len(scores)
        """, "/ len(scores)", "/ sum(weight for _, weight in scores)", (P(([(2, 1), (8, 1)],), 5), P(([],), None)),
        P(([(20, 3), (80, 1)],), 35), (P(([(5, 0), (4, 8)],), 4), P(([(10, 3), (2, 2)],), 6.8)),
    ),
    "format_clock": fixture(
        "edge", "format_clock", "Time display exceeds 23 hours after midnight",
        "format_clock(1445) should return '00:05'. Convert an elapsed minute offset to a 24-hour clock.",
        """
        def format_clock(minutes):
            hours, remainder = divmod(minutes, 60)
            return f"{hours:02d}:{remainder:02d}"
        """, "{hours:02d}", "{hours % 24:02d}", (P((5,), "00:05"), P((1439,), "23:59")),
        P((1445,), "00:05"), (P((2880,), "00:00"), P((3007,), "02:07")),
    ),
    "reading_or_default": fixture(
        "edge", "reading_or_default", "Zero readings are mistaken for missing readings",
        "reading_or_default(0, 17) should return 0. Only None denotes a missing reading.",
        """
        def reading_or_default(reading, default):
            return reading or default
        """, "reading or default", "default if reading is None else reading",
        (P((None, 7), 7), P((3, 7), 3)), P((0, 17), 0), (P((0.0, -4.5), 0.0), P((None, 0), 0)),
    ),
    "page_items": fixture(
        "edge", "page_items", "A page past the end wraps around",
        "page_items(['x', 'y'], 2, 2) should return []. Page numbers are zero-based. A page past the end is empty.",
        """
        def page_items(items, page, page_size):
            if not items:
                return []
            offset = (page * page_size) % len(items)
            return items[offset:offset + page_size]
        """, "(page * page_size) % len(items)", "page * page_size",
        (P(([1, 2, 3], 1, 2), [3]), P(([], 0, 5), [])), P((["x", "y"], 2, 2), []),
        (P(([1, 2, 3, 4], 2, 2), []), P(([1, 2, 3, 4, 5], 7, 3), [])),
    ),
    "median_reading": fixture(
        "edge", "median_reading", "Even-sized readings use the upper middle reading",
        "median_reading([10, 2]) should return 6. For even counts return the average of the middle readings.",
        """
        def median_reading(values):
            if not values:
                return None
            ordered = sorted(values)
            middle = len(ordered) // 2
            return ordered[middle]
        """, "return ordered[middle]", "return ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2",
        (P(([9, 3, 5],), 5), P(([],), None)), P(([10, 2],), 6),
        (P(([9, 1, 3, 6],), 4.5, preserve_arguments=True), P(([-4, -1],), -2.5)),
    ),
    "parse_temperature": fixture(
        "validation", "parse_temperature", "Non-finite temperature readings are accepted",
        "parse_temperature('nan') should raise ValueError. Readings must be finite decimal values.",
        """
        import math

        def parse_temperature(text):
            return float(text)
        """, "return float(text)", 'value = float(text)\n    if not math.isfinite(value):\n        raise ValueError("Temperature must be finite")\n    return value',
        (P(("  -12.5 ",), -12.5), P(("offline",), error="ValueError")), P(("nan",), error="ValueError"),
        (P(("+inf",), error="ValueError"), P((" -Infinity ",), error="ValueError"), P(("0",), 0)),
    ),
    "parse_postcode": fixture(
        "validation", "parse_postcode", "Postcodes accept non-ASCII digits",
        "parse_postcode('１２３４５') should raise ValueError. Keep exactly five ASCII digits and preserve leading zeroes.",
        """
        def parse_postcode(text):
            code = text.strip()
            if len(code) != 5 or not code.isdigit():
                raise ValueError("Invalid postcode")
            return code
        """, "not code.isdigit()", "not (code.isascii() and code.isdigit())",
        (P((" 01234 ",), "01234"), P(("1234",), error="ValueError")), P(("１２３４５",), error="ValueError"),
        (P(("1234١",), error="ValueError"), P(("⁰¹²³⁴",), error="ValueError"), P(("00000",), "00000")),
    ),
    "unique_labels": fixture(
        "validation", "unique_labels", "Duplicate labels slip through case-insensitive validation",
        "unique_labels(['North', 'north']) should raise ValueError. Compare case-insensitively and preserve accepted labels.",
        """
        def unique_labels(labels):
            if len(set(labels)) != len(labels):
                raise ValueError("Duplicate label")
            return list(labels)
        """, "len(set(labels))", "len({label.casefold() for label in labels})",
        (P((["North", "West"],), ["North", "West"]), P(([],), [])), P((["North", "north"],), error="ValueError"),
        (P((["Straße", "STRASSE"],), error="ValueError"), P((["Bay", "East", "bAY"],), error="ValueError")),
    ),
    "parse_contact": fixture(
        "validation", "parse_contact", "Contact addresses accept an empty domain",
        "parse_contact('name@') should raise ValueError. Require exactly one @ and non-empty parts on both sides.",
        """
        def parse_contact(address):
            parts = address.strip().split("@")
            if len(parts) != 2 or not parts[0]:
                raise ValueError("Invalid contact")
            return tuple(parts)
        """, "or not parts[0]", "or not all(parts)",
        (P((" Ada@example.test ",), ("Ada", "example.test")), P(("@example.test",), error="ValueError")),
        P(("name@",), error="ValueError"),
        (P((" name@ ",), error="ValueError"), P(("x@y@z",), error="ValueError"), P(("a@b",), ("a", "b"))),
    ),
    "parcel_volume": fixture(
        "validation", "parcel_volume", "An invalid parcel dimension is accepted",
        "parcel_volume(3, -2, 4) should raise ValueError. Width, height, and length must all be positive.",
        """
        def parcel_volume(width, height, length):
            if all(side <= 0 for side in (width, height, length)):
                raise ValueError("Dimensions must be positive")
            return width * height * length
        """, "if all(side", "if any(side",
        (P((2, 3, 4), 24), P((-2, -3, -4), error="ValueError")), P((3, -2, 4), error="ValueError"),
        (P((0, 5, 9), error="ValueError"), P((2, 3, -6), error="ValueError"), P((0.5, 2, 3), 3)),
    ),
    "validate_discount": fixture(
        "validation", "validate_discount", "Boolean discounts pass integer validation",
        "validate_discount(True) should raise ValueError. Accept whole integer percentages from 0 to 100 inclusive and reject booleans.",
        """
        def validate_discount(percent):
            if not isinstance(percent, int) or not 0 <= percent <= 100:
                raise ValueError("Invalid discount")
            return percent
        """, "not isinstance(percent, int)", "type(percent) is not int",
        (P((0,), 0), P((100,), 100), P((101,), error="ValueError")), P((True,), error="ValueError"),
        (P((False,), error="ValueError"), P((12.5,), error="ValueError"), P((99,), 99)),
    ),
    "rename_item": fixture(
        "api", "rename_item", "Renaming an item mutates the caller's record",
        "rename_item({'name': 'old', 'id': 7}, 'new') should return the renamed record and leave the input dictionary unchanged.",
        """
        def rename_item(item, name):
            item["name"] = name
            return item
        """, 'item["name"] = name\n    return item', 'return {**item, "name": name}',
        (P(({"name": "old"}, "new"), {"name": "new"}),), P(({"name": "old", "id": 7}, "new"), {"name": "new", "id": 7}, preserve_arguments=True),
        (P(({"id": 3}, ""), {"id": 3, "name": ""}, preserve_arguments=True),
         P(({"name": "a", "visible": False}, "b"), {"name": "b", "visible": False}, preserve_arguments=True)),
    ),
    "select_columns": fixture(
        "api", "select_columns", "Projection returns values in alphabetical order",
        "select_columns({'b': 2, 'a': 1}, ['b', 'a']) should return [2, 1]. Honor requested column order and preserve duplicates.",
        """
        def select_columns(row, columns):
            return [row[column] for column in sorted(columns)]
        """, "in sorted(columns)", "in columns", (P(({"a": 1, "b": 2}, ["a", "b"]), [1, 2]),),
        P(({"b": 2, "a": 1}, ["b", "a"]), [2, 1]),
        (P(({"id": 3, "units": 7}, ["units", "id", "units"]), [7, 3, 7]), P(({}, []), [])),
    ),
    "format_receipt": fixture(
        "api", "format_receipt", "The receipt flag is ignored",
        "format_receipt('A7', 12, True) should return 'A7: 12 USD'. Only append the currency when the flag is true.",
        """
        def format_receipt(order, total, include_currency=False):
            return f"{order}: {total}"
        """, 'return f"{order}: {total}"', 'return f"{order}: {total}" + (" USD" if include_currency else "")',
        (P(("A7", 12), "A7: 12"),), P(("A7", 12, True), "A7: 12 USD"),
        (P(("Z", 0, True), "Z: 0 USD"), P(("B", -2, False), "B: -2")),
    ),
    "lookup_option": fixture(
        "api", "lookup_option", "Optional configuration lookup raises on a missing group",
        "lookup_option({}, 'screen', 'theme', 'light') should return 'light'. Return the default for a missing group or key.",
        """
        def lookup_option(config, group, key, default=None):
            return config[group].get(key, default)
        """, "config[group]", "config.get(group, {})",
        (P(({"screen": {"theme": "dark"}}, "screen", "theme"), "dark"),),
        P(({}, "screen", "theme", "light"), "light"),
        (P(({"storage": {}}, "screen", "width", 80), 80), P(({"screen": {"width": 0}}, "screen", "width", 90), 0)),
    ),
    "billable_minutes": fixture(
        "api", "billable_minutes", "Billing API treats seconds as minutes",
        "billable_minutes(125) should return 2. The argument is elapsed seconds. Report whole elapsed minutes.",
        """
        def billable_minutes(elapsed_seconds):
            if elapsed_seconds < 0:
                raise ValueError("Negative elapsed time")
            return elapsed_seconds
        """, "return elapsed_seconds", "return elapsed_seconds // 60",
        (P((0,), 0), P((-1,), error="ValueError")), P((125,), 2),
        (P((59,), 0), P((60,), 1), P((3599,), 59)),
    ),
    "subtotal_for": fixture(
        "api", "subtotal_for", "Optional group selection counts every item",
        "subtotal_for([('a', 3), ('b', 8)], 'b') should return 8. An omitted group still totals every item.",
        """
        def subtotal_for(entries, group=None):
            return sum(value for _, value in entries)
        """, "for _, value in entries", "for key, value in entries if group is None or key == group",
        (P(([("a", 3), ("b", 8)],), 11),), P(([("a", 3), ("b", 8)], "b"), 8),
        (P(([("a", 3), ("a", -1), ("b", 8)], "a"), 2), P(([("a", 3)], "z"), 0)),
    ),
    "sort_attendees": fixture(
        "regression", "sort_attendees", "An update made attendee sorting case-sensitive",
        "sort_attendees(['Zoe', 'amy', 'bob']) should return ['amy', 'bob', 'Zoe']. Restore case-insensitive stable sorting.",
        """
        def sort_attendees(names):
            return sorted(names)
        """, "sorted(names)", "sorted(names, key=str.casefold)", (P((["zoe", "amy"],), ["amy", "zoe"]),),
        P((["Zoe", "amy", "bob"],), ["amy", "bob", "Zoe"]),
        (P((["betty", "AL", "al", "BETH"],), ["AL", "al", "BETH", "betty"]),
         P((["a", "A", "b"],), ["a", "A", "b"])),
    ),
    "merge_preferences": fixture(
        "regression", "merge_preferences", "Settings refactor reverses override precedence",
        "merge_preferences({'theme': 'light'}, {'theme': 'dark'}) should keep dark. Caller overrides win over defaults.",
        """
        def merge_preferences(defaults, overrides):
            return {**overrides, **defaults}
        """, "{**overrides, **defaults}", "{**defaults, **overrides}",
        (P(({"mode": "fast"}, {"width": 80}), {"mode": "fast", "width": 80}),),
        P(({"theme": "light"}, {"theme": "dark"}), {"theme": "dark"}),
        (P(({"show": True, "count": 5}, {"show": False, "count": 0}), {"show": False, "count": 0}, preserve_arguments=True),
         P(({"theme": "light", "border": True}, {"theme": None}), {"theme": None, "border": True})),
    ),
    "recent_topics": fixture(
        "regression", "recent_topics", "A deduplication refactor sorts the recent topics",
        "recent_topics(['b', 'a', 'b']) should return ['b', 'a']. Keep the first occurrence of each topic in input order.",
        """
        def recent_topics(topics):
            return sorted(set(topics))
        """, "sorted(set(topics))", "list(dict.fromkeys(topics))",
        (P((["a", "a", "b"],), ["a", "b"]),), P((["b", "a", "b"],), ["b", "a"]),
        (P((["z", "m", "z", "A", "m"],), ["z", "m", "A"]), P((["b", "B", "b"],), ["b", "B"])),
    ),
    "parse_booking_date": fixture(
        "regression", "parse_booking_date", "Date parser dropped the legacy slash format",
        "parse_booking_date('12/03/2026') should return '2026-12-03'. Restore month/day/year input and retain ISO dates.",
        """
        from datetime import date, datetime

        def parse_booking_date(value):
            return date.fromisoformat(value).isoformat()
        """, "return date.fromisoformat(value).isoformat()",
        'try:\n        return date.fromisoformat(value).isoformat()\n    except ValueError:\n'
        '        return datetime.strptime(value, "%m/%d/%Y").date().isoformat()',
        (P(("2024-02-29",), "2024-02-29"), P(("2024-02-30",), error="ValueError")),
        P(("12/03/2026",), "2026-12-03"),
        (P(("02/29/2024",), "2024-02-29"), P(("02/29/2023",), error="ValueError"), P(("04/05/2026",), "2026-04-05")),
    ),
    "flatten_labels": fixture(
        "regression", "flatten_labels", "Flattening now drops repeated labels",
        "flatten_labels([['A', 'A'], ['B']]) should return ['A', 'A', 'B']. Preserve duplicates across groups and order.",
        """
        def flatten_labels(groups):
            return list(dict.fromkeys(label for group in groups for label in group))
        """, "list(dict.fromkeys(label for group in groups for label in group))",
        "[label for group in groups for label in group]",
        (P(([["A"], [], ["B"]],), ["A", "B"]),), P(([["A", "A"], ["B"]],), ["A", "A", "B"]),
        (P(([["Z"], ["Y", "Z"], ["Y"]],), ["Z", "Y", "Z", "Y"]), P(([["", ""], []],), ["", ""])),
    ),
    "allowed_extension": fixture(
        "regression", "allowed_extension", "Attachment filter rejects uppercase file extensions",
        "allowed_extension('BUDGET.CSV') should return True. Keep CSV and TSV checks case-insensitive and match only the last suffix.",
        """
        from pathlib import PurePath

        def allowed_extension(filename):
            return PurePath(filename).suffix in {".csv", ".tsv"}
        """, ").suffix in", ").suffix.lower() in",
        (P(("data.csv",), True), P(("data.csv.bak",), False)), P(("BUDGET.CSV",), True),
        (P(("logs/archive.tSv",), True), P(("billing.CSV.EXE",), False), P(("CSv",), False)),
    ),
}


def corpus_fingerprint() -> str:
    return digest({name: vars(case) for name, case in CASES.items()})
