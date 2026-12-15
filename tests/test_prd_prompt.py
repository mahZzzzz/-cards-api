"""Golden regression for the production PRD prompt.

The snapshot in ``tests/fixtures/prd_prompt_golden.json`` was generated from
the prompt construction that shipped in ``prd_service.py`` before the pure
helper was extracted. Equality with the snapshot proves the production prompt
did not change.
"""

import copy
import json
from pathlib import Path

import prd_service
import prd_prompt


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "prd_prompt_golden.json"


def load_fixture():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_prompt_matches_the_pre_extraction_golden_snapshot():
    fixture = load_fixture()

    assert prd_prompt.build_prd_messages(fixture["sections"]) == fixture["messages"]


def test_prompt_helper_is_pure_and_does_not_mutate_sections():
    fixture = load_fixture()
    sections = copy.deepcopy(fixture["sections"])
    original = copy.deepcopy(sections)

    prd_prompt.build_prd_messages(sections)

    assert sections == original


def test_production_service_uses_the_shared_prompt_helper():
    assert prd_service.build_prd_messages is prd_prompt.build_prd_messages
