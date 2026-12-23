"""Write the JSON Schemas in packages/core/schemas from the code."""

import json

from local_postgres import ROOT

from nightshift_core.alert import Alert
from nightshift_core.diagnosis import Diagnosis
from nightshift_core.label import Label
from nightshift_core.manifest import Manifest
from nightshift_core.model import StrictModel

SCHEMA_DIR = ROOT / "packages" / "core" / "schemas"
MODELS: dict[str, type[StrictModel]] = {
    "alert": Alert,
    "diagnosis": Diagnosis,
    "label": Label,
    "manifest": Manifest,
}


def render() -> dict[str, str]:
    return {
        name: json.dumps(model.model_json_schema(by_alias=True), indent=2) + "\n"
        for name, model in MODELS.items()
    }


if __name__ == "__main__":
    SCHEMA_DIR.mkdir(exist_ok=True)
    for name, text in render().items():
        (SCHEMA_DIR / f"{name}.schema.json").write_text(text, encoding="utf-8")
