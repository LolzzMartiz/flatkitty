"""Pure email-rule parsers for recurring payments and subscriptions."""

from __future__ import annotations

import datetime
import re
from functools import lru_cache
from typing import Any

MERCHANT_ALIASES: dict[str, str] = {
    "ava lifestyle products": "rentickle",
    "ava lifestyle": "rentickle",
    "rentickle": "rentickle",
    "rentomojo limited": "rentomojo",
    "rentomojo": "rentomojo",
    "rentmojo": "rentomojo",
    "furlenco": "furlenco",
    "tata play fiber": "tata play fiber",
    "tataplay fiber": "tata play fiber",
    # R7: prepaid telecom operators (UPI merchants and senders)
    "reliance jio": "jio",
    "jio": "jio",
    "bharti airtel": "airtel",
    "airtel": "airtel",
    "vodafone idea": "vi",
}

# R7: prepaid plan validity by operator and price (paise -> days). Only full plans: data add-ons are not listed.
PREPAID_PLANS: dict[str, dict[int, int]] = {
    "jio": {19900: 18, 23900: 22, 29900: 28, 34900: 28, 39900: 28, 44900: 28, 47900: 56, 53300: 56,
            66600: 84, 79900: 84, 85900: 84, 118900: 84, 189900: 336, 359900: 365},
    "airtel": {19900: 28, 29900: 28, 34900: 28, 40900: 28, 44900: 28, 54900: 56, 64900: 56, 85900: 84,
               97900: 84, 199900: 365, 359900: 365},
    "vi": {19900: 28, 29900: 28, 34900: 28, 36500: 28, 57900: 56, 85900: 84, 99900: 84, 359900: 365},
}

_DOMAIN_BRANDS: dict[str, str] = {
    "rentickle": "rentickle",
    "rentomojo": "rentomojo",
    "rentmojo": "rentomojo",
    "furlenco": "furlenco",
    "tataplayfiber": "tata play fiber",
    "jio": "jio",
    "airtel": "airtel",
    "myvi": "vi",
}

CARD_PAYMENT_KEYS: tuple[str, ...] = (
    "card bill",
    "dreamplug paytech",
    "pyu dreamplug",
    "pyu*dreamplug",
    "cred club",
    "cred card",
)

BACKFILL_QUERY: str = (
    '(from:cred subject:(bill OR due OR statement)) OR subject:(mandate OR NACH OR "auto-debit" OR ECS OR '
    '"card statement" OR "monthly statement" OR "smart statement" OR "new bill presented" OR "plan annexure" OR '
    '"payment invoice" OR "next billing" OR "next due date" OR "order breakdown" OR "subscription is" OR renewed '
    'OR unlisted OR closure OR "payment due" OR invoice OR validity OR "plan expiry") OR from:(rentickle OR furlenco OR rentomojo OR rentmojo OR '
    "tataplayfiber)"
)

_BANKS: tuple[str, ...] = (
    "SBI",
    "HDFC",
    "ICICI",
    "AXIS",
    "KOTAK",
    "AMEX",
    "IDFC",
    "RBL",
    "YES",
    "AU",
)

_MONTHS: dict[str, int] = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}

_SIGNAL_KEYS: tuple[str, ...] = (
    "kind",
    "item_kind",
    "brand",
    "ref",
    "amount",
    "amount_rank",
    "min_due",
    "deposit",
    "due_on",
    "statement_on",
    "started_on",
    "due_day",
    "tenure_months",
    "cadence",
    "pay_method",
    "warning",
    "card_bank",
    "card_last4",
    "detail",
    "payment_received",  # card statements: "payments/credits received" since the last statement (R3)
    "plan_change",       # True when the email explicitly announces a new plan price (R4)
)

_DIGIT_REF_TOKEN = r"((?=[A-Za-z0-9-]*\d)[A-Za-z0-9-]+)"

_BANK_RE = re.compile(
    r"\b(" + "|".join(re.escape(b) for b in _BANKS) + r")\b",
    re.IGNORECASE,
)

_LAST4_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"•{1,4}\s*(\d{4})\b"),
    re.compile(r"\b[xX*]{2,}[-–]?(\d{4})\b"),
    re.compile(r"\bending\s+(?:with\s+)?(\d{4})\b", re.IGNORECASE),
    re.compile(r"\bconsumer\s+number\s+[xX*\d-]*?(\d{4})\b", re.IGNORECASE),
    re.compile(r"\bcard\s+no\.?\s+[xX*\d-]*?(\d{4})\b", re.IGNORECASE),
)

_AMOUNT_RE = re.compile(
    r"(?:₹|rs\.?)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)(?:\s*/-)?",
    re.IGNORECASE,
)

_ISO_DATE_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_DMY_SLASH_RE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b")
_DMY_DASH_MONTH_RE = re.compile(
    r"\b(\d{1,2})-([A-Za-z]{3,9})-(\d{4})\b"
)
_DMY_SPACE_MONTH_RE = re.compile(
    r"\b(\d{1,2})\s+([A-Za-z]{3,9})\s+(\d{4})\b"
)
_MDY_SPACE_MONTH_RE = re.compile(
    r"\b([A-Za-z]{3,9})\s+(\d{1,2}),\s*(\d{4})\b"
)
_MD_NO_YEAR_RE = re.compile(
    r"\b([A-Za-z]{3,9})\s+(\d{1,2})\b"
)


_NK_PREFIX = re.compile(r"^(?:out|in)\s*:\s*")
_NK_NONALNUM = re.compile(r"[^a-z0-9]+")
_NK_SPACES = re.compile(r"\s+")


@lru_cache(maxsize=8192)  # pure function of a short string; brand_of() calls it ~hundreds of times per email
def _norm_key(value: str) -> str:
    """Normalize a merchant name or key for prefix matching."""
    text = (value or "").strip().lower()
    text = _NK_PREFIX.sub("", text)
    text = _NK_NONALNUM.sub(" ", text)
    return _NK_SPACES.sub(" ", text).strip()


def _sender_display(sender: str) -> str:
    """Extract display/brand portion of a sender string, stripping <address>."""
    raw = (sender or "").strip()
    if "<" in raw:
        raw = raw.split("<", 1)[0].strip()
    return raw.strip('"').strip("'")


def _sender_address_parts(sender: str) -> list[str]:
    """Extract email address and domain/local tokens from a sender string."""
    raw = (sender or "").strip()
    m_ang = re.search(r"<([^>]+)>", raw)
    addr = (m_ang.group(1) if m_ang else raw).strip().strip('"').strip("'").lower()
    if "@" not in addr:
        return []
    local, domain = addr.split("@", 1)
    parts = [addr, domain]
    for label in domain.split("."):
        if label:
            parts.append(label)
    if local:
        parts.append(local)
    return parts


