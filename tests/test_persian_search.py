from assistant_service import search_cards_tool


def make_card(card_id=1, title="", description=""):
    return {"id": card_id, "title": title, "description": description}


def test_persian_query_matches_persian_title():
    card = make_card(title="طراحی صفحه اصلی")

    assert search_cards_tool("طراحی", [card]) == [card]


def test_persian_kaf_and_yeh_match_arabic_variants():
    persian = make_card(card_id=1, title="کتاب‌های کاربر")
    arabic = make_card(card_id=2, title="كتاب‌هاي كاربر")
    cards = [persian, arabic]

    # After folding, both spellings are equivalent and both cards match.
    assert search_cards_tool("کتاب", cards) == [persian, arabic]
    assert search_cards_tool("كتاب", cards) == [persian, arabic]
    assert search_cards_tool("كتاب", [persian]) == [persian]
    assert search_cards_tool("کتاب", [arabic]) == [arabic]
    assert search_cards_tool("ی", [arabic]) == [arabic]
    assert search_cards_tool("ي", [persian]) == [persian]


def test_variant_normalization_applies_to_description():
    card = make_card(description="بررسی كیفیت")

    assert search_cards_tool("کیفیت", [card]) == [card]


def test_mixed_english_and_persian_query():
    card = make_card(title="Fix ورود کاربر Login")

    assert search_cards_tool("fix ورود", [card]) == [card]
    assert search_cards_tool("کاربر login", [card]) == [card]
    assert search_cards_tool("FIX", [card]) == [card]


def test_search_preserves_original_text_exactly():
    title = "می‌خواهم 🎯 بَرمة كاربر"
    description = "توضیح كوتاه‌تر 🚀 با اعرابِ کامل"
    card = make_card(title=title, description=description)

    result = search_cards_tool("کاربر", [card])

    assert result == [card]
    assert result[0] is card
    assert result[0]["title"] == title
    assert result[0]["description"] == description
    assert "\u200c" in result[0]["title"]  # ZWNJ untouched
    assert "🎯" in result[0]["title"]
    assert "🚀" in result[0]["description"]
    assert "بَرمة" in result[0]["title"]  # diacritics untouched


def test_search_does_not_mutate_cards_and_empty_query_returns_all():
    card = make_card(title="مهمة كوچك", description="كيفية انجام")

    assert search_cards_tool("   ", [card]) == [card]
    assert card == {"id": 1, "title": "مهمة كوچك", "description": "كيفية انجام"}


# ---------------------------------------------------------------------------
# Finding N-4: the Persian half-space (ZWNJ, U+200C) must be equivalent to an
# ordinary space when searching, for the query and for the stored text, while
# stored and displayed content is never rewritten.
# ---------------------------------------------------------------------------

ZWNJ = "\u200c"


def test_half_space_in_card_matches_plain_space_query():
    card = make_card(title=f"می{ZWNJ}روم به مدرسه")

    assert search_cards_tool("می روم", [card]) == [card]


def test_plain_space_in_card_matches_half_space_query():
    card = make_card(title="کتاب های کاربر")

    assert search_cards_tool(f"کتاب{ZWNJ}های", [card]) == [card]


def test_half_space_query_matches_description():
    card = make_card(description=f"جای{ZWNJ}گیری ورودی‌ها")

    assert search_cards_tool("جای گیری", [card]) == [card]


def test_half_space_and_letter_variants_combine():
    # Arabic ك/ي folding and half-space folding apply together.
    persian = make_card(card_id=1, title=f"جای{ZWNJ}گاه كار")
    arabic = make_card(card_id=2, title=f"جای{ZWNJ}گاه کار")
    cards = [persian, arabic]

    assert search_cards_tool("جای گاه ک", cards) == [persian, arabic]
    assert search_cards_tool(f"جای{ZWNJ}گاه ك", cards) == [persian, arabic]


def test_repeated_separators_are_collapsed():
    card = make_card(title=f"نیم{ZWNJ}  ‌ روز", description="پایه\u200b\u200bدار")

    assert search_cards_tool("نیم روز", [card]) == [card]
    assert search_cards_tool(f"نیم{ZWNJ}روز", [card]) == [card]
    assert search_cards_tool("پایه دار", [card]) == [card]


def test_half_space_only_query_behaves_like_an_empty_query():
    cards = [make_card(card_id=1, title="سلام"), make_card(card_id=2, title="خداحافظ")]

    # No separator is a search term, so the whole board is returned, exactly
    # as for whitespace-only and empty queries.
    assert search_cards_tool(ZWNJ, cards) == cards
    assert search_cards_tool("\u200b", cards) == cards
    assert search_cards_tool(f" {ZWNJ} \u200b ", cards) == cards
    assert search_cards_tool("", cards) == cards


def test_half_space_matching_is_not_space_insensitive():
    # Folding half-spaces to spaces must not turn search into "ignore all
    # spaces", which would match unrelated words.
    joined = make_card(card_id=1, title="میروم")
    separated = make_card(card_id=2, title=f"می{ZWNJ}روم به مدرسه")
    cards = [joined, separated]

    assert search_cards_tool("میروم", cards) == [joined]
    assert search_cards_tool("کاربر", cards) == []


def test_half_space_search_leaves_card_content_untouched():
    title = f"می{ZWNJ}روم به مدرسه"
    description = f"کتاب{ZWNJ}های کاربر \u2800"
    card = make_card(title=title, description=description)
    snapshot = dict(card)

    result = search_cards_tool("کتاب های کاربر", [card])

    assert result == [card]
    assert result[0] is card
    assert card == snapshot
    assert card["title"] == title
    assert ZWNJ in card["title"]
    assert "\u2800" in card["description"]
