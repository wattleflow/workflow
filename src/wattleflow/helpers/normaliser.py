# Module name: helpers/normaliser.py
# Author: (wattleflow@outlook.com)
# Copyright: © 2022–2026 WattleFlow. All rights reserved.
# License: Apache 2 Licence


# --------------------------------------------------------------------------- #
# region Imports                                                              #
# --------------------------------------------------------------------------- #

from __future__ import annotations

__all__ = ["Normaliser", "NameNormaliser", "CaseText", "NormaliserFormatSpec"]

import re
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any, ClassVar

# --------------------------------------------------------------------------- #
# endregion Imports                                                           #
# --------------------------------------------------------------------------- #


# --------------------------------------------------------------------------- #
# region Normaliser classes                                                   #
# --------------------------------------------------------------------------- #


class Normaliser(str):
    """`str` subclass whose transformations return a new instance, so calls chain."""

    RESERVED: ClassVar[set[str]] = {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }

    MONTHS: ClassVar[dict[str, int]] = {
        "jan": 1,
        "january": 1,
        "feb": 2,
        "february": 2,
        "mar": 3,
        "march": 3,
        "apr": 4,
        "april": 4,
        "may": 5,
        "jun": 6,
        "june": 6,
        "jul": 7,
        "july": 7,
        "aug": 8,
        "august": 8,
        "sep": 9,
        "sept": 9,
        "september": 9,
        "oct": 10,
        "october": 10,
        "nov": 11,
        "november": 11,
        "dec": 12,
        "december": 12,
    }

    TSEP = r"(?:\s+at\s+|[\sT,_-]+)"

    PATTERNS: ClassVar[list[tuple[re.Pattern[str], str]]] = [
        (
            re.compile(
                r"(?P<y>\d{4})-(?P<m>\d{1,2})-(?P<d>\d{1,2})"
                rf"(?:{TSEP}(?P<h>\d{{1,2}}):(?P<mn>\d{{2}})(?::\d{{2}})?)?"
            ),
            "numeric",
        ),
        (
            re.compile(
                r"(?<!\d)(?P<y>\d{4})(?P<m>\d{2})(?P<d>\d{2})"
                r"(?:[T_]?(?P<h>\d{2})(?P<mn>\d{2}))?(?!\d)"
            ),
            "numeric",
        ),
        (
            re.compile(
                r"(?<!\d)(?P<d>\d{1,2})[./](?P<m>\d{1,2})[./](?P<y>\d{2,4})"
                rf"(?:{TSEP}(?P<h>\d{{1,2}})[:.](?P<mn>\d{{2}}))?(?!\d)"
            ),
            "numeric",
        ),
        (
            re.compile(
                r"(?<!\w)(?P<d>\d{1,2})\s+(?P<mon>[A-Za-z]{3,9})\.?\s+(?P<y>\d{2,4})"
                rf"(?:{TSEP}(?P<h>\d{{1,2}})[:.](?P<mn>\d{{2}}))?(?!\w)"
            ),
            "textual",
        ),
        (
            re.compile(
                r"(?<!\w)(?P<mon>[A-Za-z]{3,9})\.?\s+(?P<d>\d{1,2}),?\s+(?P<y>\d{2,4})"
                rf"(?:{TSEP}(?P<h>\d{{1,2}})[:.](?P<mn>\d{{2}}))?(?!\w)"
            ),
            "textual",
        ),
        (re.compile(r"(?<!\w)(?P<d>\d{1,2})(?P<mon>[A-Za-z]{3})(?P<y>\d{2,4})(?!\w)"), "textual"),
    ]

    @classmethod
    def _format_match(cls, match: re.Match[str], kind: str, pivot: int) -> str | None:
        """Build 'YYYY-MM-DD[-HHMM]' from a match; None when components are invalid."""
        try:
            g = match.groupdict()
            if kind == "textual":
                key = g["mon"].lower().rstrip(".")
                if key not in cls.MONTHS:
                    return None
                mo = cls.MONTHS[key]
            else:
                mo = int(g["m"])

            y = int(g["y"])
            d = int(g["d"])
            if y < 100:
                y = 2000 + y if y < pivot else 1900 + y

            has_time = g.get("h") is not None
            h = int(g["h"]) if has_time else 0
            mi = int(g["mn"]) if g.get("mn") else 0

            dt = datetime(y, mo, d, h, mi)
            return f"{dt:%Y-%m-%d-%H%M}" if has_time else f"{dt:%Y-%m-%d}"
        except (ValueError, KeyError):
            return None

    def __new__(cls, value: Any = "") -> "Normaliser":
        return super().__new__(cls, "" if value is None else str(value))

    def _wrap(self, value: str) -> "Normaliser":
        return self if value == str(self) else Normaliser(value)

    def upper(self) -> "Normaliser":  # type: ignore[override]
        return self._wrap(str.upper(self))

    def lower(self) -> "Normaliser":  # type: ignore[override]
        return self._wrap(str.lower(self))

    def title(self) -> "Normaliser":  # type: ignore[override]
        return self._wrap(str.title(self))

    def capitalize(self) -> "Normaliser":  # type: ignore[override]
        return self._wrap(str.capitalize(self))

    def capitalise(self) -> "Normaliser":
        return self.capitalize()

    def date(self, pivot: int = 70) -> "Normaliser":
        """Rewrite recognised dates to 'YYYY-MM-DD[-HHMM]'.

        Two-digit years: y < pivot -> 2000+y, else 1900+y.
        """
        if not self:
            return self

        text = str(self)
        changed = False

        for rx, kind in self.PATTERNS:

            def _sub(m: re.Match[str], _kind: str = kind) -> str:
                nonlocal changed
                result = self._format_match(m, _kind, pivot)
                if result is None:
                    return m.group(0)
                changed = True
                return result

            text = rx.sub(_sub, text)

        return self._wrap(text) if changed else self

    # v0.0.1.59: a dot starts a suffix only when what follows looks like one (SyRS-HLP-helpers UC13).
    SUFFIX = re.compile(r"\.(?=[a-z0-9]*[a-z])[a-z0-9]{1,8}")

    @classmethod
    def split(cls, name: str) -> tuple[str, str]:
        """(stem, suffix) of `name`; the suffix is "" unless the last dot starts a real one."""
        suffix = Path(name).suffix
        if suffix and cls.SUFFIX.fullmatch(suffix.lower()):
            return name[: -len(suffix)], suffix
        return name, ""

    def slug(self, max_len: int = 40, replacement: str = "-") -> "Normaliser":
        """The whole text as a name without a suffix: ascii [a-z0-9] and `replacement`, <= max_len."""
        norm = unicodedata.normalize("NFKD", str(self).strip().lower())
        norm = norm.encode("ascii", "ignore").decode("ascii")
        norm = re.sub(r"[^a-z0-9]+", replacement, norm)
        if replacement:
            rep_esc = re.escape(replacement)
            norm = re.sub(rf"{rep_esc}{{2,}}", replacement, norm).strip(replacement)
        if not norm:
            norm = "file"
        if norm in self.RESERVED:
            norm = f"{norm}_"
        if len(norm) > max_len:
            trimmed = norm[:max_len].rstrip(replacement) if replacement else norm[:max_len]
            norm = trimmed or "file"
        return self._wrap(norm)

    def name(self, max_len: int = 40, replacement: str = "-") -> "Normaliser":
        """Normalise a filename to ascii [a-z0-9-], stem <= max_len, a real suffix kept in lower case."""
        if not self:
            return self

        raw = str(self).strip().replace("\\", "/")
        head, _, tail = raw.rpartition("/")
        stem, suffix = self.split(tail)
        norm = Normaliser(f"{head}/{stem}" if head else stem).slug(max_len, replacement)
        return self._wrap(f"{norm}{suffix.lower()}")