def _prefix_match(norm: str, prefix: str) -> bool:
    """Return True if norm starts with prefix on a token boundary."""
    p = _norm_key(prefix)
    if not p or not norm:
        return False
    if norm == p:
        return True
    if not norm.startswith(p):
        return False
    next_char = norm[len(p)]
    return not next_char.isalnum()


@lru_cache(maxsize=4096)  # MERCHANT_ALIASES is a constant, so the answer for a string never changes
def brand_of(name_or_key: str) -> str | None:
    """Resolve a canonical brand from a name or merchant key using longest prefix."""
    norm = _norm_key(name_or_key)
    if not norm:
        return None
    best_len = -1
    best_brand: str | None = None
    for raw_prefix, brand in MERCHANT_ALIASES.items():
        p = _norm_key(raw_prefix)
        if _prefix_match(norm, p) and len(p) > best_len:
            best_len = len(p)
            best_brand = brand
    return best_brand


def _brand_from_sender(sender: str) -> str | None:
    """Resolve brand from display name or email address/domain."""
    disp = _sender_display(sender)
    if disp and "@" not in disp:
        b = brand_of(disp)
        if b:
            return b
    raw = (sender or "").strip()
    m_ang = re.search(r"<([^>]+)>", raw)
    addr = (m_ang.group(1) if m_ang else raw).strip().strip('"').strip("'").lower()
    if "@" in addr:
        _, domain = addr.split("@", 1)
        for label in domain.split("."):
            lbl = label.strip().lower()
            if lbl in _DOMAIN_BRANDS:
                return _DOMAIN_BRANDS[lbl]
    for part in _sender_address_parts(sender):
        b = brand_of(part)
        if b:
            return b
    if disp:
        return brand_of(disp)
    return None


def _brand_from_text_aliases(text: str) -> str | None:
    """Find longest matching MERCHANT_ALIASES key anywhere in text."""
    low = re.sub(r"\s+", " ", (text or "").lower())
    if not low:
        return None
    best_len = -1
    best_brand: str | None = None
    for raw_key, brand in MERCHANT_ALIASES.items():
        k = re.sub(r"\s+", " ", raw_key.strip().lower())
        if not k:
            continue
        if re.search(r"(?<![a-z0-9])" + re.escape(k) + r"(?![a-z0-9])", low):
            if len(k) > best_len:
                best_len = len(k)
                best_brand = brand
    return best_brand


def is_card_payment_key(merchant_key: str) -> bool:
    """Return True when merchant_key identifies a card-bill payment rather than a subscription."""
    norm = _norm_key(merchant_key)
    if not norm:
        return False
    for prefix in CARD_PAYMENT_KEYS:
        p = _norm_key(prefix)
        if p and _prefix_match(norm, p):
            return True
    return False


def card_ident(text: str) -> tuple[str | None, str | None]:
    """Extract (bank, last4) from text; bank is uppercase or None, last4 is 4 digits or None."""
    body = text or ""
    bank: str | None = None
    m_bank = _BANK_RE.search(body)
    if m_bank:
        bank = m_bank.group(1).upper()

    last4: str | None = None
    for pat in _LAST4_PATTERNS:
        m_last = pat.search(body)
        if m_last:
            last4 = m_last.group(1)
            break

    return bank, last4


def needs_attachments(sender: str, subject: str) -> bool:
    """Return True only when attachments hold key details for known senders."""
    disp = _sender_display(sender).lower()
    addr = " ".join(_sender_address_parts(sender)).lower()
    combined_sender = f"{disp} {addr}"
    subj = (subject or "").lower()
    is_rmj = "rentomojo" in combined_sender or "rentmojo" in combined_sender
    if is_rmj and (
        "order confirmed" in subj
        or "order details" in subj
        or "order breakdown" in subj
    ):
        return True
    is_tata = "tata play" in combined_sender or "tataplay" in combined_sender
    if is_tata and ("plan annexure" in subj or "payment invoice" in subj):
        return True
    return False


def _paise(amount_str: str) -> int:
    """Convert a numeric rupee string to integer paise."""
    cleaned = (amount_str or "").replace(",", "").strip()
    if not cleaned:
        raise ValueError("empty amount")
    val = float(cleaned)
    if val < 0:
        raise ValueError("negative amount")
    return int(round(val * 100.0))


def _format_inr(paise: int | None) -> str:
    """Format paise as a compact rupee string for detail messages."""
    if paise is None:
        return ""
    rupees = paise / 100.0
    if abs(rupees - round(rupees)) < 1e-6:
        return f"₹{int(round(rupees)):,}"
    return f"₹{rupees:,.2f}"


def _valid_date(year: int, month: int, day: int) -> str | None:
    """Return YYYY-MM-DD if valid calendar date, else None."""
    try:
        dt = datetime.date(year, month, day)
    except ValueError:
        return None
    return dt.isoformat()


def _ref_year(msg_date: str | None) -> int:
    """Extract reference year from ISO msg['date'] or fall back to 2026."""
    if msg_date:
        m = _ISO_DATE_RE.search(msg_date)
        if m:
            return int(m.group(1))
        try:
            return datetime.datetime.fromisoformat(msg_date).year
        except ValueError:
            pass
    return 2026


def _parse_date_str(snippet: str, msg_date: str | None = None) -> str | None:
    """Parse common date formats into YYYY-MM-DD."""
    if not snippet:
        return None
    m = _ISO_DATE_RE.search(snippet)
    if m:
        return _valid_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))

    m = _DMY_SLASH_RE.search(snippet)
    if m:
        return _valid_date(int(m.group(3)), int(m.group(2)), int(m.group(1)))

    m = _DMY_DASH_MONTH_RE.search(snippet)
    if m:
        mon = _MONTHS.get(m.group(2).lower())
        if mon:
            return _valid_date(int(m.group(3)), mon, int(m.group(1)))

    m = _DMY_SPACE_MONTH_RE.search(snippet)
    if m:
        mon = _MONTHS.get(m.group(2).lower())
        if mon:
            return _valid_date(int(m.group(3)), mon, int(m.group(1)))

    m = _MDY_SPACE_MONTH_RE.search(snippet)
    if m:
        mon = _MONTHS.get(m.group(1).lower())
        if mon:
            return _valid_date(int(m.group(3)), mon, int(m.group(2)))

    return None


