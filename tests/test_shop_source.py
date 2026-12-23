"""Rules on the shop's source: neutral words, separate services, constant messages."""

import ast
import json
import re
from pathlib import Path

import pytest
from export_log_templates import OUTPUT, SOURCE, LogCallError, collect, render

ROOT = Path(__file__).resolve().parent.parent
SHOP = ROOT / "lab" / "services"
SERVICES = SOURCE / "services"
SERVICE_NAMES = {
    "gateway", "catalog", "cart", "checkout",
    "inventory", "payment", "notifier", "payment_provider",
}  # fmt: skip
# LAB-13. "default" is the one ordinary word that contains one of these.
REVEALING = re.compile(
    r"(?<!de)fault|inject|chaos|simulat|toxiproxy|sabotag|nightshift(?!_shop|-shop)",
    re.IGNORECASE,
)
# OpenTelemetry chose this function name. No other use of the word is allowed.
LIBRARY_CALL = "propagate.inject("
CATALOGUE_ID = re.compile(r"(?<![A-Za-z0-9])F(0[1-9]|1[0-9]|2[0-4])(?![A-Za-z0-9])")


def shop_files() -> list[Path]:
    files = [path for path in SHOP.rglob("*") if path.is_file()]
    return [path for path in files if "__pycache__" not in path.parts]


def revealing_words(text: str) -> list[str]:
    text = text.replace(LIBRARY_CALL, "")
    return [
        match.group()
        for pattern in (REVEALING, CATALOGUE_ID)
        for match in pattern.finditer(text)
    ]


@pytest.mark.parametrize(
    "text", ["a_fault", "PayFault", "injected", "Chaos", "simulated", "see F07", "F24"]
)
def test_the_word_check_finds_revealing_words(text: str) -> None:
    assert revealing_words(text)


def test_the_word_check_allows_ordinary_words() -> None:
    assert not revealing_words(
        "default DEFAULT default_factory F25 AF07 nightshift_shop"
    )


def test_no_file_or_name_reveals_an_incident() -> None:
    files = shop_files()
    assert len(files) > 20
    for path in files:
        name = str(path.relative_to(SHOP))
        assert not revealing_words(name), name
        assert not revealing_words(path.read_text(encoding="utf-8")), name


def test_there_are_exactly_eight_services() -> None:
    names = {path.stem for path in SERVICES.glob("*.py")} - {"__init__"}
    assert names == SERVICE_NAMES


def imported_modules(path: Path) -> set[str]:
    """Return every imported module, with relative imports written in full."""
    package = path.relative_to(SOURCE.parent).with_suffix("").parts[:-1]
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = package[: len(package) - node.level + 1] if node.level else ()
            module = ".".join([*base, *([node.module] if node.module else [])])
            found.add(module)
            found.update(f"{module}.{alias.name}" for alias in node.names)
    return found


def test_services_never_import_each_other() -> None:
    package = "nightshift_shop.services"
    for path in SOURCE.rglob("*.py"):
        if path.name == "__main__.py":
            continue  # It starts the one service that was asked for.
        found = {
            name
            for name in imported_modules(path)
            if name == package or name.startswith(f"{package}.")
        }
        assert not found, path


def test_only_the_log_module_writes_output() -> None:
    """Anything else could write text that no template describes."""
    for path in SOURCE.rglob("*.py"):
        if path.name == "logs.py":
            continue
        text = path.read_text(encoding="utf-8")
        for word in ("getLogger", "print(", "sys.stdout", "sys.stderr", "._write("):
            assert word not in text, f"{path}: {word}"


def test_every_log_message_is_a_constant() -> None:
    assert len(collect(SOURCE)["templates"]) > 10


@pytest.mark.parametrize(
    "call",
    [
        'log.info("order_placed", f"Order {number} placed.")',
        'log.info("order_placed", "Order " + number)',
        'log.info("order_placed", "Order %s" % number)',
        'log.info("order_placed", "Order {}".format(number))',
        'log.info("order_placed", message)',
        'log.info(f"order_{number}", "Order placed.")',
        'self.runtime.log.error("order_placed", f"{number}")',
        'log.warning("order_placed")',
        'log.info("order_placed", "Order placed.", **values)',
        'log.info("order_placed", "Order placed.", number, order_id="1")',
        'log.info("Order Placed", "Order placed.")',
        'log.info("order_placed", "Order placed.", surprise=1)',
        'logging.getLogger("x").warning("text")',
    ],
)
def test_refuses_a_log_call_that_is_not_constant(call: str, tmp_path: Path) -> None:
    (tmp_path / "module.py").write_text(f"{call}\n", encoding="utf-8")
    with pytest.raises(LogCallError, match=r"module\.py:1"):
        collect(tmp_path)


def test_refuses_two_meanings_for_one_event(tmp_path: Path) -> None:
    (tmp_path / "module.py").write_text(
        'log.info("saved", "Saved.")\nlog.info("saved", "Stored.")\n', encoding="utf-8"
    )
    with pytest.raises(LogCallError, match="saved"):
        collect(tmp_path)


def test_the_template_file_is_current() -> None:
    message = "log_templates.json is stale. Run 'make log-templates'."
    assert OUTPUT.read_text(encoding="utf-8") == render(collect(SOURCE)), message


def test_text_that_a_client_controls_is_marked_untrusted() -> None:
    fields = json.loads(OUTPUT.read_text(encoding="utf-8"))["fields"]
    for name in ("user_agent", "search_text", "delivery_note", "cart_id", "product_id"):
        assert fields[name] == "untrusted", name
    assert set(fields.values()) == {"trusted", "untrusted"}


def test_the_untrusted_text_is_really_logged() -> None:
    templates = json.loads(OUTPUT.read_text(encoding="utf-8"))["templates"]
    logged = {name for template in templates for name in template["fields"]}
    assert {"user_agent", "search_text", "delivery_note"} <= logged
