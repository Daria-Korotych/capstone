import re
from pathlib import Path

import pytest
import yaml

from kv.coordinator.app import create_coordinator_app
from kv.settings import Settings

CONTRACT = Path(__file__).parent.parent / "api" / "openapi.yaml"
HTTP_METHODS = {"get", "put", "post", "delete", "head"}
PATH_CONVERTER = re.compile(r"\{(\w+):path\}")
NEW_M4_PATHS = {"/metrics", "/sd/targets"}


def operations(paths: dict) -> set[tuple[str, str]]:
    return {
        (PATH_CONVERTER.sub(r"{\1}", path), method.upper())
        for path, item in paths.items()
        for method in item
        if method in HTTP_METHODS
    }


def implemented_operations(tmp_path) -> set[tuple[str, str]]:
    settings = Settings(role="coordinator", mode="single", catalog_path=tmp_path / "c.json")
    app = create_coordinator_app(settings)
    return {
        (PATH_CONVERTER.sub(r"{\1}", r.path), m)
        for r in app.routes
        for m in getattr(r, "methods", ())
        if m not in {"OPTIONS"}
        and r.path not in {"/openapi.json", "/docs", "/redoc"}
        and not r.path.startswith("/docs/")
    }


def contract_operations() -> set[tuple[str, str]]:
    return operations(yaml.safe_load(CONTRACT.read_text())["paths"])


def test_openapi_matches_contract(tmp_path):
    implemented = {op for op in implemented_operations(tmp_path) if op[0] not in NEW_M4_PATHS}
    contract = {op for op in contract_operations() if op[0] not in NEW_M4_PATHS}
    assert implemented == contract


@pytest.mark.xfail(strict=True, reason="/metrics and /sd/targets are implemented in M4 task 3")
def test_openapi_m4_paths_are_implemented(tmp_path):
    implemented = {op for op in implemented_operations(tmp_path) if op[0] in NEW_M4_PATHS}
    contract = {op for op in contract_operations() if op[0] in NEW_M4_PATHS}
    assert implemented == contract