def _resolve_statement_on(
    text: str, due_on: str | None, msg_date: str | None
) -> str | None:
    """Extract statement/bill generated date, picking the year <= due_on within 60 days."""
    m_gen = re.search(
        r"(?:bill\s+generated\s+on|statement\s+date)\s+([A-Za-z]{3,9}\s+\d{1,2}(?:,\s*\d{4})?|\d{1,2}[-/][A-Za-z0-9]+[-/]\d{2,4})",
        text,
        re.IGNORECASE,
    )
    if not m_gen:
        return None
    raw_gen = m_gen.group(1).strip()
    direct = _parse_date_str(raw_gen, msg_date)
    if direct:
        return direct

    m_md = _MD_NO_YEAR_RE.search(raw_gen)
    if not m_md:
        return None
    mon = _MONTHS.get(m_md.group(1).lower())
    day = int(m_md.group(2))
    if not mon:
        return None

    due_dt = datetime.date.fromisoformat(due_on) if due_on else None
    base_year = due_dt.year if due_dt else _ref_year(msg_date)
    candidates: list[datetime.date] = []
    for y in (base_year - 1, base_year, base_year + 1):
        try:
            d = datetime.date(y, mon, day)
        except ValueError:
            continue
        if due_dt is None:
            candidates.append(d)
        elif d <= due_dt and (due_dt - d).days <= 60:
            candidates.append(d)

    if candidates:
        return max(candidates).isoformat()
    return _valid_date(base_year, mon, day)


def _make_signal(
    *,
    kind: str,
    item_kind: str | None = None,
    brand: str | None = None,
    ref: str | None = None,
    amount: int | None = None,
    amount_rank: int | None = None,
    min_due: int | None = None,
    deposit: int | None = None,
    due_on: str | None = None,
    statement_on: str | None = None,
    started_on: str | None = None,
    due_day: int | None = None,
    tenure_months: int | None = None,
    cadence: str | None = None,
    pay_method: str | None = None,
    warning: str | None = None,
    card_bank: str | None = None,
    card_last4: str | None = None,
    detail: str = "",
    payment_received: int | None = None,
    plan_change: bool | None = None,
) -> dict[str, Any]:
    """Construct a normalized signal dict containing all required keys."""
    sig: dict[str, Any] = {k: None for k in _SIGNAL_KEYS}
    sig.update(
        {
            "kind": kind,
            "item_kind": item_kind,
            "brand": brand,
            "ref": ref,
            "amount": amount,
            "amount_rank": amount_rank,
            "min_due": min_due,
            "deposit": deposit,
            "due_on": due_on,
            "statement_on": statement_on,
            "started_on": started_on,
            "due_day": due_day,
            "tenure_months": tenure_months,
            "cadence": cadence,
            "pay_method": pay_method,
            "warning": warning,
            "card_bank": card_bank,
            "card_last4": card_last4,
            "detail": (detail or "")[:160],
            "payment_received": payment_received,
            "plan_change": plan_change,
        }
    )
    return sig


def _extract_amount_after(pattern: str, text: str) -> int | None:
    """Find first amount after a label regex."""
    m = re.search(pattern, text, re.IGNORECASE)
    if not m:
        return None
    tail = text[m.end() : m.end() + 80]
    m_amt = _AMOUNT_RE.search(tail)
    if not m_amt:
        return None
    return _paise(m_amt.group(1))


def _is_ignored_generic_noise(sender: str, subject: str) -> bool:
    """Return True for known non-signal notifications (PayU, Order Approved, Recharge Link)."""
    s_low = (sender or "").lower()
    subj_low = (subject or "").lower()
    if "payu" in s_low and (
        "is successful" in subj_low or "paid via payment link" in subj_low
    ):
        return True
    if subj_low.startswith("order approved") or " order approved " in subj_low:
        return True
    if "recharge link" in subj_low:
        return True
    return False


def _rule_card_statement(
    sender: str, subject: str, text: str, attachment_text: str, msg_date: str | None
) -> list[dict[str, Any]]:
    """Parse CRED, bank statement, or BillPay credit card bill statements."""
    norm_text = re.sub(r"\s+", " ", text or "").strip()
    norm_subj = re.sub(r"\s+", " ", subject or "").strip()
    norm_att = re.sub(r"\s+", " ", attachment_text or "").strip()
    combined = f"{norm_subj} {norm_text} {norm_att}".strip()
    low = combined.lower()

    is_cred_bill = (
        ("new bill for your" in low and "card" in low)
        or ("smart statement" in low and "card" in low)
    )
    is_stmt = ("monthly statement" in low or "credit card statement" in low) and (
        "total amount due" in low or "payment due date" in low
    )
    is_billpay = "new bill presented" in low and "due by" in low
    if not (is_cred_bill or is_stmt or is_billpay):
        return []

    bank, last4 = card_ident(f"{norm_subj} {norm_text}")
    if not last4:
        _, last4 = card_ident(norm_att)

    amount = _extract_amount_after(r"total\s+amount\s+due", combined)
    if amount is None and is_billpay:
        amount = _extract_amount_after(r"\bnew\s+bill\s+of\b", combined)

    min_due = _extract_amount_after(r"min(?:imum)?(?:\s+amount)?\s+due", combined)
    # R3: the statement's "payments/credits received" closes the previous cycle when no payment email came.
    payment_received = _extract_amount_after(
        r"payments?\s*(?:/|&|and)?\s*(?:other\s+)?(?:credits?\s*)?received", combined
    )

    due_on: str | None = None
    m_due = re.search(
        r"(?:due\s+date|payment\s+due\s+date|due\s+by)\s*:?\s*([A-Za-z0-9,\s-]{6,25})",
        combined,
        re.IGNORECASE,
    )
    if m_due:
        due_on = _parse_date_str(m_due.group(1), msg_date)

    statement_on = _resolve_statement_on(combined, due_on, msg_date)
    label_bank = bank or "Card"
    label_card = f" •{last4}" if last4 else ""
    amt_str = _format_inr(amount)
    due_str = f" due {due_on}" if due_on else ""
    credit_limit = _extract_amount_after(r"(?:total\s+)?credit\s+limit", combined)
    limit_str = f" limit {_format_inr(credit_limit)}" if credit_limit else ""  # R9: reissued cards keep the limit
    detail = f"{label_bank}{label_card} statement {amt_str}{due_str}{limit_str}".strip()

    return [
        _make_signal(
            kind="statement",
            item_kind="card_bill",
            brand=None,
            ref=last4,
            amount=amount,
            min_due=min_due,
            due_on=due_on,
            statement_on=statement_on,
            card_bank=bank,
            card_last4=last4,
            detail=detail,
            payment_received=payment_received,
        )
    ]


