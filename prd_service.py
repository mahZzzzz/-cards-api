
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
from schemas import Breakdown
from embeddings import similar_cards


def generate_prd_breakdown(
    pdf_path: str,
    use_ocr: bool = False,
    existing_cards: list[dict] | None = None,
) -> Breakdown:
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



    
    # Check new drafts against existing board cards
    for draft in breakdown.cards:
        matches = similar_cards(
            text=draft.title,
            existing_cards=existing_cards or [],
        )

        draft.possible_duplicate = bool(matches)


    # Step 5: Return validated drafts
    return breakdown