# v0.0.1.59: SyRS-HLP-helpers UC12.
class NameNormaliser:
    """A file name kept as (stem, suffix); each method derives one kind of name from it.

    The source name is never changed: `stem` and `suffix` return it as given. A
    suffix is either the last suffix of a full file name or given explicitly; it is
    never guessed from the last dot of a bare stem (SyRS-HLP-helpers UC12).
    """

    __slots__ = ("_stem", "_suffix")

    def __init__(self, name: Any, suffix: str | None = None) -> None:
        text = "" if name is None else str(name)
        if suffix is None:
            text = Path(text).name
            suffix = Path(text).suffix
            text = text[: -len(suffix)] if suffix else text
        self._stem: str = text
        self._suffix: str = str(suffix)

    @property
    def stem(self) -> str:
        return self._stem

    @property
    def suffix(self) -> str:
        return self._suffix

    def original(self, suffix: str | None = None) -> str:
        """The source name, unchanged, with `suffix` (or its own) appended."""
        return f"{self._stem}{self._suffix if suffix is None else suffix}"

    def normalised(self, suffix: str | None = None, max_len: int = 40) -> str:
        """ASCII, lower case, dates as ISO 8601, stem <= max_len; the suffix in lower case."""
        stem = str(Normaliser(self._stem).date().slug(max_len))
        return f"{stem}{(self._suffix if suffix is None else suffix).lower()}"

    def __repr__(self) -> str:
        return f"NameNormaliser({self._stem!r}, suffix={self._suffix!r})"