def _rule_card_due_reminder(
    sender: str, subject: str, text: str, attachment_text: str, msg_date: str | None
) -> list[dict[str, Any]]:
    """Parse credit card due date reminders."""
    norm_text = re.sub(r"\s+", " ", text or "").strip()
    norm_subj = re.sub(r"\s+", " ", subject or "").strip()
    combined = f"{norm_subj} {norm_text}".strip()
    if "credit card bill is due" not in combined.lower():
        return []

    bank, last4 = card_ident(combined)
    if not (bank or last4):
        return []

    # Strip "latest statement detected ..." tail so stale/other amounts don't interfere.
    main_part = re.split(
        r"\blatest\s+statement\s+detected\b", combined, maxsplit=1, flags=re.IGNORECASE
    )[0]

    due_on: str | None = None
    m_due_val = re.search(
        r"\bdue\s+date\b\s*:?\s*(?:₹|rs\.?\s*[0-9][0-9,]*(?:\.[0-9]{1,2})?\s+)?([A-Za-z]+\s+\d{1,2},\s*\d{4}|\d{1,2}\s+[A-Za-z]+\s+\d{4}|\d{1,2}-[A-Za-z]+-\d{4}|\d{4}-\d{2}-\d{2})",
        main_part,
        re.IGNORECASE,
    )
    if m_due_val:
        due_on = _parse_date_str(m_due_val.group(1), msg_date)
    if not due_on:
        m_due = re.search(
            r"due\s+on\s+([A-Za-z]+\s+\d{1,2},\s*\d{4}|\d{1,2}\s+[A-Za-z]+\s+\d{4}|\d{1,2}-[A-Za-z]+-\d{4}|\d{4}-\d{2}-\d{2})",
            main_part,
            re.IGNORECASE,
        )
        if m_due:
            due_on = _parse_date_str(m_due.group(1), msg_date)

    amount: int | None = None
    m_labels_first = re.search(
        r"\bdue\s+amount\b\s+\bdue\s+date\b\s+(?:₹|rs\.?)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)",
        main_part,
        re.IGNORECASE,
    )
    if m_labels_first:
        amount = _paise(m_labels_first.group(1))
    else:
        m_amt = re.search(
            r"(?:₹|rs\.?)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)(?!\s*(?:cr\b|crore\b|lakh\b))",
            main_part,
            re.IGNORECASE,
        )
        if m_amt:
            amount = _paise(m_amt.group(1))

    label_bank = bank or "Card"
    label_card = f" •{last4}" if last4 else ""
    detail = f"{label_bank}{label_card} due {due_on or ''}".strip()

    return [
        _make_signal(
            kind="reminder",
            item_kind="card_bill",
            brand=None,
            ref=last4,
            amount=amount,
            due_on=due_on,
            card_bank=bank,
            card_last4=last4,
            detail=detail,
        )
    ]


def _rule_nach_form_rejected(
    sender: str, subject: str, text: str, attachment_text: str, msg_date: str | None
) -> list[dict[str, Any]]:
    """Parse subject/body NACH form rejected notices."""
    combined = f"{subject}\n{text}".strip()
    low = combined.lower()
    if "nach form rejected" not in low:
        return []

    brand = _brand_from_sender(sender) or _brand_from_text_aliases(combined)
    m_ref = re.search(r"#\s*" + _DIGIT_REF_TOKEN, combined)
    if not m_ref:
        m_ref = re.search(
            r"\b(?:order|subscription(?:\s+id)?)\s+" + _DIGIT_REF_TOKEN + r"\b",
            combined,
            re.IGNORECASE,
        )
    ref = m_ref.group(1) if m_ref else None
    warning = "Auto-debit failed (NACH form rejected): pay by link"
    detail = f"{(brand or 'Mandate').title()} NACH rejected {ref or ''}".strip()
    return [
        _make_signal(
            kind="mandate_rejected",
            item_kind="subscription" if brand else None,
            brand=brand,
            ref=ref,
            amount=None,
            amount_rank=None,
            pay_method="link",
            warning=warning,
            detail=detail,
        )
    ]


def _rule_nach_mandate(
    sender: str, subject: str, text: str, attachment_text: str, msg_date: str | None
) -> list[dict[str, Any]]:
    """Parse NACH / ECS mandate acceptance or rejection alerts."""
    combined = f"{subject}\n{text}"
    low = combined.lower()
    if "mandate" not in low or "umrn" not in low:
        return []

    m_umrn = re.search(r"\bUMRN\s+([A-Za-z0-9]+)\b", combined)
    ref = m_umrn.group(1) if m_umrn else None

    payee_name: str | None = None
    m_payee_line = re.search(
        r"\bIssued\s+to\s*:\s*([^\r\n]+)", combined, re.IGNORECASE
    )
    if m_payee_line:
        payee_name = m_payee_line.group(1).strip()
    else:
        m_payee = re.search(
            r"\bIssued\s+to\s+(.+?)\s+for\s+(?:maximum\s+value\s+of\s+)?(?:Rs\.?|₹)",
            combined,
            re.IGNORECASE,
        )
        if m_payee:
            payee_name = m_payee.group(1).strip()

    amount = _extract_amount_after(r"\bmaximum\s+amount\b", combined)
    if amount is None:
        amount = _extract_amount_after(r"(?:maximum\s+)?value\s+of", combined)

    brand = brand_of(payee_name) if payee_name else None
    if brand is None:
        brand = _brand_from_text_aliases(combined) or _brand_from_sender(sender)

    is_rejected = bool(re.search(r"\b(?:rejected|failed)\b", low))
    is_accepted = bool(re.search(r"\b(?:accepted|registered|successful)\b", low))
    if not (is_rejected or is_accepted):
        return []

    payee_label = payee_name or brand or "mandate"
    if is_rejected:
        m_reason = re.search(r"\bReason\s*:\s*([^\r\n.]+)", combined, re.IGNORECASE)
        reason = m_reason.group(1).strip().lower() if m_reason else "mandate rejected"
        warning = f"Auto-debit failed ({reason}): pay by link"
        detail = f"Mandate rejected {ref or ''} {payee_label}".strip()
        return [
            _make_signal(
                kind="mandate_rejected",
                item_kind="subscription" if brand else None,
                brand=brand,
                ref=ref,
                amount=amount,
                amount_rank=None,
                pay_method="link",
                warning=warning,
                detail=detail,
            )
        ]

    detail = f"Mandate accepted {ref or ''} {payee_label}".strip()
    return [
        _make_signal(
            kind="mandate",
            item_kind="subscription" if brand else None,
            brand=brand,
            ref=ref,
            amount=amount,
            amount_rank=3,
            pay_method="auto-debit",
            detail=detail,
        )
    ]


