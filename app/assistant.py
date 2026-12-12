"""Chat box on the dashboard: one sentence (typed or spoken) -> a proposed action or a direct answer.

The model only classifies and pulls fields out of the sentence. Names, amounts and dates are checked here,
and nothing is written until the owner taps "Add it" in the UI (which calls the normal expense/payment APIs).
Balances are computed from the ledger, never by the model.
"""
import difflib
import re
from datetime import date, datetime, timedelta
from typing import List, Literal

from pydantic import BaseModel

from . import ai, config, ledger

CATEGORIES = ["Food", "Groceries", "Utilities", "Rent & Home", "Shopping", "Transport", "Other"]
SELF_WORDS = {"", "i", "me", "myself", "my", "mine", "we", "us"}
VAGUE = {"this", "that", "it", "these", "those", "something", "stuff", "things", "the flat", "flat"}


class Unavailable(Exception):
    pass


class Command(BaseModel):
    # Extract first, decide last (helps small local models).
    person: str           # who paid / who paid back / whose balance; "me" for the speaker
    amount: float         # rupees; 0 if none
    what: str             # what the money was for, short (e.g. "Vegetables", "Gas cylinder")
    category: Literal["Food", "Groceries", "Utilities", "Rent & Home", "Shopping", "Transport", "Other"]
    date: str             # YYYY-MM-DD, "" if not said
    split_with: List[str]  # names to split it between, ["everyone"] for all, [] to decide later
    action: Literal["add_expense", "record_payment", "balance", "unknown"]


def _system(people, owner, today):
    names = ", ".join(p["name"] for p in people)
    return f"""You turn one short message from {owner} into a command for a flat expense tracker.
{owner} is the one speaking ("I", "me" = {owner}). {owner} normally pays the flat's bills and the flatmates pay {owner} back.
People: {names}. Today is {today:%A %Y-%m-%d}. Amounts are in Indian rupees.

action:
- "add_expense": someone paid for something for the flat (groceries, gas, maid, rent, food...).
  person = who paid it ("me" if {owner} paid). what = the thing bought, 1-4 words, Title Case.
- "record_payment": a flatmate paid {owner} back / sent / gave / transferred money to {owner}. person = that flatmate.
- "balance": a question about who owes what. person = the person asked about, "" for everyone.
- "unknown": anything else.
date: YYYY-MM-DD; resolve "yesterday", "on Monday" etc. from today; "" if no day is mentioned.
split_with: only if the message says how to split ("split with everyone" -> ["everyone"], "between Ravi and me" -> ["Ravi", "me"]); else [].
Copy the amount exactly as said; do not calculate.

Examples:
"Ravi paid 500 for vegetables" -> add_expense, person "Ravi", amount 500, what "Vegetables", category Groceries, split_with []
"I paid 1200 for the gas cylinder yesterday, split with everyone" -> add_expense, person "me", amount 1200, what "Gas Cylinder", category Utilities, split_with ["everyone"]
"Kabir gave me 2000" -> record_payment, person "Kabir", amount 2000, what ""
"Dev sent 1500 on UPI for October" -> record_payment, person "Dev", amount 1500, what "UPI for October"
"how much does Dev owe?" -> balance, person "Dev"
"who owes me money" -> balance, person \"\""""


