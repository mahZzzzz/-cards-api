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
