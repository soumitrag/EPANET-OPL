"""Represent compatibility errors and warnings found while reading an INP file.

Each issue carries a stable code, severity, message and optional section/line.
``CompatibilityReport`` collects issues and considers a model compatible only
when no errors are present; warnings still need review. The reader populates
these records and the network tab displays them. Only standard-library
dataclasses and enums are required.
"""

from dataclasses import dataclass, field
from enum import StrEnum


class IssueSeverity(StrEnum):
    ERROR = "error"
    WARNING = "warning"


@dataclass(frozen=True)
class CompatibilityIssue:
    severity: IssueSeverity
    code: str
    message: str
    section: str | None = None
    line: int | None = None

    def __str__(self) -> str:
        where = ""
        if self.section:
            where = f" [{self.section}]"
        if self.line is not None:
            where += f" line {self.line}"
        return f"{self.severity.upper()} {self.code}{where}: {self.message}"


@dataclass
class CompatibilityReport:
    """Errors make a model unusable in Phase 1; warnings need user review."""

    issues: list[CompatibilityIssue] = field(default_factory=list)

    @property
    def errors(self) -> list[CompatibilityIssue]:
        return [i for i in self.issues if i.severity is IssueSeverity.ERROR]

    @property
    def warnings(self) -> list[CompatibilityIssue]:
        return [i for i in self.issues if i.severity is IssueSeverity.WARNING]

    @property
    def is_compatible(self) -> bool:
        # Warnings are visible to the user but do not prevent loading.
        return not self.errors

    def add_error(
        self, code: str, message: str, section: str | None = None, line: int | None = None
    ) -> None:
        self.issues.append(CompatibilityIssue(IssueSeverity.ERROR, code, message, section, line))

    def add_warning(
        self, code: str, message: str, section: str | None = None, line: int | None = None
    ) -> None:
        self.issues.append(CompatibilityIssue(IssueSeverity.WARNING, code, message, section, line))
