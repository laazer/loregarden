"""Budgeted excerpts of the pinned files, allocated round-robin (VL R4, R6).

Two budgets, and the round-robin is what makes the second one mean something:
an allocator that walked the pinned files in rank order would spend the whole
total on the first file, and every per-file assertion would still pass.

The window is centred on the pinned line (A4). The ticket asks for "excerpts of
the pinned files' contents" and does not say which part; the pinned line is the
only part the brief has a reason to believe matters.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from loregarden.services.verified_locations.containment import inside

#: How a source line is rendered. `|` rather than two spaces so an excerpt line
#: can never be read as one of R5's `<line>  <kind>  <qualified_name>` rows.
LINE_FORMAT = "{number:>6}| {text}"


@dataclass(frozen=True)
class Excerpt:
    """One pinned file's window, and what the budget cost it."""

    path: str
    pinned_line: int
    first_line: int
    last_line: int
    file_lines: int
    body: str

    @property
    def dropped_lines(self) -> int:
        return self.file_lines - (self.last_line - self.first_line + 1)


@dataclass(frozen=True)
class Allocation:
    """Every excerpt, and the files that could not be read to make one."""

    excerpts: tuple[Excerpt, ...]
    unreadable: tuple[tuple[str, str], ...]


def _render(number: int, text: str) -> str:
    return LINE_FORMAT.format(number=number, text=text)


class _Window:
    """One file's growing window, and what it has spent so far."""

    def __init__(self, path: str, lines: list[str], pinned_line: int, per_file: int) -> None:
        self.path = path
        self.lines = lines
        self.pinned_line = max(1, min(pinned_line, len(lines)))
        self.per_file = per_file
        self.first = self.pinned_line
        self.last = self.pinned_line
        self.spent = 0
        self.started = False
        #: Alternates so the window grows outwards rather than downwards only.
        self._forward = True

    def _cost(self, number: int) -> int:
        return len(_render(number, self.lines[number - 1])) + 1

    def _next(self) -> int | None:
        """The next line number to take, alternating below and above the pin."""
        if not self.started:
            return self.pinned_line
        for forward in (self._forward, not self._forward):
            if forward and self.last < len(self.lines):
                return self.last + 1
            if not forward and self.first > 1:
                return self.first - 1
        return None

    def grow(self, remaining_total: int) -> int:
        """Take one more line if both budgets allow it; return what it cost."""
        number = self._next()
        if number is None:
            return 0
        cost = self._cost(number)
        if cost > remaining_total or self.spent + cost > self.per_file:
            return 0
        if not self.started:
            self.started = True
        elif number > self.last:
            self.last = number
            self._forward = False
        else:
            self.first = number
            self._forward = True
        self.spent += cost
        return cost

    def excerpt(self) -> Excerpt:
        return Excerpt(
            path=self.path,
            pinned_line=self.pinned_line,
            first_line=self.first,
            last_line=self.last,
            file_lines=len(self.lines),
            body="\n".join(
                _render(number, self.lines[number - 1])
                for number in range(self.first, self.last + 1)
            ),
        )


def allocate(
    repo_root: Path,
    pins: list[tuple[str, int]],
    *,
    total_chars: int,
    per_file_chars: int,
) -> Allocation:
    """Excerpts for *pins* (path, line) in rank order, sharing *total_chars*.

    A file this process cannot read is reported rather than skipped: "no
    excerpt" and "no such file" are different facts, and only one of them is
    something the implementer should act on.
    """
    windows: list[_Window] = []
    unreadable: list[tuple[str, str]] = []
    for path, line in pins:
        # The map's rows reach this sink by a different door than ticket text
        # does, so containment is checked here too rather than trusted from
        # upstream. See `containment.inside`.
        within = inside(repo_root, path)
        if within is None:
            unreadable.append((path, "that path resolves outside this checkout"))
            continue
        try:
            lines = within.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError as exc:
            unreadable.append((path, str(exc)))
            continue
        if lines:
            windows.append(_Window(path, lines, line, per_file_chars))

    remaining = total_chars
    while remaining > 0:
        spent_this_round = 0
        for window in windows:
            cost = window.grow(remaining)
            remaining -= cost
            spent_this_round += cost
        if spent_this_round == 0:
            break
    return Allocation(
        excerpts=tuple(window.excerpt() for window in windows if window.started),
        unreadable=tuple(unreadable),
    )
