"""Fake command-line programs for the script tests. Nothing real is ever called.

Each rule is a pattern for the arguments, with the answer to give. The first rule that
matches and isn't used up wins. A call that no rule expects fails.
"""

import json
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

PROGRAM = """#!{python}
import json, pathlib, re, sys
folder, name = pathlib.Path({folder!r}), {name!r}
arguments = " ".join(sys.argv[1:])
with (folder / "calls").open("a") as calls:
    calls.write(json.dumps([name, *sys.argv[1:]]) + "\\n")
for number, rule in enumerate(json.loads((folder / (name + ".rules")).read_text())):
    if not re.search(rule["pattern"], arguments):
        continue
    used = folder / f"{{name}}.{{number}}.used"
    count = len(used.read_text()) if used.exists() else 0
    if rule["times"] is not None and count >= rule["times"]:
        continue
    used.write_text("x" * (count + 1))
    if rule["reads_input"]:
        with (folder / (name + ".input")).open("a") as received:
            received.write(sys.stdin.read())
    sys.stdout.write(rule["output"])
    if rule["code"]:
        sys.stderr.write(f"fake {{name}} failed: {{arguments}}\\n")
    sys.exit(rule["code"])
sys.stderr.write(f"fake {{name}}: unexpected call: {{arguments}}\\n")
sys.exit(97)
"""


@dataclass(frozen=True)
class Rule:
    pattern: str
    output: str = ""
    code: int = 0
    times: int | None = None
    reads_input: bool = False


class FakePrograms:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)

    def add(self, name: str, *rules: Rule) -> None:
        text = PROGRAM.format(python=sys.executable, folder=str(self.folder), name=name)
        program = self.folder / name
        program.write_text(text, encoding="utf-8")
        program.chmod(0o755)
        path = self.folder / f"{name}.rules"
        path.write_text(json.dumps([asdict(rule) for rule in rules]), encoding="utf-8")

    def calls(self, name: str | None = None) -> list[list[str]]:
        """Return every call in order, each as the program name and its arguments."""
        path = self.folder / "calls"
        if not path.exists():
            return []
        found: list[list[str]] = [
            json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
        ]
        return [call for call in found if name in (None, call[0])]

    def input(self, name: str) -> str:
        path = self.folder / f"{name}.input"
        return path.read_text(encoding="utf-8") if path.exists() else ""
