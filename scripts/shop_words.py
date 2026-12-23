"""Finds words that would tell the agent that a problem was made on purpose (LAB-13)."""

import re

# "default" is the one ordinary word that contains one of these.
REVEALING = re.compile(
    r"(?<!de)fault|inject|chaos|simulat|toxiproxy|sabotag|nightshift(?!_shop|-shop)",
    re.IGNORECASE,
)
CATALOGUE_ID = re.compile(r"(?<![A-Za-z0-9])F(0[1-9]|1[0-9]|2[0-4])(?![A-Za-z0-9])")
# OpenTelemetry chose this function name. No other use of the word is allowed.
LIBRARY_CALL = "propagate.inject("


def revealing_words(text: str) -> list[str]:
    text = text.replace(LIBRARY_CALL, "")
    return [
        match.group()
        for pattern in (REVEALING, CATALOGUE_ID)
        for match in pattern.finditer(text)
    ]
