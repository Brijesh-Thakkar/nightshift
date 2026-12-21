"""The committed OpenAPI file must match the code."""

from export_openapi import OPENAPI_PATH, render


def test_openapi_file_is_current() -> None:
    assert OPENAPI_PATH.read_text(encoding="utf-8") == render(), (
        "apps/api/openapi.json is stale. Run 'make openapi'."
    )
