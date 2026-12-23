"""Writes a change's settings as the agent's tool reads them: "pool_size: 10 -> 4".

The change log has a sentence and a diff of YAML. Free text is never shown to the agent,
because anybody could have written it. So the text for the bundle is built from the
diff alone.
"""

import json
import re

ENTRY = re.compile(r"(?:- )?(?P<key>[\w./-]+): (?P<value>[^\s].*)")
NONE = "none"
# Names for what isn't a variable of a service.
NAMES = {
    "replicas": "replicas",
    "targetPort": "target_port",
    "shop/credentials-version": "credentials_version",
}
SIZES = {"kb": "Ki", "mb": "Mi", "gb": "Gi"}


def settings_text(diff: str) -> str | None:
    """Return "name: old -> new" for each setting, or None if the diff shows none."""
    lines = [line for line in diff.splitlines() if not line.startswith("@@")]
    old = _settings([line[1:] for line in lines if line[:1] in (" ", "-")])
    new = _settings([line[1:] for line in lines if line[:1] in (" ", "+")])
    changed = [
        f"{name}: {old.get(name, NONE)} -> {new.get(name, NONE)}"
        for name in {**old, **new}
        if old.get(name) != new.get(name)
    ]
    return "; ".join(changed) or None


def _settings(lines: list[str]) -> dict[str, str]:
    """Read one side of a diff. It is only a part of a YAML file, so no parser fits."""
    found: dict[str, str] = {}
    variable = section = ""
    for line in lines:
        text = line.strip()
        if text.startswith("{"):
            found.update(_flags(text))
            continue
        if match := re.fullmatch(r"(maxmemory(?:-policy)?) (\S+)", text):
            name = "memory_limit" if match[1] == "maxmemory" else "eviction_policy"
            found[name] = re.sub(
                r"(?<=\d)[kmg]b$", lambda unit: SIZES[unit.group()], match[2]
            )
            continue
        if text.endswith(":"):
            section = text.removesuffix(":")
            continue
        entry = ENTRY.fullmatch(text)
        if entry is None:
            continue
        key, value = entry["key"], entry["value"].strip("'\"")
        if key == "name":
            variable = value
        elif key == "value":
            found[variable.removeprefix("SHOP_").lower()] = value
        elif key == "image":
            found["version"] = value.rpartition(":")[2]
        elif section in ("limits", "requests"):
            found[f"{key}_{section.removesuffix('s')}"] = value
        else:
            found[NAMES.get(key, key)] = value
    return found


def _flags(text: str) -> dict[str, str]:
    try:
        values = json.loads(text)
    except ValueError:
        return {}
    return {name: json.dumps(value) for name, value in values.items()}
