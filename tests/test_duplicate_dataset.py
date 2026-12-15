"""Structural checks for the synthetic duplicate-pair dataset.

The dataset is an initial, synthetic labelling aid. These tests verify its
shape and composition only; they say nothing about real-board accuracy.
"""

import json
from collections import Counter
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "evals" / "duplicate_pairs.jsonl"

EXPECTED_CATEGORIES = {
    "true_duplicate_en": 6,
    "true_duplicate_fa": 4,
    "true_duplicate_cross_language": 3,
    "true_duplicate_spelling_variant": 3,
    "unrelated_negative": 8,
    "same_domain_hard_negative": 8,
    "near_miss_hard_negative": 8,
}

REQUIRED_FIELDS = {
    "id",
    "split",
    "language",
    "category",
    "new",
    "existing",
    "label",
    "notes",
    "synthetic",
    "label_status",
}


def load_pairs():
    assert DATASET.is_file(), f"missing dataset: {DATASET}"
    lines = DATASET.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def test_dataset_has_forty_unique_pairs():
    pairs = load_pairs()

    assert len(pairs) == 40
    assert len({pair["id"] for pair in pairs}) == 40


def test_category_counts_match_the_plan():
    pairs = load_pairs()

    assert Counter(pair["category"] for pair in pairs) == EXPECTED_CATEGORIES


def test_label_counts_are_sixteen_positive_and_twenty_four_negative():
    pairs = load_pairs()
    labels = Counter(pair["label"] for pair in pairs)

    assert labels == {1: 16, 0: 24}


def test_splits_are_thirty_dev_and_ten_confirmation():
    pairs = load_pairs()
    splits = Counter(pair["split"] for pair in pairs)

    assert splits == {"dev": 30, "confirmation": 10}


@pytest.mark.parametrize("split", ["dev", "confirmation"])
def test_each_split_contains_both_labels(split):
    pairs = [pair for pair in load_pairs() if pair["split"] == split]

    assert {pair["label"] for pair in pairs} == {0, 1}


def test_every_record_has_the_documented_shape():
    for pair in load_pairs():
        assert REQUIRED_FIELDS <= pair.keys(), pair["id"]

        assert pair["synthetic"] is True, pair["id"]
        assert pair["label_status"] == "synthetic-unreviewed", pair["id"]
        assert pair["label"] in (0, 1), pair["id"]
        assert pair["language"] in {"en", "fa", "mixed"}, pair["id"]
        assert pair["category"] in EXPECTED_CATEGORIES, pair["id"]

        for side in ("new", "existing"):
            assert isinstance(pair[side]["title"], str), pair["id"]
            assert pair[side]["title"].strip(), pair["id"]

        assert pair["new"]["goal"].strip(), pair["id"]
        assert isinstance(pair["existing"]["description"], str), pair["id"]
        assert pair["notes"].strip(), pair["id"]


def test_pair_signatures_are_unique():
    pairs = load_pairs()
    signatures = {
        (
            pair["language"],
            pair["new"]["title"].strip().casefold(),
            pair["existing"]["title"].strip().casefold(),
        )
        for pair in pairs
    }

    assert len(signatures) == len(pairs)


def test_cross_language_pairs_are_mixed_and_same_requirement():
    pairs = [
        pair
        for pair in load_pairs()
        if pair["category"] == "true_duplicate_cross_language"
    ]

    assert len(pairs) == 3
    assert all(pair["language"] == "mixed" for pair in pairs)
    assert all(pair["label"] == 1 for pair in pairs)


def test_spelling_variant_pairs_contain_a_variant_character():
    pairs = [
        pair
        for pair in load_pairs()
        if pair["category"] == "true_duplicate_spelling_variant"
    ]

    assert len(pairs) == 3
    for pair in pairs:
        combined = pair["new"]["title"] + pair["existing"]["title"]

        assert (
            "\u200c" in combined
            or "\u064a" in combined
            or "\u0643" in combined
        ), pair["id"]


def test_negative_pairs_never_carry_label_one():
    for pair in load_pairs():
        if "negative" in pair["category"]:
            assert pair["label"] == 0, pair["id"]
        else:
            assert pair["label"] == 1, pair["id"]