def _rule_tata_play_invoice(
    sender: str, subject: str, text: str, attachment_text: str, msg_date: str | None
) -> list[dict[str, Any]]:
    """Parse Tata Play Fiber payment invoices."""
    brand = _brand_from_sender(sender)
    combined = f"{subject}\n{text}\n{attachment_text}"
    low = combined.lower()
    if brand != "tata play fiber" and "tata play fiber" not in low:
        return []
    if "invoice" not in (subject or "").lower():
        return []
    if "data top-up" in low or "monthly bill" in (subject or "").lower():
        return []

    m_acct = re.search(
        r"\baccount\s+" + _DIGIT_REF_TOKEN + r"\b", combined, re.IGNORECASE
    )
    ref = m_acct.group(1) if m_acct else None

    m_credited = re.search(
        r"\bcredited\s+with\s+a\s+recharge\s+of\s+(?:rs\.?|₹)?\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)",
        combined,
        re.IGNORECASE,
    )
    if m_credited:
        amount = _paise(m_credited.group(1))
        started_on = _parse_date_str(msg_date or "", msg_date)
        if not started_on:
            m_dt = re.search(
                r"\b(\d{1,2}/\d{1,2}/\d{4})\s+\d{1,2}:\d{2}\b", combined
            )
            if m_dt:
                started_on = _parse_date_str(m_dt.group(1), msg_date)
        detail = f"Tata Play Fiber recharge {ref or ''} {_format_inr(amount)}".strip()
        return [
            _make_signal(
                kind="started",
                item_kind="utility",
                brand="tata play fiber",
                ref=ref,
                amount=amount,
                amount_rank=4,
                started_on=started_on,
                cadence="yearly",
                detail=detail,
            )
        ]

    has_12m = bool(re.search(r"\b12\s*months?\b|\b12m\b", combined, re.IGNORECASE))
    if not has_12m:
        return []
    amount = _extract_amount_after(r"total\s+amount\s+payable", combined)
    if amount is None:
        return []
    detail = f"Tata Play Fiber yearly {ref or ''} {_format_inr(amount)}".strip()
    return [
        _make_signal(
            kind="order",
            item_kind="utility",
            brand="tata play fiber",
            ref=ref,
            amount=amount,
            cadence="yearly",
            detail=detail,
        )
    ]


def _rule_tata_play_annexure(
    sender: str, subject: str, text: str, attachment_text: str, msg_date: str | None
) -> list[dict[str, Any]]:
    """Parse Tata Play Fiber Plan annexure emails/attachments."""
    brand = _brand_from_sender(sender)
    combined = f"{subject}\n{text}\n{attachment_text}"
    if brand != "tata play fiber" and "tata play fiber" not in combined.lower():
        return []
    if "plan annexure" not in combined.lower():
        return []

    m_acct = re.search(
        r"\baccount\s+" + _DIGIT_REF_TOKEN + r"\b", combined, re.IGNORECASE
    )
    ref = m_acct.group(1) if m_acct else None

    started_on: str | None = None
    due_on: str | None = None
    tenure_months: int | None = None

    m_ten = re.search(r"\b(\d+)\s*M\b[^\n]*?\bPlan\b", combined, re.IGNORECASE)
    if not m_ten:
        m_ten = re.search(r"\b(\d+)\s*months?\b|\b(\d+)m\b", combined, re.IGNORECASE)
    if m_ten:
        grp = m_ten.group(1) or (m_ten.lastindex and m_ten.group(m_ten.lastindex))
        if grp:
            tenure_months = int(grp)

    rows = re.findall(
        r"\b(\d{1,2}/\d{1,2}/\d{4})\s+(\d{1,2}/\d{1,2}/\d{4})\b",
        attachment_text or "",
    )
    if rows:
        started_on = _parse_date_str(rows[0][0], msg_date)
        m_days = re.search(
            r"\b\d{1,2}/\d{1,2}/\d{4}\s+\d{1,2}/\d{1,2}/\d{4}\s+(\d+)\b",
            attachment_text or "",
        )
        if started_on and tenure_months and m_days:
            period_days = int(m_days.group(1))
            start_dt = datetime.date.fromisoformat(started_on)
            due_on = (
                start_dt + datetime.timedelta(days=tenure_months * period_days)
            ).isoformat()
        else:
            last_end = _parse_date_str(rows[-1][1], msg_date)
            if last_end:
                end_dt = datetime.date.fromisoformat(last_end)
                due_on = (end_dt + datetime.timedelta(days=1)).isoformat()

    if not started_on and not tenure_months:
        return []

    detail = f"Tata Play Fiber annexure {ref or ''}".strip()
    return [
        _make_signal(
            kind="order",
            item_kind="utility",
            brand="tata play fiber",
            ref=ref,
            amount=None,
            amount_rank=None,
            due_on=due_on,
            started_on=started_on,
            tenure_months=tenure_months,
            cadence="yearly",
            detail=detail,
        )
    ]


_PLAN_CHANGE_RE = re.compile(
    r"\b(?:price|plan|tariff|rent|subscription)\s+(?:change|revision|update|increase|hike)"
    r"|\b(?:new|revised)\s+(?:price|tariff|plan\s+amount|monthly\s+rent|rent)\b",
    re.IGNORECASE,
)


def _rule_plan_change(
    sender: str, subject: str, text: str, attachment_text: str, msg_date: str | None
) -> list[dict[str, Any]]:
    """Parse an explicit plan/price change notice from a known brand (R4: the only one-email price change)."""
    brand = _brand_from_sender(sender) or _brand_from_text_aliases(subject)
    if not brand:
        return []
    combined = re.sub(r"\s+", " ", f"{subject} {text}")
    if not _PLAN_CHANGE_RE.search(combined):
        return []
    amount = _extract_amount_after(
        r"\b(?:new|revised)\s+(?:monthly\s+)?(?:price|tariff|plan\s+amount|rent|amount)", combined
    ) or _extract_amount_after(r"\bwill\s+be\s+charged\b", combined)
    if amount is None:
        return []
    m_ref = re.search(r"\b(?:order|account|subscription)\s*(?:no\.?|id|#)?\s*:?\s*#?" + _DIGIT_REF_TOKEN, combined, re.IGNORECASE)
    return [
        _make_signal(
            kind="plan_change",
            brand=brand,
            ref=m_ref.group(1) if m_ref else None,
            amount=amount,
            amount_rank=4,
            plan_change=True,
            detail=f"{brand.title()} plan change to {_format_inr(amount)}",
        )
    ]


