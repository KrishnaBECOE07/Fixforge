import pytest

from fixforge.config import Settings
from fixforge.disclosure import expand_reviewed_edits, fit_correction, input_size, prepare_disclosure
from fixforge.intelligence import RepositoryIndex


def test_incremental_index_links_reexports_calls_and_related_tests(monkeypatch):
    index = RepositoryIndex()
    files = {
        "src/billing/__init__.py": "from .invoice import Invoice\n",
        "src/billing/invoice.py": """from .rates import tax
class Base:
    def calculate_invoice(self):
        return tax()
class Invoice(Base):
    def total(self):
        return self.calculate_invoice()
""",
        "src/billing/rates.py": "def tax():\n    return 2\n",
        "src/frontend.py": "from billing import Invoice\ndef run():\n    invoice = Invoice()\n    return invoice.total()\n",
        "tests/test_checkout.py": "from frontend import run\ndef test_checkout():\n    assert run() == 2\n",
        "unrelated.py": "def unrelated():\n    return 0\n",
    }
    first, initial = index.analyze(files, "Bug in calculate_invoice()", revision_key="before", repository_key="demo")
    assert initial["parsed_files"] == len(files)
    by_path = {row["path"]: row for row in first}
    by_symbol = {row["qualified_name"]: row for row in by_path["src/billing/invoice.py"]["symbols"]}
    assert by_symbol["Invoice"]["inherits"] == [{"path": "src/billing/invoice.py", "symbol": "Base"}]
    assert by_symbol["Base.calculate_invoice"]["calls"] == [{"path": "src/billing/rates.py", "symbol": "tax"}]
    assert by_symbol["Base.calculate_invoice"]["tests"] == [{"path": "tests/test_checkout.py", "symbol": "test_checkout"}]
    assert by_path["src/frontend.py"]["symbols"][0]["calls"][-1] == {"path": "src/billing/invoice.py", "symbol": "Invoice.total"}
    assert first[0]["path"] == "src/billing/invoice.py"

    from fixforge import intelligence
    original = intelligence.parse_file
    parsed = []

    def track(path, source, content_hash):
        parsed.append(path)
        return original(path, source, content_hash)

    monkeypatch.setattr(intelligence, "parse_file", track)
    files["src/billing/rates.py"] = "def tax():\n    return 4\n"
    _, delta = index.analyze(files, "Bug in calculate_invoice()", revision_key="after", repository_key="demo")
    assert parsed == ["src/billing/rates.py"]
    assert delta["changed_files"] == {"added": [], "modified": ["src/billing/rates.py"], "removed": []}
    assert "tests/test_checkout.py" in delta["invalidated_dependencies"]
    assert "unrelated.py" not in delta["invalidated_dependencies"]
    assert delta["reused_files"] == len(files) - 1

    files.pop("src/billing/rates.py")
    latest, delta = index.analyze(files, "Bug in calculate_invoice()", revision_key="removed", repository_key="demo")
    assert delta["changed_files"]["removed"] == ["src/billing/rates.py"]
    invoice = next(row for row in latest if row["path"] == "src/billing/invoice.py")
    assert "src/billing/rates.py" not in invoice["dependencies"]
    assert not next(row for row in invoice["symbols"] if row["name"] == "calculate_invoice")["calls"]


def test_ranked_excerpt_edits_preserve_unreviewed_source_and_fit_the_budget(tmp_path):
    source = ("# padding outside the reviewed function\n" * 220 + "def calculate_invoice():\n    return tax()\n"
              + "# tail outside the reviewed function\n" * 60)
    files = {"billing.py": "from tax import tax\n" + source, "tax.py": "def tax():\n    return 7\n",
             "unrelated.py": "def ignore():\n    return 1\n",
             "tests/test_bill.py": "from billing import calculate_invoice\ndef test_total():\n    assert calculate_invoice() == 7\n"}
    run = {"provider": "ollama", "repository_id": "test", "title": "Fix calculate_invoice()",
           "body": "Invoice total is wrong."}
    rows, _ = RepositoryIndex().analyze(files, run["title"])
    preview = prepare_disclosure(Settings(tmp_path, max_context_tokens=600), run, files, rows,
                                 {"identity_sha256": "revision"})
    entries = preview["input"]["untrusted_repository"]
    assert [entry["path"] for entry in entries] == ["billing.py", "tax.py", "tests/test_bill.py"]
    first = entries[0]
    assert first["start_line"] == 222 and first["source"] == "def calculate_invoice():\n    return tax()\n"
    assert input_size(preview["input"]) <= 600
    replacement = first["source"].replace("return tax()", "return tax() + 1")
    expanded = expand_reviewed_edits([{"path": "billing.py", "content": replacement}], files, preview)
    assert expanded[0]["content"] == files["billing.py"].replace(first["source"], replacement)
    with pytest.raises(ValueError, match="outside the reviewed"):
        expand_reviewed_edits([{"path": "unrelated.py", "content": "value = 0\n"}], files, preview)
    with pytest.raises(ValueError, match="newline"):
        expand_reviewed_edits([{"path": "billing.py", "content": replacement.rstrip()}], files, preview)
    request = {**preview["input"], "verification_feedback": {"stage": "verify", "previous_patch_excerpt": "x" * 600}}
    corrected = fit_correction(request, 600)
    assert input_size(corrected) <= 600
    assert corrected["untrusted_repository"][0] == first
    assert corrected["verification_feedback"] == {"stage": "verify"}
