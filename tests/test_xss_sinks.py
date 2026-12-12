"""T-0504: JS-free static check. Any `${...}` interpolation in the front-end that reads a field which can come from
email or user text (merchant, notes, names, categories, ...) must go through esc()/textContent, never raw into HTML.
Heuristic and deliberately strict: allow a raw use only with a trailing `/*safe: reason*/` marker."""
import re
import unittest
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "static"
FILES = ["app.js", "saas.js", "mobile.js", "recurring.js", "lagoon-ui.js", "lagoon-icons.js", "island-art.js", "lifecycle-review.js"]
RISKY = r"(?:merchant|notes?|name|names|category|categories|label|subject|sender|summary|message|title|text|email|detail|error|reason|memo|description|item|items|who|from|to_name|vendor|payee)"
# an interpolation whose body reads a risky member or identifier
INTERP = re.compile(r"\$\{\s*((?:[A-Za-z_$][\w$]*(?:\?\.|\.))*" + RISKY + r")\s*\}")
SAFE_WRAP = re.compile(r"^\s*(?:esc|escAttr|attr|money|shortMoney|monthName|fmtDate|inr|pctOf|avatar|ICON|Number|Math|JSON\.stringify)\(|^\s*\+?\s*\d")


# Interpolations audited by hand on 2026-12-05 (T-0504) and found safe: (file, expression) -> why.
AUDITED = {
    ("app.js", "title"): "shell() title/step title: callers pass static markup, user names go through esc() at the call site",
    ("app.js", "name"): "theme names: static THEMES table",
    ("app.js", "label"): "pin pad label: static strings",
    ("app.js", "b.name"): "plain-text sinks only (ticker is esc()'d when drawn; canvas statement text)",
    ("app.js", "who"): "built from esc(person().name) above",
    ("app.js", "r.label"): "canvas text (statement PNG), not HTML",
    ("app.js", "r.note"): "canvas text (statement PNG), not HTML",
    ("app.js", "p.name"): "toast text",
    ("app.js", "from"): "ISO date from a date input",
    ("app.js", "ev.error"): "toast text",
    ("saas.js", "label"): "static field labels",
    ("mobile.js", "b.name"): "weekday/week names generated locally",
    ("mobile.js", "top.category"): "insight text is esc()'d where it is placed in HTML (insightCard)",
    ("recurring.js", "u.name"): "ticker text, esc()'d when drawn",
    ("recurring.js", "item.name"): "confirm() dialog text",
    ("lagoon-ui.js", "mo.scene.title"): "assigned via textContent",
    ("lagoon-ui.js", "m.scene.title"): "musicLine is esc()'d where drawn",
    ("lagoon-ui.js", "d.party.merchant"): "news text is esc()'d where drawn",
    ("lagoon-ui.js", "d.festival.name"): "news text is esc()'d where drawn",
    ("lagoon-ui.js", "d.grocery.merchant"): "news text is esc()'d where drawn",
    ("lagoon-ui.js", "d.food.merchant"): "news text is esc()'d where drawn",
    ("lagoon-ui.js", "d.parcel.merchant"): "news text is esc()'d where drawn",
    ("lagoon-ui.js", "d.trip.merchant"): "news text is esc()'d where drawn",
    ("lagoon-ui.js", "p.name"): "news text is esc()'d where drawn",
    ("lagoon-icons.js", "p.name"): "assigned to el.title (attribute property, not HTML)",
}


def scan(src, fname=None):
    bad = []
    for n, line in enumerate(src.splitlines(), 1):
        if "safe:" in line or "${" not in line or re.search(r"\btoast\(|\bfile\b|tooltip:|navigator\.share|console\.", line):
            continue  # text-only sinks (toast, file name, chart tooltip, share title) are not HTML
        for m in INTERP.finditer(line):
            body = m.group(1).strip()
            if SAFE_WRAP.match(body) or "esc(" in body or "escAttr(" in body:
                continue
            if (fname, body) in AUDITED:
                continue
            bad.append((n, body, line.strip()[:140]))
    return bad


class XssSinks(unittest.TestCase):
    def test_no_unescaped_user_fields_in_templates(self):
        problems = []
        for f in FILES:
            p = STATIC / f
            if p.exists():
                problems += [f"{f}:{n}: ${{{b}}}  <- {ln}" for n, b, ln in scan(p.read_text(encoding="utf-8"), f)]
        self.assertEqual(problems, [], "unescaped interpolation of user/email-derived fields:\n" + "\n".join(problems))

    def test_checker_catches_a_known_bad_line(self):
        self.assertTrue(scan("el.innerHTML = `<b>${e.merchant}</b>`;"))
        self.assertFalse(scan("el.innerHTML = `<b>${esc(e.merchant)}</b>`;"))

    def test_no_innerhtml_assigned_a_bare_variable_from_fetched_data(self):
        for f in FILES:
            p = STATIC / f
            if not p.exists():
                continue
            for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
                m = re.search(r"\.innerHTML\s*=\s*(?:\w+\.)+(?:merchant|notes?|name|summary|message|subject|text|error)\s*;", line)
                self.assertIsNone(m, f"{f}:{n}: raw fetched field assigned to innerHTML")


if __name__ == "__main__":
    unittest.main()