def _rule_ecs_due_reminder(
    sender: str, subject: str, text: str, attachment_text: str, msg_date: str | None
) -> list[dict[str, Any]]:
    """Parse ECS auto-debit reminders and order due notices."""
    combined = f"{subject}\n{text}"
    brand = _brand_from_sender(sender) or _brand_from_text_aliases(combined)

    m_ecs = re.search(
        r"\becs\s+auto-debit\b.*?\bdated\s+([0-9]{1,2}/[0-9]{1,2}/[0-9]{4})\s+of\s+(?:rs\.?|₹)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)",
        combined,
        re.IGNORECASE | re.DOTALL,
    )
    if m_ecs:
        due_on = _parse_date_str(m_ecs.group(1), msg_date)
        amount = _paise(m_ecs.group(2))
        m_ord = re.search(
            r"\border\s*(?:no\.?\s*)?#?\s*" + _DIGIT_REF_TOKEN + r"\b",
            combined,
            re.IGNORECASE,
        )
        ref = m_ord.group(1) if m_ord else None
        detail = f"ECS debit order {ref or ''} {_format_inr(amount)} on {due_on or ''}".strip()
        return [
            _make_signal(
                kind="reminder",
                item_kind="subscription" if brand else None,
                brand=brand,
                ref=ref,
                amount=amount,
                amount_rank=2,
                due_on=due_on,
                pay_method="auto-debit",
                detail=detail,
            )
        ]

    m_due_order = re.search(
        # "Rs 722.16/- is due or will get due on 27 November 2026" and "Rs 777.00/- is due for your order N on …"
        r"(?:₹|rs\.?)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)(?:\s*/-)?\s+is\s+due(?:\s+or\s+will\s+get\s+due)?"
        r"(?:\s+for\s+(?:your\s+)?order(?:\s+id)?\s*(?:no\.?\s*)?#?\s*" + _DIGIT_REF_TOKEN + r")?"
        r"\s+on\s+([A-Za-z0-9,\s-]{6,25})",
        combined,
        re.IGNORECASE,
    )
    if m_due_order:
        amount = _paise(m_due_order.group(1))
        due_on = _parse_date_str(m_due_order.group(3), msg_date)
        ref: str | None = m_due_order.group(2)
        for src in (() if ref else (subject or "", text or "")):
            m_ord = re.search(
                r"\border\s*(?:id|no\.?)?\s*#?\s*" + _DIGIT_REF_TOKEN + r"\b",
                src,
                re.IGNORECASE,
            )
            if m_ord:
                ref = m_ord.group(1)
                break
        has_link = bool(re.search(r"\bpayment\s+link\b", combined, re.IGNORECASE))
        detail = f"Order {ref or ''} due {_format_inr(amount)} on {due_on or ''}".strip()
        return [
            _make_signal(
                kind="reminder",
                item_kind="subscription" if brand else None,
                brand=brand,
                ref=ref,
                amount=amount,
                amount_rank=2,
                due_on=due_on,
                pay_method="link" if has_link else None,
                detail=detail,
            )
        ]

    return []


def _rule_subscription_renewed(
    sender: str, subject: str, text: str, attachment_text: str, msg_date: str | None
) -> list[dict[str, Any]]:
    """Parse 'subscription is renewed' payment confirmations."""
    combined = f"{subject}\n{text}"
    if "subscription is renewed" not in combined.lower():
        return []

    brand = _brand_from_sender(sender)
    amount = _extract_amount_after(r"\bamount\s+paid\b", combined)
    if amount is None:
        m_amt = _AMOUNT_RE.search(combined)
        amount = _paise(m_amt.group(1)) if m_amt else None

    due_on: str | None = None
    m_per = re.search(
        r"\brenewed\s+for\s+([A-Za-z0-9,\s-]+?)\s*[-–]\s*",
        combined,
        re.IGNORECASE,
    )
    if m_per:
        due_on = _parse_date_str(m_per.group(1), msg_date)
    if not due_on:
        due_on = _parse_date_str(msg_date or "", msg_date)

    detail = f"{(brand or 'Subscription').title()} renewed {_format_inr(amount)}".strip()
    return [
        _make_signal(
            kind="renewed",
            item_kind="subscription" if brand else None,
            brand=brand,
            amount=amount,
            due_on=due_on,
            detail=detail,
        )
    ]


def _rule_renewal_reminder(
    sender: str, subject: str, text: str, attachment_text: str, msg_date: str | None
) -> list[dict[str, Any]]:
    """Parse 'next billing date is ...' renewal reminders."""
    combined = f"{subject}\n{text}"
    m_next = re.search(
        r"\bnext\s+billing\s+date\s+is\s+([A-Za-z0-9,\s-]{6,25})",
        combined,
        re.IGNORECASE,
    )
    if not m_next:
        return []

    brand = _brand_from_sender(sender)
    due_on = _parse_date_str(m_next.group(1), msg_date)
    m_amt = _AMOUNT_RE.search(combined)
    amount = _paise(m_amt.group(1)) if m_amt else None
    detail = f"{(brand or 'Subscription').title()} next billing {due_on or ''}".strip()
    return [
        _make_signal(
            kind="reminder",
            item_kind="subscription" if brand else None,
            brand=brand,
            amount=amount,
            due_on=due_on,
            detail=detail,
        )
    ]


def _rule_autopay_removed(
    sender: str, subject: str, text: str, attachment_text: str, msg_date: str | None
) -> list[dict[str, Any]]:
    """Parse card unlisted or autopay removed/cancelled/disabled notices."""
    combined = f"{subject}\n{text}"
    low = combined.lower()
    if not re.search(
        r"\bcard\s+has\s+been\s+unlisted\b|\bautopay\s+(?:has\s+been\s+)?(?:removed|cancelled|disabled)\b",
        low,
    ):
        return []

    brand = _brand_from_sender(sender) or _brand_from_text_aliases(combined)
    m_ref = re.search(
        r"\border\s+" + _DIGIT_REF_TOKEN + r"\b", combined, re.IGNORECASE
    )
    ref = m_ref.group(1) if m_ref else None
    warning = "Autopay removed: pay by link"
    detail = f"{(brand or 'Subscription').title()} autopay removed"
    return [
        _make_signal(
            kind="autopay_off",
            item_kind="subscription" if brand else None,
            brand=brand,
            ref=ref,
            pay_method="link",
            warning=warning,
            detail=detail,
        )
    ]


def _rule_cancelled(
    sender: str, subject: str, text: str, attachment_text: str, msg_date: str | None
) -> list[dict[str, Any]]:
    """Parse subscription cancellation, closure request, or pickup completion notices."""
    combined = f"{subject}\n{text}"
    low = combined.lower()
    if not re.search(
        r"\bsubscription\s+(?:cancelled|closed)\b|\bpickup\s+completed\b|\bclosure\s+request\b",
        low,
    ):
        return []

    brand = _brand_from_sender(sender) or _brand_from_text_aliases(combined)
    if not brand:
        return []

    m_ref = re.search(
        r"\b(?:order|subscription(?:\s+id)?)\s+" + _DIGIT_REF_TOKEN + r"\b",
        combined,
        re.IGNORECASE,
    )
    ref = m_ref.group(1) if m_ref else None
    detail = f"{brand.title()} cancelled {ref or ''}".strip()
    return [
        _make_signal(
            kind="cancelled",
            item_kind="subscription",
            brand=brand,
            ref=ref,
            detail=detail,
        )
    ]


