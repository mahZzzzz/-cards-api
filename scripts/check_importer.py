"""Manual check: plain-text extraction from an English sample PDF.

Operator script, not part of the automated test suite. Nothing runs on import;
execute it directly from the repository root:

    python scripts/check_importer.py

It needs the sample PDF at PDF_PATH and writes extracted_text.txt into the
working directory. No network access is involved.
"""

import sys
from pathlib import Path


PDF_PATH = "sample_prds/sample_english.pdf"
OUTPUT_PATH = "extracted_text.txt"


def add_project_root_to_path() -> None:
    """Make the top-level project modules importable when run as a script."""

    project_root = str(Path(__file__).resolve().parent.parent)

    if project_root not in sys.path:
        sys.path.insert(0, project_root)


def main() -> None:
    add_project_root_to_path()

    from importer import extract_pdf_sections

    sections = extract_pdf_sections(PDF_PATH)

    output = []

    for section in sections:
        output.append(
            f"PAGE {section['page']}\n\n{section['text']}"
        )

    Path(OUTPUT_PATH).write_text(
        "\n\n" + "=" * 40 + "\n\n".join(output),
        encoding="utf-8",
    )

    print("Extracted pages:", len(sections))
    print("Text saved to extracted_text.txt")


if __name__ == "__main__":
    main()
