"""Offline regression planning, never an authorization or live-activity API."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import date
import json
from pathlib import Path
import re
import sys
from typing import Literal, TypedDict


class Relation(TypedDict):
    FLORGANNAME: str
    SLORGANNAME: str


class Case(TypedDict):
    region: str
    login: str
    observed_login: str
    expected_post: str
    observed_post: str
    issuer: str
    receiver: str
    rows: list[Relation]
    areano: str
    allowed_areas: list[str]


Decision = Literal["direct", "outside", "review"]


def _present(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value.strip() == value


def classify(case: Case) -> Decision:
    if not isinstance(case, dict):
        return "review"
    for key in (
        "region",
        "login",
        "observed_login",
        "expected_post",
        "observed_post",
        "issuer",
        "receiver",
        "areano",
    ):
        if not _present(case.get(key)):
            return "review"
    if (
        case["observed_login"] != case["login"]
        or case["observed_post"] != case["expected_post"]
        or case["issuer"] == case["receiver"]
    ):
        return "review"
    areas = case.get("allowed_areas")
    rows = case.get("rows")
    if (
        not isinstance(areas, list)
        or not all(map(_present, areas))
        or not isinstance(rows, list)
    ):
        return "review"
    edge = False
    for row in rows:
        if not isinstance(row, dict) or not all(
            _present(row.get(key)) for key in ("FLORGANNAME", "SLORGANNAME")
        ):
            return "review"
        if (
            row["FLORGANNAME"] == case["issuer"]
            and row["SLORGANNAME"] == case["receiver"]
        ):
            edge = True
    return "direct" if edge and case["areano"] in areas else "outside"


@dataclass(frozen=True)
class Evidence:
    id: str
    project: str
    client: str
    origin: str
    recorded: str
    revision: str
    source: str
    first_line: int
    end_line: int
    credential_ref: str | None = None

    def __post_init__(self):
        if (
            not re.fullmatch(r"[A-Z][A-Z0-9]+(?:-[A-Z0-9]+)+", self.id)
            or not re.fullmatch(r"[a-z0-9-]+", self.project)
            or self.client not in {"desktop-web", "test", "all"}
            or self.origin not in {"reported", "observation", "pending", "fixture"}
            or not re.fullmatch("[a-f0-9]{40}", self.revision)
            or not self.source.startswith(
                ".agents/skills/project-test-knowledge/references/"
            )
            or ".." in self.source
            or "\\" in self.source
            or not self.source.endswith(".md")
            or not 0 < self.first_line <= self.end_line
        ):
            raise ValueError("invalid scope or provenance")
        date.fromisoformat(self.recorded)
        if self.credential_ref is not None and not re.fullmatch(
            r"[a-z][a-z0-9-]{1,64}", self.credential_ref
        ):
            raise ValueError("credential references must be aliases, never values")


def catalog(source: Path) -> list[Evidence]:
    data = json.loads(source.read_bytes())
    if set(data) != {"version", "sources", "cases"} or data["version"] != 1:
        raise ValueError("unrecognized evidence format")
    entries = []
    ids = set()
    for item in data["sources"]:
        evidence = Evidence(**item)
        if evidence.id in ids:
            raise ValueError("duplicate evidence ID")
        ids.add(evidence.id)
        entries.append(evidence)
    for row in data["cases"]:
        if not set(row) == {"source", "input", "expected"} or row["source"] not in ids:
            raise ValueError("missing evidence")
        if set(row["input"]) != set(Case.__annotations__):
            raise ValueError("unknown or missing case fields")
        if classify(row["input"]) != row["expected"]:
            raise ValueError("regression: " + row["source"])
    return entries


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", help="print only source locators for this project")
    parser.add_argument(
        "--catalog",
        type=Path,
        default=Path(__file__).resolve().parents[1]
        / "tests"
        / "fixtures"
        / "knowledge.json",
    )
    args = parser.parse_args()
    entries = catalog(args.catalog)
    if args.project:
        for row in entries:
            if row.project == args.project:
                print(
                    row.id,
                    row.origin,
                    row.recorded,
                    f"{row.revision}:{row.source}:{row.first_line}-{row.end_line}",
                )
    else:
        for raw in sys.stdin:
            print(classify(json.loads(raw)))
