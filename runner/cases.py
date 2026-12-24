from __future__ import annotations

import json
from pathlib import Path

from .model import TestCase


class CaseCatalog:
    """Loads declarative cases from the separate case repository.

    The repository contains language-neutral JSON flows only. Runtime behavior
    is provided by the official Tapwright tool surface, so the catalog never
    loads project-specific page objects or JavaScript device adapters.
    """

    def __init__(self, root: Path):
        self.root = root

    def list_cases(self) -> list[TestCase]:
        # Requirement suites are stored as subdirectories under flows. Every
        # JSON file inside a suite is a runnable case, while Markdown files
        # remain documentation for human review.
        return [self.load(path) for path in sorted(self.root.rglob("*.json"))]

    def load(self, path_or_id: str | Path) -> TestCase:
        path = Path(path_or_id)
        if not path.is_absolute() and path.suffix != ".json":
            direct = self.root / f"{path}.json"
            if direct.exists():
                path = direct
            else:
                matches = [candidate for candidate in self.root.rglob("*.json") if candidate.stem == path.name]
                if len(matches) != 1:
                    raise FileNotFoundError(f"case not found or ambiguous: {path_or_id}")
                path = matches[0]
        with path.open(encoding="utf-8") as stream:
            return TestCase.from_mapping(json.load(stream))

    def find(self, case_id: str) -> TestCase:
        for case in self.list_cases():
            if case.id == case_id:
                return case
        raise KeyError(f"case not found: {case_id}")