def _rule_subscription_started(
    sender: str, subject: str, text: str, attachment_text: str, msg_date: str | None
) -> list[dict[str, Any]]:
    """Parse 'Your new subscription is active!' confirmations."""
    combined = f"{subject}\n{text}"
    if "your new subscription is active" not in combined.lower():
        return []

    brand = _brand_from_sender(sender)
    m_ref = re.search(
        r"\bSubscription\s+ID\s+" + _DIGIT_REF_TOKEN + r"\b", combined, re.IGNORECASE
    )
    ref = m_ref.group(1) if m_ref else None

    started_on: str | None = None
    m_st = re.search(
        r"(?:started\s+on|active\s+from)\s+([A-Za-z0-9,\s-]{6,25})",
        combined,
        re.IGNORECASE,
    )
    if m_st:
        started_on = _parse_date_str(m_st.group(1), msg_date)

    amount = _extract_amount_after(r"\bmonthly\s+rent\b", combined)
    detail = f"{(brand or 'Subscription').title()} active {ref or ''} {_format_inr(amount)}".strip()
    return [
        _make_signal(
            kind="started",
            item_kind="subscription",
            brand=brand,
            ref=ref,
            amount=amount,
            started_on=started_on,
            cadence="monthly",
            detail=detail,
        )
    ]


def _rule_rental_order(
    sender: str, subject: str, text: str, attachment_text: str, msg_date: str | None
) -> list[dict[str, Any]]:
    """Parse rental / subscription orders with monthly plans and optional deposits."""
    combined = f"{subject}\n{text}\n{attachment_text}"
    low = combined.lower()
    brand = _brand_from_sender(sender) or _brand_from_text_aliases(combined)
    if brand not in {"rentickle", "rentomojo", "furlenco"}:
        return []

    is_order = bool(
        re.search(
            r"\bnew\s+order\b|\border\s+confirmed\b|\border\s+details\b|\border\s+breakdown\b",
            low,
        )
    )
    if not is_order:
        return []

    ref: str | None = None
    m_nl_ref = re.search(
        r"\bOrder\s+ID\s*\r?\n\s*:\s*\r?\n\s*([A-Za-z0-9-]+)",
        combined,
        re.IGNORECASE,
    )
    if m_nl_ref:
        ref = m_nl_ref.group(1).strip()
    else:
        for pat in (
            r"\bNew\s+Order\s*#\s*" + _DIGIT_REF_TOKEN + r"\b",
            r"\bOrder\s+ID\s*:?\s*" + _DIGIT_REF_TOKEN + r"\b",
            r"\border\s+" + _DIGIT_REF_TOKEN + r"\b",
        ):
            m_ref = re.search(pat, combined, re.IGNORECASE)
            if m_ref:
                ref = m_ref.group(1)
                break

    amount: int | None = None
    amount_rank: int | None = None

    # 8a: Stated monthly total incl. GST
    m_total_incl = re.search(
        r"(?:total\s+rent\s*:?\s*(?:rs\.?|₹)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)\s*/mo\b|total\s*\(incl\.\s*gst\)\s*(?:rs\.?|₹)?\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)\s*/month\b|(?:rs\.?|₹)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)\s*per\s+month\s*\(incl\.\s*gst\))",
        combined,
        re.IGNORECASE,
    )
    if m_total_incl:
        raw_val = m_total_incl.group(1) or m_total_incl.group(2) or m_total_incl.group(3)
        amount = _paise(raw_val)
        amount_rank = 4

    # 8r: Rentickle's real order mail: "Payment Plan Monthly" and "Subtotal (Rent And Buy Subtotal) ₹982.00" (qty already
    # included). Its "Total GST ₹0.00" is the free first month; every later month is billed with 18 % GST
    # (2 × ₹491 → ₹1,158.76 ≈ the ₹1,159 NACH mandate; ₹558 → ₹658.44 due reminder). Computed, so lowest rank: a mandate
    # or reminder amount still wins.
    if amount is None and re.search(r"payment\s+plan\s*monthly", combined, re.IGNORECASE):
        m_sub = re.search(
            r"subtotal\s*\(\s*rent\s+and\s+buy\s+subtotal\s*\)\s*(?:₹|rs\.?)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)",
            combined,
            re.IGNORECASE,
        )
        if m_sub and _paise(m_sub.group(1)) > 0:
            amount = int(round(_paise(m_sub.group(1)) * 1.18))
            amount_rank = 1

    # 8c: Line-item table with Qty and per-item monthly rent + GST @18% / GST 18%
    if amount is None and re.search(r"\bgst\s*@?\s*18\s*%", combined, re.IGNORECASE):
        line_items: list[tuple[int, int]] = []
        for m_pipe in re.finditer(
            r"\b(\d+)\s+Months?\s*\|\s*(\d+)\s*\|\s*(?:Rs\.?|₹)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)",
            combined,
            re.IGNORECASE,
        ):
            line_items.append((int(m_pipe.group(2)), _paise(m_pipe.group(3))))
        if not line_items:
            for m_sp in re.finditer(
                r"\b(\d+)\s+Months?(?:\s{2,}|\t+)(\d+)(?:\s{2,}|\t+)(?:Rs\.?|₹)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)",
                combined,
                re.IGNORECASE,
            ):
                line_items.append((int(m_sp.group(2)), _paise(m_sp.group(3))))
        if not line_items:
            m_qty_rent = re.findall(
                r"\b(?:qty|quantity)\s*:?\s*(\d+)\b[^\n]{0,80}?(?:rs\.?|₹)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)",
                combined,
                re.IGNORECASE,
            )
            for q_s, r_s in m_qty_rent:
                line_items.append((int(q_s), _paise(r_s)))
        if line_items:
            sub_paise = sum(qty * rent_p for qty, rent_p in line_items)
            m_gst_amt = re.search(
                r"\bgst\b[^\n:]*:\s*(?:rs\.?|₹)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)",
                combined,
                re.IGNORECASE,
            )
            if m_gst_amt:
                amount = sub_paise + _paise(m_gst_amt.group(1))
            else:
                amount = int(round(sub_paise * 1.18))
            amount_rank = 1

    # 8b / existing synthetic order fallback
    if amount is None:
        for pat in (
            r"(?:₹|rs\.?)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)\s*(?:per\s+month|/mo)\b([^\n]*)",
            r"total\s+rent\s*:\s*(?:rs\.?|₹)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)(?:\s*/mo)?([^\n]*)",
            r"\brent\s+(?:₹|rs\.?)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)\s*/mo\b([^\n]*)",
        ):
            m_m = re.search(pat, combined, re.IGNORECASE)
            if m_m:
                base_paise = _paise(m_m.group(1))
                tail = m_m.group(2) or ""
                if re.search(
                    r"\+\s*gst\b|\bplus\s+gst\b|\bexcl\.?\s*gst\b", tail, re.IGNORECASE
                ):
                    amount = int(round(base_paise * 1.18))
                else:
                    amount = base_paise
                amount_rank = 4
                break

    tenure_months: int | None = None
    m_sched = re.search(
        r"\btenure\s+rental\s+schedule\s*\(\s*(\d+)\s+months?\s*\)",
        combined,
        re.IGNORECASE,
    )
    if m_sched:
        tenure_months = int(m_sched.group(1))
    else:
        m_ten = re.search(r"\btenure\s+(\d+)\s+months?\b", combined, re.IGNORECASE)
        if m_ten:
            tenure_months = int(m_ten.group(1))
        else:
            m_months = re.search(r"\b(\d+)\s+Months?\b", combined)
            if m_months:
                tenure_months = int(m_months.group(1))

    deposit: int | None = None
    m_dep_before_months = re.search(
        r"\bRs\.?\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)\s*\r?\n\s*\d+\s+Months?\b",
        combined,
        re.IGNORECASE,
    )
    if m_dep_before_months:
        deposit = _paise(m_dep_before_months.group(1))
    else:
        deposit = _extract_amount_after(r"(?:refundable\s+)?deposit", combined)

    started_on: str | None = None
    m_start_lbl = re.search(r"\bRental\s+Start\s+Date\b", combined, re.IGNORECASE)
    if m_start_lbl:
        after_start = combined[m_start_lbl.end() : m_start_lbl.end() + 200]
        m_dmy = _DMY_SPACE_MONTH_RE.search(after_start)
        if m_dmy:
            started_on = _parse_date_str(m_dmy.group(0), msg_date)

    due_day: int | None = None
    m_day = re.search(
        r"\bon\s+the\s+(\d{1,2})(?:st|nd|rd|th)?\s+of\s+every\s+month\b",
        combined,
        re.IGNORECASE,
    )
    if m_day:
        d = int(m_day.group(1))
        if 1 <= d <= 31:
            due_day = d

    detail = f"{brand.title()} order {ref or ''} {_format_inr(amount)}/mo".strip()
    return [
        _make_signal(
            kind="order",
            item_kind="subscription",
            brand=brand,
            ref=ref,
            amount=amount,
            amount_rank=amount_rank,
            deposit=deposit,
            started_on=started_on,
            due_day=due_day,
            tenure_months=tenure_months,
            cadence="monthly",
            detail=detail,
        )
    ]


