"""Replace what an attacker could have written with stable placeholders (PRD 6.5).

"When AIOps Become AI Oops" (https://arxiv.org/abs/2508.06394) shows that planted text
in telemetry misleads agents, and that detecting it fails often. Its defence, called
AIOpsShield, replaces untrusted values before the model sees them. This does the same.

A placeholder's number comes from a hash of the incident ID, the field and the value.
So no table has to be stored, and a query that runs again later gives the same text. The
number hides nothing from somebody who can guess the value, so secrets get none.
"""

import hashlib
import hmac
import re
from collections.abc import Iterable, Mapping

from nightshift_telemetry.redaction import REDACTED, has_secret
from nightshift_telemetry.schema import (
    SCHEMA,
    TEMPLATES,
    UNKNOWN,
    Section,
    Trust,
)

DIGITS = 10
MAX_TRUSTED = 512  # A longer value is replaced, whatever its shape is.
PLACEHOLDER = re.compile(rf"[A-Z][A-Z_]*_[0-9]{{{DIGITS}}}")
_ARROW = " ->"


class Sanitizer:
    """Every method takes raw text and returns text that is safe to show."""

    def __init__(self, incident_id: str) -> None:
        self._key = incident_id.encode()
        self._known: dict[tuple[Section, str, str], str] = {}

    def value(self, section: Section, name: str, raw: str) -> str:
        key = (section, name, raw)
        if key not in self._known:
            self._known[key] = self._sanitize(section, name, raw)
        return self._known[key]

    def fields(
        self,
        section: Section,
        raw: Mapping[str, str | None],
        allowed: Iterable[str] | None = None,
    ) -> dict[str, str]:
        """Sanitize names and values. A name is only shown if it is listed."""
        listed = SCHEMA.sections[section]
        names = set(listed) if allowed is None else set(listed) & set(allowed)
        shown = {
            name: self.value(section, name, value)
            for name, value in sorted(raw.items())
            if name in names and value is not None
        }
        others = sorted(
            self.value(section, "", value)
            for name, value in raw.items()
            if name not in names and value is not None
        )
        return shown | {f"unlisted_{n}": value for n, value in enumerate(others, 1)}

    def template(self, raw: str) -> str:
        return raw if raw in TEMPLATES else UNKNOWN

    def metric(self, raw: str) -> str:
        return raw if raw in SCHEMA.metrics else self.placeholder("METRIC", raw)

    def settings(self, summary: str) -> tuple[tuple[tuple[str, str, str], ...], bool]:
        """Read "name: old -> new" parts out of a change's summary.

        Also return whether the summary holds anything else, which is never shown.
        """
        parts, hidden = read_settings(summary)
        found = []
        for name, *values in parts:
            if name in SCHEMA.settings:
                old, new = (
                    self.value(Section.CHANGE_FIELDS, "value", value)
                    for value in values
                )
            else:
                hidden = True
                name, old, new = (
                    self.placeholder("SETTING", text) for text in (name, *values)
                )
            found.append((name, old, new))
        return tuple(found), hidden

    def placeholder(self, prefix: str, raw: str) -> str:
        if has_secret(raw):
            return REDACTED
        message = f"{prefix}\0{raw}".encode("utf-8", "surrogatepass")
        digest = hmac.digest(self._key, message, hashlib.sha256)
        number = int.from_bytes(digest) % 10**DIGITS
        return f"{prefix}_{number:0{DIGITS}}"

    def _sanitize(self, section: Section, name: str, raw: str) -> str:
        rule = SCHEMA.sections[section].get(name)
        if rule is None:
            return self.placeholder("UNLISTED", raw)
        if (
            rule.trust is Trust.TRUSTED
            and raw.isascii()
            and len(raw) <= MAX_TRUSTED
            and not has_secret(raw)
        ):
            if rule.shape is not None and SCHEMA.fits(rule.shape, raw):
                return raw
            for value in rule.values or ():
                if value.lower() == raw.lower():
                    return value
        prefix = rule.placeholder or re.sub(r"[^A-Z]", "_", name.upper())
        return self.placeholder(prefix, raw)


def read_settings(summary: str) -> tuple[list[tuple[str, str, str]], bool]:
    """Split a raw summary into settings, and say whether anything else is left."""
    found = []
    rest = False
    for part in re.split(r"[;\n]", summary):
        name, colon, values = part.strip().partition(": ")
        old, arrow, new = values.partition(_ARROW)
        if colon and arrow:
            found.append((name, old.strip(), new.strip()))
        elif part.strip():
            rest = True
    return found, rest
