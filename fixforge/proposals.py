"""The planner proposes data; this contract decides what the engine can accept."""
from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict, Field, ValidationError


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    path: str = Field(min_length=1, max_length=240)
    content: str = Field(min_length=1, max_length=64_000)


class ExactEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    path: str = Field(min_length=1, max_length=240)
    old: str = Field(min_length=1, max_length=64_000)
    new: str = Field(max_length=64_000)


class ProposalMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    rationale: str = Field(min_length=10, max_length=8000)
    plan: list[str] = Field(min_length=1, max_length=8)


class ProductionProposal(ProposalMetadata):
    edits: list[Edit] = Field(min_length=1, max_length=5)


class RepairProposal(ProductionProposal):
    regression: str = Field(min_length=1, max_length=64_000)


class ExactProductionProposal(ProposalMetadata):
    edits: list[ExactEdit] = Field(min_length=1, max_length=5)


class ExactRepairProposal(ExactProductionProposal):
    regression: str = Field(min_length=1, max_length=64_000)


class DiffProductionProposal(ProposalMetadata):
    unified_diff: str = Field(min_length=1, max_length=160_000)


class DiffRepairProposal(DiffProductionProposal):
    regression: str = Field(min_length=1, max_length=64_000)


class EditMatchError(ValueError):
    """An exact edit cannot be materialized against the reviewed source."""


def parse_proposal(value: object, *, supplied_regression: str | None = None) -> dict:
    try:
        if supplied_regression is not None:
            production = ProductionProposal.model_validate(value)
            value = {**production.model_dump(), "regression": supplied_regression}
        proposal = RepairProposal.model_validate(value)
        if any(not step.strip() or len(step) > 1000 for step in proposal.plan):
            raise ValueError("Plan steps must be nonempty and bounded")
        return proposal.model_dump()
    except ValidationError:
        # Pydantic error strings include input values; never persist private source in errors.
        raise ValueError("Repair proposal violates the required schema or size limits") from None


def parse_exact_proposal(value: object, reviewed_files: dict[str, str], *, supplied_regression: str | None) -> dict:
    proposal_type = ExactRepairProposal if supplied_regression is None else ExactProductionProposal
    try:
        proposal = proposal_type.model_validate(value)
    except ValidationError:
        raise ValueError("Repair proposal violates the required schema or size limits") from None

    ranges: dict[str, list[tuple[int, int, str]]] = {}
    for edit in proposal.edits:
        if edit.path not in reviewed_files:
            raise EditMatchError("Proposed edit does not target a reviewed file")
        source = reviewed_files[edit.path]
        start = source.find(edit.old)
        if start == -1 or source.find(edit.old, start + 1) != -1:
            raise EditMatchError("Proposed edit must match exactly one location in the reviewed file")
        ranges.setdefault(edit.path, []).append((start, start + len(edit.old), edit.new))
    edits = []
    for path, spans in ranges.items():
        source, cursor, parts = reviewed_files[path], 0, []
        for start, end, replacement in sorted(spans):
            if start < cursor:
                raise EditMatchError("Proposed exact edits overlap")
            parts.extend((source[cursor:start], replacement))
            cursor = end
        edits.append(dict(path=path, content="".join([*parts, source[cursor:]])))
    return parse_proposal({**proposal.model_dump(), "edits": edits}, supplied_regression=supplied_regression)


HUNK = re.compile(r"@@ -([0-9]{1,6})(?:,([0-9]{1,6}))? \+([0-9]{1,6})(?:,([0-9]{1,6}))? @@(?: [^\n]*)?\n")
NO_NEWLINE = "\\ No newline at end of file\n"


def materialize_diff(patch: str, reviewed_files: dict[str, str]) -> list[dict]:
    """Apply exact hunks to reviewed files, with no offsets, fuzz, or filesystem writes."""
    if len(patch) > 160_000:
        raise EditMatchError("Unified diff exceeds its size limit")
    lines = patch.splitlines(keepends=True)
    if not lines or "\r" in patch or not all(line.endswith("\n") for line in lines):
        raise EditMatchError("Unified diff requires complete newline-terminated patch lines")
    position, edits, seen = 0, [], set()
    while position < len(lines):
        header = lines[position]
        path = header[6:-1]
        if len(edits) == 5:
            raise EditMatchError("Unified diff exceeds the five-file limit")
        if (not header.startswith("--- a/") or path not in reviewed_files or path in seen
                or position + 1 >= len(lines) or lines[position + 1] != f"+++ b/{path}\n"):
            raise EditMatchError("Unified diff must target distinct reviewed files with matching a/ and b/ headers")
        seen.add(path)
        source = reviewed_files[path].splitlines(keepends=True)
        result, cursor, previous_start = [], 0, -1
        position += 2
        while position < len(lines) and (match := HUNK.fullmatch(lines[position])):
            old_start, old_count, new_start, new_count = (int(x) if x is not None else 1 for x in match.groups())
            old_at, new_at = old_start - int(old_count > 0), new_start - int(new_count > 0)
            if (old_at < cursor or old_at <= previous_start or old_at + old_count > len(source)
                    or new_at != len(result) + old_at - cursor):
                raise EditMatchError("Unified diff has overlapping or inconsistent hunk ranges")
            previous_start = old_at
            result.extend(source[cursor:old_at])
            before, after = [], []
            position += 1
            while len(before) < old_count or len(after) < new_count:
                if position >= len(lines) or lines[position][0] not in " +-":
                    raise EditMatchError("Unified diff hunk does not match its declared line counts")
                prefix, content = lines[position][0], lines[position][1:]
                position += 1
                if position < len(lines) and lines[position] == NO_NEWLINE:
                    content = content[:-1]
                    position += 1
                if prefix != "+":
                    before.append(content)
                if prefix != "-":
                    after.append(content)
            if (len(before) != old_count or len(after) != new_count or before == after
                    or before != source[old_at:old_at + old_count]):
                raise EditMatchError("Unified diff context does not match the exact reviewed source")
            result.extend(after)
            cursor = old_at + old_count
        result.extend(source[cursor:])
        if previous_start == -1 or any(not line.endswith("\n") for line in result[:-1]):
            raise EditMatchError("Unified diff has missing hunks or invalid end-of-file markers")
        edits.append(dict(path=path, content="".join(result)))
    return edits


def parse_diff_proposal(value: object, reviewed_files: dict[str, str], *, supplied_regression: str | None) -> dict:
    proposal_type = DiffRepairProposal if supplied_regression is None else DiffProductionProposal
    try:
        proposal = proposal_type.model_validate(value).model_dump()
    except ValidationError:
        raise ValueError("Unified diff proposal violates the required schema or size limits") from None
    proposal["edits"] = materialize_diff(proposal.pop("unified_diff"), reviewed_files)
    return parse_proposal(proposal, supplied_regression=supplied_regression)


def output_schema(*, production_only: bool = False, exact_edits: bool = False, unified_diff: bool = False) -> dict:
    """Use the strict structural subset; enforce all size constraints again locally."""
    proposal = ProductionProposal if production_only else RepairProposal
    if exact_edits:
        proposal = ExactProductionProposal if production_only else ExactRepairProposal
    if unified_diff:
        proposal = DiffProductionProposal if production_only else DiffRepairProposal
    schema = proposal.model_json_schema()

    def structural(node: object) -> None:
        if isinstance(node, dict):
            for key in ("minLength", "maxLength", "minItems", "maxItems"):
                node.pop(key, None)
            for value in node.values():
                structural(value)
        elif isinstance(node, list):
            for value in node:
                structural(value)

    structural(schema)
    return schema