class CaseText(str):
    def __format__(self, spec: str) -> str:
        if spec == "upper":
            return self.upper()
        if spec == "lower":
            return self.lower()
        if spec in ("title", "capitalise"):
            return self.title()
        return super().__format__(spec)


class NormaliserFormatSpec(str):
    def __format__(self, spec: str) -> str:
        if spec == "upper":
            return self.upper()
        if spec == "lower":
            return self.lower()
        if spec in ("title", "capitalise"):
            return self.title()
        if spec == "date":
            return self._build_date()
        if spec == "name":
            return self._build_name()

        return super().__format__(spec)

    def _build_date(self, pivot: int = 70) -> str | None:
        if self == "":
            return self

        MONTHS = {
            "jan": 1,
            "january": 1,
            "feb": 2,
            "february": 2,
            "mar": 3,
            "march": 3,
            "apr": 4,
            "april": 4,
            "may": 5,
            "jun": 6,
            "june": 6,
            "jul": 7,
            "july": 7,
            "aug": 8,
            "august": 8,
            "sep": 9,
            "sept": 9,
            "september": 9,
            "oct": 10,
            "october": 10,
            "nov": 11,
            "november": 11,
            "dec": 12,
            "december": 12,
        }

        _TSEP = r"(?:\s+at\s+|[\sT,_]+)"

        _PATTERNS = [
            (
                re.compile(
                    r"(?P<y>\d{4})-(?P<m>\d{1,2})-(?P<d>\d{1,2})"
                    rf"(?:{_TSEP}(?P<h>\d{{1,2}}):(?P<mn>\d{{2}})(?::\d{{2}})?)?"
                ),
                "numeric",
            ),
            (
                re.compile(
                    r"(?<!\d)(?P<d>\d{1,2})[./-](?P<m>\d{1,2})[./-](?P<y>\d{2,4})"
                    rf"(?:{_TSEP}(?P<h>\d{{1,2}})[:.](?P<mn>\d{{2}}))?(?!\d)"
                ),
                "numeric",
            ),
            (
                re.compile(
                    r"(?<!\w)(?P<d>\d{1,2})\s+(?P<mon>[A-Za-z]{3,9})\.?\s+(?P<y>\d{2,4})"
                    rf"(?:{_TSEP}(?P<h>\d{{1,2}})[:.](?P<mn>\d{{2}}))?(?!\w)"
                ),
                "textual",
            ),
            (
                re.compile(
                    r"(?<!\w)(?P<mon>[A-Za-z]{3,9})\.?\s+(?P<d>\d{1,2}),?\s+(?P<y>\d{2,4})"
                    rf"(?:{_TSEP}(?P<h>\d{{1,2}})[:.](?P<mn>\d{{2}}))?(?!\w)"
                ),
                "textual",
            ),
            (
                re.compile(
                    r"(?<!\d)(?P<y>\d{4})(?P<m>\d{2})(?P<d>\d{2})"
                    r"(?:[T_]?(?P<h>\d{2})(?P<mn>\d{2}))?(?!\d)"
                ),
                "numeric",
            ),
        ]

        for rx, kind in self.PATTERNS:
            for match in rx.finditer(self):
                try:
                    g = match.groupdict()
                    if kind == "textual":
                        key = g["mon"].lower().rstrip(".")
                        if key not in MONTHS:
                            raise ValueError("unknown month")
                        mo = MONTHS[key]
                    else:
                        mo = int(g["m"])

                    y = int(g["y"])
                    d = int(g["d"])
                    if y < 100:
                        y = 2000 + y if y < pivot else 1900 + y

                    h = int(g["h"]) if g.get("h") else 0
                    mi = int(g["mn"]) if g.get("mn") else 0

                    dt = datetime(y, mo, d, h, mi)
                    return f"{dt:%Y-%m-%d-%H%M}"
                except ValueError:
                    continue

        return None

    def _build_name(
        self,
        max_len: int = 40,
        replacement: str = "-",
    ) -> str:
        """
        Normalise stem (without extension) to: ascii, [a-z0-9-], without double dashes,
        stem length <= max_len. Extension remains (lowercase). If stem turns empty,
        use 'file'. Protect from reserved Windows names.
        """
        # v0.0.1.59: one implementation of the name rule (SyRS-HLP-helpers UC13).
        return str(Normaliser(Path(str(self)).name).name(max_len, replacement))


# --------------------------------------------------------------------------- #
# endregion Normaliser classes                                                #
# --------------------------------------------------------------------------- #
