"""Finding N-4: manual investigation scripts must not be test-discoverable.

The repository root contains ``test_*.py`` helpers that call the Groq API, run
Tesseract OCR, load an embedding model or write files the moment they are
imported. Any pytest invocation that collects them turns a unit-test run into
network calls, and they fail outright when ``GROQ_API_KEY`` is missing. They
belong in ``scripts/`` with import-safe ``main()`` entry points.

These checks are static: nothing here imports or executes the scripts.
"""

import ast
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
TESTS = ROOT / "tests"

# Names the manual helpers are planned to take once they move out of the root.
MANUAL_SCRIPTS = [
    "check_groq.py",
    "check_instructor.py",
    "check_llm.py",
    "check_ocr.py",
    "check_importer.py",
    "check_similarity.py",
    "check_persian_pdf_to_cards.py",
]

DISCOVERY_PATTERNS = ("test_*.py", "*_test.py")

SKIP_DIRECTORY_NAMES = {
    ".git",
    ".venv",
    "venv",
    "env",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
}


def python_files(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []

    return sorted(
        path
        for path in directory.glob("*.py")
        if path.is_file() and not path.name.startswith("conftest")
    )


def read_pytest_ini(text: str) -> dict[str, str]:
    """Read the ``[pytest]`` section without depending on configparser."""

    values: dict[str, str] = {}
    section = None

    for raw_line in text.splitlines():
        line = raw_line.strip()

        if not line or line.startswith(("#", ";")):
            continue

        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1]
            continue

        if section == "pytest" and "=" in line:
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip()

    return values


def tracked_python_files() -> list[Path]:
    """Every project Python file, ignoring virtualenvs and build artifacts."""

    found = []

    for path in ROOT.rglob("*.py"):
        if any(part in SKIP_DIRECTORY_NAMES for part in path.parts):
            continue
        found.append(path)

    return sorted(found)


def is_main_guard(node: ast.AST) -> bool:
    if not isinstance(node, ast.If):
        return False

    test = node.test

    return (
        isinstance(test, ast.Compare)
        and isinstance(test.left, ast.Name)
        and test.left.id == "__name__"
    )


def module_side_effect_lines(path: Path) -> list[int]:
    """Return line numbers of top-level statements that run on import."""

    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    harmless = (
        ast.Import,
        ast.ImportFrom,
        ast.FunctionDef,
        ast.AsyncFunctionDef,
        ast.ClassDef,
    )
    offenders = []

    for node in tree.body:
        if isinstance(node, harmless):
            continue

        # A bare docstring or constant literal is inert.
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue

        if is_main_guard(node):
            continue

        # Assignments are only inert when their value cannot do anything.
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and not any(
            isinstance(child, ast.Call) for child in ast.walk(node)
        ):
            continue

        offenders.append(getattr(node, "lineno", 0))

    return offenders


def test_repository_root_has_no_test_named_scripts():
    strays = sorted(path.name for path in ROOT.glob("test_*.py"))

    assert strays == [], (
        "Manual helpers must move out of the repository root: "
        + ", ".join(strays)
    )


def test_no_test_named_files_outside_the_official_suite():
    strays = sorted(
        str(path.relative_to(ROOT))
        for path in tracked_python_files()
        if path.name.startswith("test_")
        and TESTS not in path.parents
        and SCRIPTS not in path.parents
    )

    assert strays == [], "Pytest-discoverable files outside tests/: " + ", ".join(
        strays
    )


def test_official_suite_still_lives_in_tests_directory():
    collected = python_files(TESTS)

    assert collected, "tests/ must keep the automated suite"
    assert all(path.name.startswith("test_") for path in collected)


@pytest.mark.parametrize("script_name", MANUAL_SCRIPTS)
def test_manual_helper_moved_into_scripts_directory(script_name):
    moved = SCRIPTS / script_name

    assert moved.is_file(), f"{script_name} is missing from scripts/"


def test_scripts_directory_is_not_test_discoverable():
    discoverable = sorted(
        path.name
        for path in python_files(SCRIPTS)
        if any(path.match(pattern) for pattern in DISCOVERY_PATTERNS)
    )

    assert discoverable == [], (
        "Files under scripts/ must not match pytest discovery patterns: "
        + ", ".join(discoverable)
    )


@pytest.mark.parametrize("script_name", MANUAL_SCRIPTS)
def test_manual_script_has_import_safe_entry_point(script_name):
    path = SCRIPTS / script_name

    if not path.is_file():
        pytest.skip(f"{script_name} has not been moved yet")

    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))

    defines_main = any(
        isinstance(node, ast.FunctionDef) and node.name == "main"
        for node in tree.body
    )
    has_guard = any(is_main_guard(node) for node in tree.body)
    side_effects = module_side_effect_lines(path)

    assert defines_main, f"{script_name} needs a main() function"
    assert has_guard, f"{script_name} needs an if __name__ == '__main__' guard"
    assert not side_effects, (
        f"{script_name} runs code at import time on line(s): {side_effects}"
    )


def test_pytest_is_configured_to_collect_only_the_official_suite():
    config = ROOT / "pytest.ini"
    assert config.is_file(), "pytest.ini is required to scope collection"

    values = read_pytest_ini(config.read_text(encoding="utf-8"))

    assert values.get("testpaths", "").split() == ["tests"], (
        "pytest.ini must set testpaths = tests"
    )
    assert "scripts" in values.get("norecursedirs", "").split(), (
        "pytest.ini must exclude scripts/ via norecursedirs"
    )
