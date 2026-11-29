"""Stable domain validation errors with JSON Pointer field paths."""

from dataclasses import dataclass
from typing import Iterable


@dataclass(frozen=True, slots=True)
class ValidationIssue:
    code: str
    path: str
    message: str

    def to_dict(self) -> dict[str, str | int]:
        return {
            "format_version": 1,
            "code": self.code,
            "path": self.path,
            "message": self.message,
        }


class ScenarioValidationError(ValueError):
    """Raised when a scenario contains one or more structural/semantic errors."""

    def __init__(self, issues: tuple[ValidationIssue, ...]):
        self.issues = issues
        summary = "; ".join(f"{issue.code} {issue.path}: {issue.message}" for issue in issues)
        super().__init__(summary)


def json_pointer(parts: Iterable[object]) -> str:
    """Render path parts using RFC 6901 escaping; the root is represented by '/'."""

    tokens = [str(part).replace("~", "~0").replace("/", "~1") for part in parts]
    return "/" + "/".join(tokens) if tokens else "/"
