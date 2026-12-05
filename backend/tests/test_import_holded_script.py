"""The Holded importer script: export file discovery and the category map file."""

import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "import_holded.py"
EXAMPLE_MAP = SCRIPT.with_name("holded_category_map.example.json")


@pytest.fixture()
def holded():
    spec = importlib.util.spec_from_file_location("import_holded_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_discover_files_by_pattern_and_override(holded, tmp_path):
    for name in ("Mi Empresa - Contactos.xlsx", "Ingresos 2025.xlsx", "Ingresos 2026.xlsx",
                 "Compras.xlsx", "~$Compras.xlsx", "Informe Nóminas - Ana.xlsx"):
        (tmp_path / name).write_bytes(b"")
    (tmp_path / "otro.xlsx").write_bytes(b"")

    found = holded.discover_files(tmp_path, {})
    assert [p.name for p in found["contacts"]] == ["Mi Empresa - Contactos.xlsx"]
    assert [p.name for p in found["invoices"]] == ["Ingresos 2025.xlsx", "Ingresos 2026.xlsx"]
    assert [p.name for p in found["purchases"]] == ["Compras.xlsx"]
    assert [p.name for p in found["payroll"]] == ["Informe Nóminas - Ana.xlsx"]
    assert found["services"] == []

    found = holded.discover_files(tmp_path, {"contacts": "otro.xlsx"})
    assert [p.name for p in found["contacts"]] == ["otro.xlsx"]


def test_category_map_loaded_from_file(holded, tmp_path):
    custom = tmp_path / "map.json"
    custom.write_text(json.dumps({
        "expense_categories": {"Viajes": {"name": "Viajes y dietas", "account_code": "62900000"}},
        "expense_fallback": {"name": "Varios", "account_code": "62900000"},
        "income_accounts": {"Consultoria": "70500000"},
    }), encoding="utf-8")
    holded.load_category_map(custom)
    assert holded.EXPENSE_CATEGORY_MAP == {"Viajes": ("Viajes y dietas", "62900000")}
    assert holded.FALLBACK_EXPENSE_CATEGORY == ("Varios", "62900000")
    assert holded.INCOME_ACCOUNT_MAP == {"Consultoria": "70500000"}


def test_example_category_map_matches_builtin_default(holded):
    holded.load_category_map(EXAMPLE_MAP)
    assert holded.EXPENSE_CATEGORY_MAP == holded.DEFAULT_EXPENSE_CATEGORY_MAP
    assert holded.FALLBACK_EXPENSE_CATEGORY == holded.DEFAULT_FALLBACK_EXPENSE_CATEGORY
    assert holded.INCOME_ACCOUNT_MAP == holded.DEFAULT_INCOME_ACCOUNT_MAP
