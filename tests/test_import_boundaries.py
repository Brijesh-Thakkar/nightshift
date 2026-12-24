"""Checks that package metadata and import-linter enforce the import boundaries.

PRD section 4.5 sets the rule for the agent. The full table is recorded in
docs/adr/0001-python-workspace-and-import-boundaries.md.
"""

import re
import tomllib
import unittest
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Package:
    directory: str
    module: str
    may_import: frozenset[str]


CORE = "nightshift_core"
TELEMETRY = "nightshift_telemetry"
AGENT = "nightshift_agent"
RUNS = "nightshift_runs"

PACKAGES = (
    Package("packages/core", CORE, frozenset()),
    Package("packages/telemetry", TELEMETRY, frozenset({CORE})),
    Package("packages/agent", AGENT, frozenset({CORE, TELEMETRY})),
    Package("packages/evals", "nightshift_evals", frozenset({CORE, TELEMETRY, AGENT})),
    Package("packages/runs", RUNS, frozenset({CORE})),
    Package("apps/api", "nightshift_api", frozenset({CORE, RUNS})),
    Package(
        "apps/worker", "nightshift_worker", frozenset({CORE, TELEMETRY, AGENT, RUNS})
    ),
    Package("apps/executor", "nightshift_executor", frozenset({CORE})),
    Package("lab/faults", "nightshift_faults", frozenset({CORE})),
    Package("lab/recorder", "nightshift_recorder", frozenset({CORE, TELEMETRY})),
    # The shop is the system under investigation, so nothing here may import it.
    Package("lab/services", "nightshift_shop", frozenset()),
)
MODULES = frozenset(package.module for package in PACKAGES)


def load_toml(path: Path) -> dict[str, Any]:
    with path.open("rb") as file:
        return tomllib.load(file)


def module_name(requirement: str) -> str:
    """Turn a requirement such as `nightshift-core>=1` into `nightshift_core`."""
    name = re.split(r"[^A-Za-z0-9._-]", requirement.strip(), maxsplit=1)[0]
    return re.sub(r"[-_.]+", "_", name).lower()


def linter_config() -> dict[str, Any]:
    config: dict[str, Any] = load_toml(ROOT / "pyproject.toml")["tool"]["importlinter"]
    return config


def raw_values_contract(contracts: list[dict[str, Any]]) -> dict[str, Any]:
    """The one contract about a single module, and not about whole packages."""
    [found] = [
        contract
        for contract in contracts
        if contract["forbidden_modules"] == ["nightshift_telemetry.operator_view"]
    ]
    return found


class PackageTest(unittest.TestCase):
    def test_declared_dependencies_match_the_table(self) -> None:
        for package in PACKAGES:
            with self.subTest(directory=package.directory):
                path = ROOT / package.directory / "pyproject.toml"
                self.assertTrue(path.is_file(), "pyproject.toml is missing")
                project = load_toml(path)["project"]
                self.assertEqual(module_name(project["name"]), package.module)
                declared = [module_name(item) for item in project["dependencies"]]
                internal = [name for name in declared if name.startswith("nightshift_")]
                self.assertCountEqual(internal, package.may_import)

    def test_modules_are_typed_packages(self) -> None:
        for package in PACKAGES:
            source = ROOT / package.directory / "src" / package.module
            for name in ("__init__.py", "py.typed"):
                with self.subTest(module=package.module, file=name):
                    self.assertTrue((source / name).is_file(), f"{name} is missing")


class ImportLinterConfigTest(unittest.TestCase):
    def test_root_packages_are_all_modules(self) -> None:
        self.assertCountEqual(linter_config()["root_packages"], MODULES)

    def test_every_unlisted_import_is_forbidden(self) -> None:
        forbidden: dict[str, set[str]] = {module: set() for module in MODULES}
        contracts = linter_config()["contracts"]
        for contract in contracts:
            if contract["type"] == "forbidden" and contract is not raw_values_contract(
                contracts
            ):
                for source in contract["source_modules"]:
                    forbidden[source].update(contract["forbidden_modules"])
        for package in PACKAGES:
            with self.subTest(module=package.module):
                expected = MODULES - package.may_import - {package.module}
                self.assertEqual(forbidden[package.module], expected)

    def test_agent_cannot_reach_raw_values(self) -> None:
        contract = raw_values_contract(linter_config()["contracts"])
        self.assertEqual(contract["type"], "forbidden")
        self.assertCountEqual(contract["source_modules"], [AGENT, "nightshift_worker"])

    def test_contracts_have_no_exceptions(self) -> None:
        for contract in linter_config()["contracts"]:
            with self.subTest(contract=contract["name"]):
                self.assertNotIn("ignore_imports", contract)
                self.assertNotIn("allow_indirect_imports", contract)


if __name__ == "__main__":
    unittest.main()
