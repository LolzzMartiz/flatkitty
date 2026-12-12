"""Text from invoice attachments: PDF text layer first (pypdf), OCR fallback (PaddleOCR) for scanned
PDFs, image-only tables and image attachments. Everything runs locally."""
import base64
import io
import re
import threading

MAX_BYTES = 6 * 1024 * 1024
MAX_FILES = 3
MAX_CHARS = 6000
MAX_RENDER_PX = 2500    # longest side of a rendered PDF page (A4 at the normal 1.6 scale is ~1350 px)
MAX_IMAGE_PIXELS = 40_000_000  # refuse absurd images instead of decoding gigabytes
_ocr = None
_ocr_lock = threading.Lock()
MONEY_HINT = re.compile(r"(total|amount|grand|paid|payable|₹|rs\.?|inr)[^\n]{0,40}\d[\d,]*\.\d{2}", re.I)


def ocr_engine():
    """PaddleOCR (Baidu, open source). Loaded once, on first use (~2 s); models are cached locally."""
    global _ocr
    with _ocr_lock:
        if _ocr is None:
            import paddle
            # Paddle's glog handler catches SIGTERM and then segfaults while printing a stack, so every normal
            # stop of a sync showed macOS's "Python quit unexpectedly" dialog. Let Python handle signals.
            paddle.disable_signal_handler()
            from paddleocr import PaddleOCR
            # Mobile models: ~6x faster than the default medium ones on a laptop CPU, same totals on bills.
            _ocr = PaddleOCR(lang="en", text_detection_model_name="PP-OCRv5_mobile_det",
                             text_recognition_model_name="PP-OCRv5_mobile_rec", use_doc_orientation_classify=False,
                             use_doc_unwarping=False, use_textline_orientation=False)
        return _ocr


def ocr_image(img) -> str:
    """img: numpy array (RGB)."""
    import numpy as np
    out = []
    for res in ocr_engine().predict(np.asarray(img)[:, :, ::-1]):  # Paddle expects BGR
        out.extend(res["rec_texts"] if isinstance(res, dict) else res.json["res"]["rec_texts"])
    return "\n".join(out)


def ocr_pdf(raw: bytes, max_pages=2) -> str:
    import pypdfium2 as pdfium
    pdf = pdfium.PdfDocument(raw)
    texts = []
    for i in range(min(len(pdf), max_pages)):
        w, h = pdf[i].get_size()  # points; a hostile PDF can declare a huge page
        scale = min(1.6, MAX_RENDER_PX / max(w, h, 1))
        img = pdf[i].render(scale=scale).to_pil().convert("RGB")
        texts.append(ocr_image(img))
    return "\n".join(texts)


def pdf_text(raw: bytes) -> tuple[str, str]:
    """Return (text, method). Uses the text layer when it contains amounts, else OCR."""
    from pypdf import PdfReader
    text = ""
    try:
        r = PdfReader(io.BytesIO(raw))
        if r.is_encrypted:
            r.decrypt("")  # most bill PDFs are "encrypted" with an empty password just to block editing
        text = "\n".join((p.extract_text() or "") for p in r.pages[:6])
    except Exception:
        text = ""
    if len(text.strip()) > 200 and MONEY_HINT.search(text):
        return text, "pdf-text"
    try:
        return ocr_pdf(raw), "ocr"
    except Exception as e:
        return text, f"pdf-text (ocr failed: {type(e).__name__})"


def attachment_text(svc, msg) -> tuple[str, list]:
    """Concatenated text of a message's PDF/image attachments, plus a log of what was read."""
    chunks, log = [], []
    for a in msg.get("attachments", [])[:MAX_FILES]:
        name, mime = a["filename"], (a["mime"] or "").lower()
        is_pdf = name.lower().endswith(".pdf") or "pdf" in mime
        is_img = mime.startswith("image/") or name.lower().endswith((".png", ".jpg", ".jpeg"))
        if not (is_pdf or is_img) or not a.get("attachment_id") or (a.get("size") or 0) > MAX_BYTES:
            continue
        try:
            data = svc.users().messages().attachments().get(userId="me", messageId=msg["id"],
                                                            id=a["attachment_id"]).execute(num_retries=3)["data"]
            raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
            if is_pdf:
                text, method = pdf_text(raw)
            else:
                from PIL import Image
                Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
                text, method = ocr_image(Image.open(io.BytesIO(raw)).convert("RGB")), "ocr"
            text = re.sub(r"[ \t]+", " ", text).strip()
            if text:
                chunks.append(f"--- attachment: {name} ({method}) ---\n{text}")
                log.append(f"{name}:{method}")
        except Exception as e:
            log.append(f"{name}:failed ({type(e).__name__})")
    joined = "\n\n".join(chunks)
    return joined[:MAX_CHARS], log
