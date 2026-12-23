from __future__ import annotations

import json
from pathlib import Path

from .model import TestCase


class CaseCatalog:
    """Loads declarative cases from the separate case repository.

    Existing JavaScript cases remain supported by the legacy runner. Phase one
    introduces a small JSON contract so the new execution path has a stable,
    language-neutral input while the rest of the case repository is migrated.
    """

    def __init__(self, root: Path):
        self.root = root

    def list_cases(self) -> list[TestCase]:
        return [self.load(path) for path in sorted(self.root.glob("*.json"))]

    def load(self, path_or_id: str | Path) -> TestCase:
        path = Path(path_or_id)
        if not path.is_absolute() and path.suffix != ".json":
            path = self.root / f"{path}.json"
        with path.open(encoding="utf-8") as stream:
            return TestCase.from_mapping(json.load(stream))

    def find(self, case_id: str) -> TestCase:
        for case in self.list_cases():
            if case.id == case_id:
                return case
        raise KeyError(f"case not found: {case_id}")
