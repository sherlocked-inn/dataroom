import asyncio
from datetime import UTC, datetime
from io import BytesIO

from pypdf import PdfReader, PdfWriter
from reportlab.lib.colors import Color
from reportlab.pdfgen import canvas


def _build_overlay_page(width: float, height: float, watermark_text: str) -> PdfReader:
    buffer = BytesIO()
    c = canvas.Canvas(buffer, pagesize=(width, height))
    c.saveState()
    c.setFillColor(Color(0.5, 0.5, 0.5, alpha=0.28))
    c.setFont("Helvetica-Bold", 18)

    # Diagonal repeating watermark across the page
    c.translate(width / 2, height / 2)
    c.rotate(35)
    for y_offset in (-200, 0, 200):
        c.drawCentredString(0, y_offset, watermark_text)
    c.restoreState()

    # Subtle footer stamp for audit traceability
    c.setFillColor(Color(0.35, 0.35, 0.35, alpha=0.6))
    c.setFont("Helvetica", 8)
    c.drawString(24, 16, watermark_text)

    c.save()
    buffer.seek(0)
    return PdfReader(buffer)


def apply_pdf_watermark_sync(pdf_bytes: bytes, recipient_label: str) -> bytes:
    """Stamp a dynamic confidential watermark onto every page of a PDF document."""
    timestamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    text = f"CONFIDENTIAL | {recipient_label} | {timestamp}"

    writer = PdfWriter(clone_from=BytesIO(pdf_bytes))

    for page in writer.pages:
        width = float(page.mediabox.width)
        height = float(page.mediabox.height)
        overlay = _build_overlay_page(width, height, text)
        page.merge_page(overlay.pages[0])

    output = BytesIO()
    writer.write(output)
    return output.getvalue()


async def apply_pdf_watermark(pdf_bytes: bytes, recipient_label: str) -> bytes:
    return await asyncio.to_thread(apply_pdf_watermark_sync, pdf_bytes, recipient_label)
