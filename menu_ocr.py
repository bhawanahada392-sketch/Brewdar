"""Conservative menu OCR helpers. Extracted content is always a draft for owner review."""
from __future__ import annotations

import io
import re
import shutil
from pathlib import Path


PRICE_RE = re.compile(r"(?:₹|rs\.?\s*)?([0-9]{1,5})(?:\.00)?\s*$", re.IGNORECASE)
PRICE_MARKER_RE = re.compile(r"₹|\bRs\.?\b", re.IGNORECASE)
CATEGORY_WORDS = {
    "coffee": ("coffee", "espresso", "latte", "cappuccino", "americano", "mocha"),
    "tea": ("tea", "chai", "matcha"),
    "cold drinks": ("shake", "smoothie", "juice", "frappe", "lemonade", "cooler"),
    "food": ("sandwich", "burger", "pizza", "pasta", "fries", "wrap", "salad"),
    "desserts": ("cake", "brownie", "waffle", "pastry", "cookie", "dessert"),
}


def _tesseract():
    try:
        import pytesseract
    except ImportError as exc:
        raise RuntimeError("OCR dependencies are not installed. Install project requirements and Tesseract OCR.") from exc
    import os
    configured = os.environ.get("TESSERACT_CMD")
    if configured:
        pytesseract.pytesseract.tesseract_cmd = configured
    if not shutil.which(pytesseract.pytesseract.tesseract_cmd) and not Path(pytesseract.pytesseract.tesseract_cmd).exists():
        raise RuntimeError("Tesseract OCR is not installed or TESSERACT_CMD is not configured.")
    return pytesseract


def extract_text(file_bytes: bytes, extension: str) -> tuple[str, list[tuple[str, float]]]:
    """Return whole OCR text and (line, confidence %) pairs, without inventing data."""
    pytesseract = _tesseract()
    from PIL import Image
    if extension == "pdf":
        try:
            import fitz
        except ImportError as exc:
            raise RuntimeError("PDF OCR support is unavailable. Install PyMuPDF.") from exc
        try:
            document = fitz.open(stream=file_bytes, filetype="pdf")
        except Exception as exc:
            raise ValueError("The selected PDF could not be opened.") from exc
        if document.page_count > 10:
            raise ValueError("Menu PDFs can contain at most 10 pages.")
        images = []
        for page in document:
            if page.rect.width * page.rect.height * 4 > 30_000_000:
                raise ValueError("A PDF page is too large to process safely. Upload a lower-resolution image.")
            images.append(Image.open(io.BytesIO(page.get_pixmap(matrix=fitz.Matrix(2, 2)).tobytes("png"))).convert("RGB"))
    else:
        try:
            source_image = Image.open(io.BytesIO(file_bytes))
            if source_image.width * source_image.height > 30_000_000:
                raise ValueError("The selected image is too large to process safely.")
            images = [source_image.convert("RGB")]
        except Exception as exc:
            raise ValueError("The selected image could not be opened.") from exc
    chunks, lines = [], []
    for image in images:
        page_lines = []
        data = pytesseract.image_to_data(image, output_type=pytesseract.Output.DICT)
        grouped: dict[tuple[int, int, int], list[tuple[str, float]]] = {}
        for i, raw in enumerate(data["text"]):
            word = raw.strip()
            if not word:
                continue
            try:
                confidence = max(0.0, float(data["conf"][i]))
            except (ValueError, TypeError):
                confidence = 0.0
            key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
            grouped.setdefault(key, []).append((word, confidence))
        for words in grouped.values():
            text = " ".join(word for word, _ in words).strip()
            confidence = sum(conf for _, conf in words) / len(words)
            if text:
                page_lines.append((text, confidence))
                lines.append((text, confidence))
        chunks.append("\n".join(text for text, _ in page_lines))
    return "\n".join(chunks).strip(), lines


def categorize(name: str) -> str:
    text = name.casefold()
    for category, words in CATEGORY_WORDS.items():
        if any(word in text for word in words):
            return category
    return "Uncategorized"


def parse_menu_lines(lines: list[tuple[str, float]]) -> list[dict]:
    """Recognize only lines with an explicit currency marker and numeric amount."""
    parsed = []
    for raw, confidence in lines:
        match = PRICE_RE.search(raw)
        if not match or not PRICE_MARKER_RE.search(raw):
            continue
        name = raw[:match.start()].strip(" -:|.")
        if len(name) < 2 or len(name) > 120:
            continue
        parsed.append({"raw_text": raw[:1000], "item_name": name, "price": int(match.group(1)),
                       "category_name": categorize(name), "confidence": min(100, max(0, confidence)),
                       "needs_review": confidence < 80})
    return parsed
