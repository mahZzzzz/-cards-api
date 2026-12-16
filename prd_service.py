
from importer import (
    MAX_EXTRACTED_TEXT_CHARS,
    MAX_OCR_PDF_PAGES,
    MAX_PDF_PAGES,
    PdfLimitError,
    extract_pdf_sections,
    extract_pdf_sections_ocr,
)
from llm import structured_completion
from prd_prompt import build_prd_messages
from schemas import Breakdown, BreakdownPreview, DuplicateMatch
from embeddings import similar_cards


# Provisional PRD-preview-only duplicate hint threshold.
#
# Source: evals/results/duplicate-20261209T174409486030Z/report.md, Condition C
# (title + goal vs title + description), selected on the dev split under the
# pre-registered FPR<=0.05 rule. On the 40 synthetic, unreviewed pairs it
# yielded 4 TP / 0 FP / 12 FN, i.e. high precision but recall ~0.25. It is
# therefore advisory only: a match is a prompt for human review, never a
# reason to block, skip or reject a card. The other callers of
# ``similar_cards`` keep its 0.50 default unchanged.
PRD_PREVIEW_DUPLICATE_THRESHOLD = 0.87


def generate_prd_breakdown(
    pdf_path: str,
    use_ocr: bool = False,
    existing_cards: list[dict] | None = None,
) -> BreakdownPreview:
    """Generate validated draft cards from a PDF."""

    # Step 1: Extract PDF text
    if use_ocr:
        sections = extract_pdf_sections_ocr(
            pdf_path,
            max_pages=MAX_OCR_PDF_PAGES,
            max_chars=MAX_EXTRACTED_TEXT_CHARS,
        )
    else:
        sections = extract_pdf_sections(
            pdf_path,
            max_pages=MAX_PDF_PAGES,
            max_chars=MAX_EXTRACTED_TEXT_CHARS,
        )

    if not sections:
        raise ValueError("No readable sections found in PDF")

    # Defense in depth for callers that supply their own extractor.
    extracted_chars = sum(len(section["text"]) for section in sections)
    if extracted_chars > MAX_EXTRACTED_TEXT_CHARS:
        raise PdfLimitError(
            "PDF text exceeds the "
            f"{MAX_EXTRACTED_TEXT_CHARS:,}-character limit."
        )

    # Step 2: Build the production prompt
    messages = build_prd_messages(sections)

    # Step 3: Generate and validate with Instructor
    # llm.py handles retries and model fallback
    breakdown = structured_completion(
        messages=messages,
        response_model=Breakdown,
        max_retries=2,
        temperature=0,
        max_completion_tokens=8192,
    )

    # Step 4: Check that cards were generated
    if not breakdown.cards:
        raise ValueError(
            "No draft cards were generated from the PRD"
        )



    
    # Check new drafts against existing board cards. Comparison is draft
    # title + goal vs existing title + description (Condition C). Matches are
    # advisory: every draft is still returned and ``possible_duplicate`` only
    # mirrors whether matches exist.
    preview = BreakdownPreview.model_validate(breakdown.model_dump())

    for draft in preview.cards:
        matches = similar_cards(
            text=f"{draft.title}\n{draft.goal}",
            existing_cards=existing_cards or [],
            threshold=PRD_PREVIEW_DUPLICATE_THRESHOLD,
        )

        draft.duplicate_matches = [
            DuplicateMatch(**match)
            for match in matches
        ]
        draft.possible_duplicate = bool(draft.duplicate_matches)

    # Step 5: Return validated drafts
    return preview
