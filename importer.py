
import os
from pathlib import Path
import fitz
import shutil
import subprocess
import tempfile


MAX_PDF_PAGES = 50
MAX_OCR_PDF_PAGES = 20
MAX_EXTRACTED_TEXT_CHARS = 50_000


class PdfLimitError(ValueError):
    """Raised when a PDF exceeds a processing limit."""


class OcrUnavailableError(RuntimeError):
    """Raised when the OCR dependency cannot be used."""


def _resolve_tesseract() -> str:
    """Locate Tesseract via TESSERACT_CMD or PATH."""

    configured = os.environ.get("TESSERACT_CMD", "").strip()

    if configured:
        candidate = Path(configured)

        if candidate.is_file():
            return str(candidate)

        found = shutil.which(configured)

        if found:
            return found

        raise OcrUnavailableError("OCR service is unavailable.")

    found = shutil.which("tesseract")

    if not found:
        raise OcrUnavailableError("OCR service is unavailable.")

    return found


def _open_pdf(path: Path):
    """Open a PDF from memory to avoid holding an OS file handle."""

    return fitz.open(stream=path.read_bytes(), filetype="pdf")


def pdf_page_count(pdf_path: str) -> int:
    """Return the page count without rendering or OCR work."""

    path = Path(pdf_path)

    if not path.is_file():
        raise FileNotFoundError(f"PDF not found: {path}")

    if path.suffix.lower() != ".pdf":
        raise ValueError("Only PDF files are supported")

    try:
        with _open_pdf(path) as document:
            return document.page_count
    except fitz.FileDataError as error:
        raise ValueError("Invalid PDF file.") from error


def _check_page_limit(document, max_pages: int | None):
    if max_pages is not None and document.page_count > max_pages:
        raise PdfLimitError(
            f"PDF has {document.page_count} pages. "
            f"Maximum is {max_pages}."
        )


def _check_text_limit(total_chars: int, max_chars: int | None):
    if max_chars is not None and total_chars > max_chars:
        raise PdfLimitError(
            f"PDF text exceeds the {max_chars:,}-character limit."
        )


def extract_pdf_sections(
    pdf_path: str,
    max_pages: int | None = None,
    max_chars: int | None = None,
) -> list[dict]:
    """Extract text from a PDF, preserving page references."""

    path = Path(pdf_path)

    if not path.is_file():
        raise FileNotFoundError(f"PDF not found: {path}")

    if path.suffix.lower() != ".pdf":
        raise ValueError("Only PDF files are supported")

    sections = []

    try:
        with _open_pdf(path) as document:
            if document.is_encrypted:
                raise ValueError("Password-protected PDF is not supported")

            _check_page_limit(document, max_pages)

            total_chars = 0

            for page_number, page in enumerate(document, start=1):
                text = page.get_text("text", sort=False).strip()

                if not text:
                    continue

                total_chars += len(text)
                _check_text_limit(total_chars, max_chars)

                sections.append({
                    "heading": f"Page {page_number}",
                    "page": page_number,
                    "text": text
                })
    except fitz.FileDataError as error:
        raise ValueError("Invalid PDF file.") from error

    if not sections:
        raise ValueError(
            "No extractable text found. "
            "This PDF may require OCR."
        )

    return sections


def extract_pdf_sections_ocr(
    pdf_path: str,
    max_pages: int | None = None,
    max_chars: int | None = None,
) -> list[dict]:
    """Extract Persian PDF text using Tesseract OCR."""

    tesseract_exe = _resolve_tesseract()

    path = Path(pdf_path)

    if not path.is_file():
        raise FileNotFoundError(f"PDF not found: {path}")

    if path.suffix.lower() != ".pdf":
        raise ValueError("Only PDF files are supported")

    sections = []

    try:
        with _open_pdf(path) as document:
            if document.is_encrypted:
                raise ValueError("Password-protected PDF is not supported")

            _check_page_limit(document, max_pages)

            total_chars = 0

            for page_number, page in enumerate(document, start=1):
                pix = page.get_pixmap(dpi=300, alpha=False)

                with tempfile.TemporaryDirectory() as temp_dir:
                    image_path = Path(temp_dir) / "page.png"
                    image_path.write_bytes(pix.tobytes("png"))

                    try:
                        result = subprocess.run(
                            [
                                tesseract_exe,
                                str(image_path),
                                "stdout",
                                "-l",
                                "fas",
                                "--psm",
                                "3",
                            ],
                            capture_output=True,
                            text=True,
                            encoding="utf-8",
                            errors="replace",
                            check=True,
                            timeout=120,
                        )
                    except (
                        FileNotFoundError,
                        PermissionError,
                        subprocess.CalledProcessError,
                        subprocess.TimeoutExpired,
                    ) as error:
                        raise OcrUnavailableError(
                            "OCR service is unavailable."
                        ) from error

                text = result.stdout.strip()

                if text:
                    total_chars += len(text)
                    _check_text_limit(total_chars, max_chars)

                    sections.append({
                        "heading": f"Page {page_number}",
                        "page": page_number,
                        "text": text,
                    })
    except fitz.FileDataError as error:
        raise ValueError("Invalid PDF file.") from error

    if not sections:
        raise ValueError("OCR could not extract text from PDF")

    return sections