_PREPAID_EXPIRY_RE = re.compile(
    r"\b(?:plan|pack|validity|recharge)\b[^.]{0,60}?\b(?:expir\w*|ends?|ending|valid\s+(?:till|until|upto))"
    r"\s*(?:on|by)?\s*:?\s*([A-Za-z0-9,/\s-]{6,25})",
    re.IGNORECASE,
)


def _rule_prepaid_validity(
    sender: str, subject: str, text: str, attachment_text: str, msg_date: str | None
) -> list[dict[str, Any]]:
    """Parse a prepaid recharge reminder / plan-expiry notice from a telecom operator (R7)."""
    brand = _brand_from_sender(sender)
    if brand not in PREPAID_PLANS:
        return []
    combined = re.sub(r"\s+", " ", f"{subject}. {text}")
    due_on = None
    for m in _PREPAID_EXPIRY_RE.finditer(combined):
        due_on = _parse_date_str(m.group(1), msg_date)
        if due_on:
            break
    if not due_on:
        return []
    amount = _extract_amount_after(r"\brecharge\s+(?:now\s+)?(?:with|for|of)\b", combined)
    return [
        _make_signal(
            kind="validity",
            item_kind="utility",
            brand=brand,
            amount=amount,
            due_on=due_on,
            cadence="days",
            pay_method="upi",
            detail=f"{brand.title()} prepaid plan ends {due_on}",
        )
    ]


_PERIOD_IN_SUBJECT_RE = re.compile(
    r"\b20\d{2}-(?:0[1-9]|1[0-2])\b"
    r"|\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+20\d{2}\b",
    re.IGNORECASE,
)


def _invoice_brand(sender: str) -> str | None:
    """Known brand from the sender, else the sender's domain name (e.g. billing@vendor.com -> 'vendor')."""
    b = _brand_from_sender(sender)
    if b:
        return b
    raw = (sender or "").strip()
    m_ang = re.search(r"<([^>]+)>", raw)
    addr = (m_ang.group(1) if m_ang else raw).strip().lower()
    if "@" not in addr:
        return None
    labels = [x for x in addr.split("@", 1)[1].split(".") if x]
    generic = {"mail", "email", "billing", "invoice", "invoices", "notify", "notifications", "accounts", "in", "co"}
    core = [x for x in labels[:-1] if x not in generic]
    return core[-1] if core else None


def _rule_monthly_invoice(
    sender: str, subject: str, text: str, attachment_text: str, msg_date: str | None
) -> list[dict[str, Any]]:
    """Parse a monthly subscription invoice email (subject names the billing month) with no debit alert (R7)."""
    subj = subject or ""
    if not re.search(r"\binvoice\b", subj, re.IGNORECASE) or not _PERIOD_IN_SUBJECT_RE.search(subj):
        return []
    brand = _invoice_brand(sender)
    if not brand:
        return []
    combined = re.sub(r"\s+", " ", f"{subj} {text} {attachment_text}")
    amount = _extract_amount_after(r"\b(?:total|amount\s+due|amount\s+payable|amount)\b", combined)
    due_on = _parse_date_str((msg_date or "")[:10], msg_date)
    paid = bool(re.search(r"\b(?:paid|charged|payment\s+(?:received|successful))\b", combined, re.IGNORECASE))
    return [
        _make_signal(
            kind="invoice",
            item_kind="subscription",
            brand=brand,
            ref=f"invoice:{brand}",
            amount=amount,
            due_on=due_on,
            cadence="monthly",
            warning=None,
            detail=f"{brand.title()} monthly invoice{' (paid)' if paid else ''} {_format_inr(amount)}".strip(),
        )
    ]


RULES: tuple[Any, ...] = (
    _rule_card_statement,
    _rule_card_due_reminder,
    _rule_nach_form_rejected,
    _rule_nach_mandate,
    _rule_tata_play_invoice,
    _rule_tata_play_annexure,
    _rule_ecs_due_reminder,
    _rule_plan_change,
    _rule_subscription_renewed,
    _rule_renewal_reminder,
    _rule_autopay_removed,
    _rule_cancelled,
    _rule_subscription_started,
    _rule_rental_order,
    _rule_prepaid_validity,
    _rule_monthly_invoice,
)


def parse(msg: dict[str, Any], attachment_text: str = "") -> list[dict[str, Any]]:
    """Parse an email message dict (and optional attachment text) into signal dicts."""
    if not isinstance(msg, dict):
        return []
    sender = str(msg.get("sender") or "")
    subject = str(msg.get("subject") or "")
    text = str(msg.get("text") or "")
    msg_date = msg.get("date")
    att = str(attachment_text or "")

    if _is_ignored_generic_noise(sender, subject):
        return []

    for rule in RULES:
        try:
            produced = rule(sender, subject, text, att, msg_date)
        except ValueError:
            continue
        if produced:
            return produced
    return []
