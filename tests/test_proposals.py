import pytest

from fixforge.config import Settings
from fixforge.proposals import EditMatchError, materialize_diff, output_schema, parse_exact_proposal, parse_proposal


@pytest.mark.parametrize("path,source,old,match", [
    ("unreviewed.py", "old", "old", "reviewed file"),
    ("app.py", "bbb", "old", "exactly one location"),
    ("app.py", "aaa", "aa", "exactly one location"),
])
def test_exact_proposal_rejects_unreviewed_or_ambiguous_edits(path, source, old, match):
    proposal = dict(rationale="Change the code safely", plan=["Repair"], edits=[dict(path=path, old=old, new="new")])
    with pytest.raises(EditMatchError, match=match):
        parse_exact_proposal(proposal, {"app.py": source}, supplied_regression="reviewed test")


def test_exact_proposal_preserves_context_and_supplied_regression():
    original = "first = 1\nvalue = 2\nlast = 3\n"
    proposal = dict(rationale="Change one value in place", plan=["Repair"],
                    edits=[dict(path="app.py", old="value = 2", new="value = 4")])
    converted = parse_exact_proposal(proposal, {"app.py": original}, supplied_regression="reviewed test")
    assert converted["edits"] == [dict(path="app.py", content="first = 1\nvalue = 4\nlast = 3\n")]
    assert converted["regression"] == "reviewed test"


def test_exact_proposal_combines_disjoint_edits_and_rejects_overlap():
    proposal = dict(rationale="Modify both values separately", plan=["Repair"], edits=[
        dict(path="app.py", old="one=1", new="one=3"), dict(path="app.py", old="two=2", new="two=4"),
    ])
    files = {"app.py": "one=1\ntwo=2\n"}
    assert parse_exact_proposal(proposal, files, supplied_regression="test")["edits"] == [
        {"path": "app.py", "content": "one=3\ntwo=4\n"}
    ]
    proposal["edits"][1]["old"] = "=1\ntwo"
    with pytest.raises(EditMatchError, match="overlap"):
        parse_exact_proposal(proposal, files, supplied_regression="test")


def test_unified_diff_applies_exact_ranges_and_preserves_missing_final_newline():
    diff = "--- a/app.py\n+++ b/app.py\n@@ -2 +2 @@\n-value = 1\n\\ No newline at end of file\n"
    diff += "+value = 2\n\\ No newline at end of file\n"
    files = {"app.py": "# unchanged\nvalue = 1"}
    assert materialize_diff(diff, files) == [{"path": "app.py", "content": "# unchanged\nvalue = 2"}]
    for invalid in (diff.replace("value = 1", "value = 9"), diff.replace("@@ -2", "@@ -1"),
                    diff + diff, diff.replace("b/app.py", "b/tests.py"),
                    diff + "@@ -2 +2 @@\n-value = 1\n+value = 3\n"):
        with pytest.raises(EditMatchError):
            materialize_diff(invalid, files)


def test_structured_output_schema_forbids_extra_keys():
    schema = output_schema()
    assert schema["additionalProperties"] is False
    assert schema["$defs"]["Edit"]["additionalProperties"] is False
    assert set(schema["required"]) == {"rationale", "plan", "edits", "regression"}


def test_model_cannot_override_supplied_regression():
    production = dict(rationale="A concrete root cause", plan=["Fix one function"],
                      edits=[dict(path="app.py", content="value = 1")])
    assert parse_proposal(production, supplied_regression="supplied")["regression"] == "supplied"
    with pytest.raises(ValueError, match="required schema"):
        parse_proposal({**production, "regression": "replacement"}, supplied_regression="supplied")


@pytest.mark.parametrize("mutation", ["extra", "wrong_type", "blank_step", "many_edits", "oversized"])
def test_local_validation_enforces_limits_beyond_wire_shape(mutation):
    value = dict(rationale="A concrete root cause", plan=["Fix one function"],
                 edits=[dict(path="app.py", content="value = 1")], regression="test code")
    if mutation == "extra":
        value["command"] = "private-source-secret"
    elif mutation == "wrong_type":
        value["edits"][0]["content"] = 123
    elif mutation == "blank_step":
        value["plan"] = ["   "]
    elif mutation == "many_edits":
        value["edits"] *= 6
    else:
        value["regression"] = "x" * 64_001
    with pytest.raises(ValueError) as exc:
        parse_proposal(value)
    assert "private-source-secret" not in str(exc.value)


@pytest.mark.parametrize("field,value", [("max_output_tokens", 0), ("max_context_chars", 999_999),
                                        ("provider_timeout_seconds", 121), ("max_output_tokens", True)])
def test_invalid_execution_budgets_fail_before_any_model_call(tmp_path, field, value):
    with pytest.raises(ValueError):
        Settings(data_dir=tmp_path, **{field: value})