def _call_model(reader, system, text) -> Command:
    if reader["provider"] == "openai":
        from . import ai
        try:
            return ai.openai_chat(reader, system, text, Command, max_tokens=500)
        except (ai.LLMTimeout, ai.LLMDown, ai.LLMBreakerOpen) as e:
            raise Unavailable(str(e))
    if reader["provider"] == "ollama":
        import requests
        try:
            r = requests.post(f"{config.OLLAMA_URL}/api/chat", timeout=120, json={
                "model": reader["model"], "stream": False, "format": Command.model_json_schema(), "keep_alive": config.OLLAMA_KEEP_ALIVE,
                "options": {"temperature": 0, "num_ctx": config.OLLAMA_NUM_CTX},
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": text}]})
            r.raise_for_status()
        except requests.RequestException as e:
            raise Unavailable(f"Couldn't reach the local AI: {e}")
        return Command.model_validate_json(r.json()["message"]["content"])
    import anthropic
    resp = anthropic.Anthropic(api_key=reader["key"], max_retries=2).messages.parse(
        model=config.ANTHROPIC_MODEL, max_tokens=500, system=system, output_format=Command,
        messages=[{"role": "user", "content": text}])
    if resp.parsed_output is None:
        raise Unavailable("Claude returned no answer")
    return resp.parsed_output


def _match(name, people):
    """Person dict for a spoken name, tolerant of speech-to-text spellings (Mithu, Mittu, Sammy)."""
    n = re.sub(r"[^a-z]", "", (name or "").lower())
    owner = next(p for p in people if p["is_owner"])
    if n in SELF_WORDS:
        return owner
    by = {p["name"].lower(): p for p in people}
    if n in by:
        return by[n]
    pre = [p for k, p in by.items() if k.startswith(n) or n.startswith(k)]
    if len(pre) == 1:
        return pre[0]
    close = difflib.get_close_matches(n, list(by), n=1, cutoff=0.6)
    return by[close[0]] if close else None


def _numbers(text):
    """Every amount written in the message, in rupees. 2k -> 2000."""
    out = set()
    for num, k in re.findall(r"(\d[\d,]*(?:\.\d+)?)\s*(k\b|thousand)?", text, re.I):
        try:
            v = float(num.replace(",", ""))
        except ValueError:
            continue
        out.add(v * 1000 if k else v)
    return out


def _day(s, today):
    try:
        d = date.fromisoformat((s or "")[:10])
    except ValueError:
        return today
    return d if today - timedelta(days=366) <= d <= today else today


def inr(paise):
    """₹1,23,456 Indian grouping."""
    r = abs(paise) / 100
    whole, frac = divmod(round(r * 100), 100)
    s = str(whole)
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        head = ",".join(re.findall(r"\d{1,2}(?=(?:\d{2})*$)", head))
        s = f"{head},{tail}"
    return f"₹{s}" + (f".{frac:02d}" if frac else "")


def _balance_line(b):
    o = b["outstanding"]
    if o > 0:
        return f"{b['name']} owes you {inr(o)}"
    if o < 0:
        return f"You owe {b['name']} {inr(-o)}"
    return f"{b['name']} is settled"


def ask(con, text):
    people = ledger.people(con)
    owner = next(p for p in people if p["is_owner"])
    try:
        reader = ai.resolve(con)
    except RuntimeError as e:
        raise Unavailable(str(e))
    if not reader:
        raise Unavailable("Switch on the local AI in Setup → step 4 to use the chat.")
    cmd = _call_model(reader, _system(people, owner["name"], date.today()), text)
    today = date.today()

    if cmd.action == "balance":
        bal = [b for b in ledger.balances(con).values() if not b["is_owner"]]
        who = _match(cmd.person, people) if cmd.person.strip() else None
        if who and not who["is_owner"]:
            return {"kind": "answer", "reply": _balance_line(next(b for b in bal if b["id"] == who["id"])) + "."}
        return {"kind": "answer", "reply": "\n".join(_balance_line(b) for b in bal)}

    if cmd.action not in ("add_expense", "record_payment") or cmd.amount <= 0:
        return {"kind": "unknown", "reply": "I can add a spend (\"Ravi paid 500 for vegetables\"), record money you got back "
                                            "(\"Kabir gave me 2000\") or tell you who owes what."}
    who = _match(cmd.person, people)
    check = not any(abs(v - cmd.amount) < 0.01 for v in _numbers(text))
    day = _day(cmd.date, today).isoformat()

    if cmd.action == "record_payment":
        if not who or who["is_owner"]:
            return {"kind": "unknown", "reply": "Who paid you back? Say it with their name, like \"Dev gave me 1500\"."}
        return {"kind": "proposal", "reply": f"{who['name']} paid you {inr(round(cmd.amount * 100))}. Record it?",
                "proposal": {"action": "record_payment", "person_id": who["id"], "amount": cmd.amount, "date": day,
                             "note": cmd.what.strip()[:80], "check": check}}

    payer = who or owner
    split = []
    for n in cmd.split_with:
        if n.strip().lower() in ("everyone", "all", "everybody", "all of us"):
            split = [p["id"] for p in people]
            break
        m = _match(n, people)
        if m and m["id"] not in split:
            split.append(m["id"])
    what = cmd.what.strip()[:60]
    if what.lower() in VAGUE:
        what = ""  # "paid 500 for this": the UI asks what it was
    cat = "Other" if not what else cmd.category if cmd.category != "Other" else config.category_for(what)
    paid = "You paid" if payer["is_owner"] else f"{payer['name']} paid"
    return {"kind": "proposal",
            "reply": f"{paid} {inr(round(cmd.amount * 100))}" + (f" for {what}." if what else ". What was it for?")
                     + ("" if split else " I'll leave the split for you to do."),
            "proposal": {"action": "add_expense", "amount": cmd.amount, "what": what, "category": cat, "date": day,
                         "paid_by": payer["id"], "split_with": split, "check": check,
                         "unknown_person": bool(cmd.person.strip()) and who is None}}
