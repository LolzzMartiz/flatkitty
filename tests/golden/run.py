"""Golden eval for the email -> record pipeline (T-0549). Synthetic samples only, never real mail.

    make eval                 per-field precision/recall + scenario results; exit 1 on a regression vs baseline.json
    make eval-baseline        accept the current numbers as the new baseline (after adding cases or a real fix)

Single cases (`"type": "email"`, the default) run one email through extract.extract() and money.personal_only() and
compare the normalised record with `expect`. Core fields (outcome, effect, direction, amount) are always scored;
a missing core key means "expected absent". Optional fields (merchant, method, kind, date, currency, payee_key,
mandate_ref) are scored only when the case states them.

Scenario cases (`"type": "scenario"`) run a sequence of emails through sync.ingest() into a fresh database (and
optional split actions), then check the ledger: counted expenses, statuses, review notes, per-person shares and,
optionally, the transaction lifecycle (app/lifecycle.py: charged, refunded, pending, net, state).

Precision = right / (right + wrong-or-spurious predictions); recall = right / (right + wrong-or-missed expectations).
"""
import argparse
import json
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path

os.environ.setdefault("FLATSPLIT_MODE", "single")
os.environ.setdefault("FLATSPLIT_PUBLIC", "0")
os.environ.setdefault("FLATSPLIT_LLM_PROVIDER", "off")
os.environ.setdefault("FLATSPLIT_CA_SOURCE", "env")

HERE = Path(__file__).resolve().parent
CASES = HERE / "cases"
BASELINE = HERE / "baseline.json"
CORE = ("outcome", "effect", "direction", "amount")
OPTIONAL = ("merchant", "method", "kind", "date", "currency", "payee_key", "mandate_ref")
FIELDS = CORE + OPTIONAL
EPS = 1e-9


def load_cases():
    out = []
    for f in sorted(CASES.glob("*.json")):
        for c in json.loads(f.read_text(encoding="utf-8")):
            c.setdefault("type", "email")
            c["_file"] = f.name
            out.append(c)
    ids = [c["id"] for c in out]
    dup = {i for i in ids if ids.count(i) > 1}
    if dup:
        raise SystemExit(f"duplicate case ids: {sorted(dup)}")
    return out


def to_msg(m, n=0):
    at = datetime.fromisoformat(m.get("date", "2026-11-13T10:00+05:30"))
    return {"id": m.get("msg_id", f"golden-{n}"), "sender": m["sender"], "subject": m.get("subject", ""),
            "html": m.get("html", ""), "text": m.get("text", ""), "internal_ms": int(at.timestamp() * 1000),
            "labels": m.get("labels", []), "attachments": []}


def _effect(rec, m):
    """What the record does to money, from the explicit `effect` if the parser gives one, else from its wording."""
    if m is not None and m.get("effect"):
        return m["effect"]
    if rec.get("effect"):
        return rec["effect"]
    if "skip" not in rec:
        return "spend"
    words = (rec.get("skip", "") + " " + ((m or {}).get("hint") or "") + " " + ((m or {}).get("summary") or "")).lower()
    for frag, eff in (("revers", "reversal"), ("refund", "refund"), ("cashback", "income"), ("card bill", "card_bill"),
                      ("did not go through", "failed"), ("failed", "failed"), ("declined", "failed"),
                      ("wallet top-up", "transfer"), ("self wallet", "transfer"), ("own account", "transfer"),
                      ("investment", "investment"), ("atm", "cash")):
        if frag in words:
            return eff
    if m is None:
        return "ignore"
    return "income" if m.get("direction") == "in" else "transfer"


def _payee_key(brain, direction, merchant, payee):
    if hasattr(brain, "payee_key"):
        return brain.payee_key(direction, merchant, payee)
    return brain.mkey(direction, merchant)


def normalise(rec, brain):
    m = rec.get("money") if "skip" in rec else None
    if "skip" in rec and (not m or m.get("cancel_only")):
        return {"outcome": "skip", "effect": _effect(rec, m), "direction": None, "amount": None}
    src = m if m else rec
    direction = m["direction"] if m else "out"
    p = {"outcome": "money" if m else "spend", "effect": _effect(rec, m), "direction": direction,
         "amount": src.get("total"), "merchant": src.get("merchant"), "method": src.get("payment_method") or None,
         "kind": None if m else rec.get("kind"), "date": (src.get("occurred_at") or "")[:10] or None,
         "currency": src.get("currency") or "INR", "mandate_ref": src.get("mandate_ref"),
         "payee_key": _payee_key(brain, direction, src.get("merchant") or "", src.get("payee"))}
    return p


def _norm(field, v, brain):
    if v is None or v == "":
        return None
    if field == "amount":
        return int(v)
    if field == "merchant":
        return brain.key_for(str(v))
    return str(v).strip().lower()


def run_email(case, con, extract, money, brain):
    rec = extract.extract(to_msg(case["msg"]))
    if "skip" not in rec or rec.get("money"):
        rec = money.personal_only(con, rec) or rec
    return normalise(rec, brain)


def _db(tmp):
    from app import config, db
    config.DB_PATH = Path(tmp) / "golden.db"
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(config.DB_PATH) + suffix)
        if p.exists():
            p.unlink()
    db.init()
    return db


def run_scenario(case, tmp):
    """Returns a list of failed checks (empty = pass)."""
    from app import ledger, sync
    db = _db(tmp)
    fails = []
    with db.tx() as con:
        setup = case.get("setup", {})
        if setup.get("self_names"):
            con.execute("INSERT OR REPLACE INTO settings VALUES('self_names', ?)", (setup["self_names"],))
        for name in setup.get("people", []):
            con.execute("INSERT INTO people(name, is_owner, color) VALUES(?,0,'#888')", (name,))
    pid = lambda con, n: con.execute("SELECT id FROM people WHERE name=?", (n,)).fetchone()[0]
    stats = {"created": 0, "ignored": 0, "amount": 0}
    sent = []  # every mail fed so far, for the rescan / reprocess steps

    def snap(con):
        from app import money
        return (sum(d["amount"] for d in money.lines(con) if d["direction"] == "out" and d["counted"]),
                sum(d["amount"] for d in money.lines(con) if d["direction"] == "in" and d["counted"]),
                sum(r[0] for r in con.execute(f"SELECT COALESCE(SUM(total),0) FROM expenses e WHERE {ledger.COUNTED}")))

    def refeed(msgs):
        for m in msgs:
            with db.tx() as c2:
                sync.ingest(c2, m, m["id"], "golden@example.test", None, None, stats, lambda *a: None)

    for i, step in enumerate(case["steps"]):
        if "rescan" in step or "reprocess" in step:
            # {"rescan": 1}: the same mails through sync again as a reread run does (mails already logged are skipped);
            # {"reprocess": 1}: forget the month, then feed every mail again. Totals must not move across either.
            with db.tx() as con:
                before = snap(con)
                if "reprocess" in step:
                    sync.forget_range(con, "2000-01-01", "2999-12-31")
                done = {r[0] for r in con.execute("SELECT msg_id FROM emails")} | \
                       {r[0] for r in con.execute("SELECT msg_id FROM txns WHERE msg_id IS NOT NULL")}
                if "rescan" in step:
                    done = {r[0] for r in con.execute("SELECT msg_id FROM emails WHERE status NOT IN ('error','ignored')")} | \
                           {r[0] for r in con.execute("SELECT msg_id FROM txns WHERE msg_id IS NOT NULL")}
            refeed([m for m in sent if m["id"] not in done])
            with db.tx() as con:
                after = snap(con)
            if after != before:
                fails.append(f"step {i}: totals moved across a {'rescan' if 'rescan' in step else 'reprocess'} {before} -> {after}")
            continue
        with db.tx() as con:
            if "email" in step:
                msg = to_msg(step["email"], i)
                if step["email"].get("message_id"):
                    msg["message_id"] = step["email"]["message_id"]
                sent.append(msg)
                sync.ingest(con, msg, msg["id"], "golden@example.test", None, None, stats, lambda *a: None)
            elif "split" in step:  # {"merchant": "...", "people": ["Owner", "Rahul"]}: equal split of every cart
                s = step["split"]
                e = con.execute("SELECT id FROM expenses WHERE merchant=? AND status NOT IN ('linked','ignored')"
                                " ORDER BY id DESC LIMIT 1", (s["merchant"],)).fetchone()
                if not e:
                    fails.append(f"step {i}: no expense {s['merchant']} to split")
                    continue
                people = [pid(con, n) for n in s["people"]]
                for part in con.execute("SELECT id FROM parts WHERE expense_id=?", (e[0],)).fetchall():
                    ledger.allocate(con, part[0], {"mode": "equal", "people": people})
    exp = case["expect"]
    with db.tx() as con:
        counted = con.execute(f"SELECT * FROM expenses e WHERE {ledger.COUNTED} ORDER BY id").fetchall()
        if "counted_total" in exp:
            got = sum(r["total"] for r in counted)
            if got != exp["counted_total"]:
                fails.append(f"counted_total {got} != {exp['counted_total']}")
        if "counted" in exp:
            got = sorted((r["merchant"], r["total"]) for r in counted)
            want = sorted((m, t) for m, t in exp["counted"])
            if got != want:
                fails.append(f"counted {got} != {want}")
        if "review" in exp:
            got = sum(1 for r in counted if r["status"] == "review")
            if got != exp["review"]:
                fails.append(f"review {got} != {exp['review']}")
        if "linked" in exp:
            got = con.execute("SELECT COUNT(*) FROM expenses WHERE status='linked'").fetchone()[0]
            if got != exp["linked"]:
                fails.append(f"linked {got} != {exp['linked']}")
        if "shares" in exp:  # per person, over counted expenses
            for name, want in exp["shares"].items():
                got = con.execute(f"SELECT COALESCE(SUM(a.amount),0) FROM allocations a JOIN parts pt ON pt.id=a.part_id"
                                  f" JOIN expenses e ON e.id=pt.expense_id JOIN people p ON p.id=a.person_id"
                                  f" WHERE {ledger.COUNTED} AND p.name=?", (name,)).fetchone()[0]
                if got != want:
                    fails.append(f"share {name} {got} != {want}")
        if "txn_total" in exp:  # personal-tracker rows of any kind: a wallet top-up must leave exactly one
            got = con.execute("SELECT COUNT(*) FROM txns").fetchone()[0]
            if got != exp["txn_total"]:
                fails.append(f"txn_total {got} != {exp['txn_total']}")
        if "spend_total" in exp:  # personal-tracker money out that counts (a card alert tied to its order mail counts once)
            from app import money
            got = sum(d["amount"] for d in money.lines(con) if d["direction"] == "out" and d["counted"])
            if got != exp["spend_total"]:
                fails.append(f"spend_total {got} != {exp['spend_total']}")
        if "income_total" in exp:  # personal-tracker money in that counts as income
            from app import money
            got = sum(d["amount"] for d in money.lines(con) if d["direction"] == "in" and d["counted"])
            if got != exp["income_total"]:
                fails.append(f"income_total {got} != {exp['income_total']}")
        if "lifecycle" in exp:  # app/lifecycle.py numbers of the (first) lifecycle holding a counted expense
            ids = [r["id"] for r in counted] or [0]
            lc = con.execute(f"SELECT * FROM lifecycles WHERE state!='merged' AND expense_id IN ({','.join('?' * len(ids))})"
                             " ORDER BY id LIMIT 1", ids).fetchone()
            for k, want in exp["lifecycle"].items():
                got = lc[k] if lc is not None else None
                if got != want:
                    fails.append(f"lifecycle.{k} {got!r} != {want!r}")
        if "txn" in exp:  # {"payee_key": ..., "mandate_ref": ..., "payee": ...} on the newest out txn
            t = con.execute("SELECT * FROM txns WHERE direction='out' ORDER BY id DESC LIMIT 1").fetchone()
            for k, want in exp["txn"].items():
                got = (t[k] if t is not None and k in t.keys() else None)
                if got != want:
                    fails.append(f"txn.{k} {got!r} != {want!r}")
    return fails


def run_scenario_modes(case, tmp):
    """Every scenario three ways, permanently: as written; with a rescan after every mail plus a reprocess at the end
    (variant B); and as written + rescan/reprocess twice at the end (variant A). Totals must not move versus as written.
    Returns the as-written failures plus one entry per mode that differs from them."""
    import copy
    base = run_scenario(case, tmp)
    a = copy.deepcopy(case)
    a["steps"] = list(case["steps"]) + [{"rescan": 1}, {"reprocess": 1}, {"rescan": 1}, {"reprocess": 1}]
    b = copy.deepcopy(case)
    st = []
    for step in case["steps"]:
        st.append(step)
        if "email" in step:
            st.append({"rescan": 1})
    b["steps"] = st + [{"reprocess": 1}]
    out = list(base)
    for name, c in (("+rescan/reprocess", a), ("rescan-each+reprocess", b)):
        try:
            got = run_scenario(c, tmp)
        except Exception as e:
            got = [f"CRASH {type(e).__name__}: {e}"]
        out += [f"[{name}] {f}" for f in got if f not in base]
    return out


def evaluate(verbose=False):
    from app import brain, extract, money
    cases = load_cases()
    counts = {f: {"tp": 0, "fp": 0, "fn": 0, "n": 0} for f in FIELDS}
    passing, failing, scen = [], [], {}
    xfail = {}  # known parser gaps (case has "xfail": "<why>"): run, reported, never scored, never gate
    with tempfile.TemporaryDirectory(prefix="fs_golden_") as tmp:
        db = _db(tmp)
        with db.tx() as con:
            con.execute("INSERT OR REPLACE INTO settings VALUES('self_names', 'Arjun Mehta')")
        for c in cases:
            if c["type"] == "scenario":
                fails = run_scenario_modes(c, tmp)
                scen[c["id"]] = fails
                (passing if not fails else failing).append(c["id"])
                if fails and verbose:
                    print(f"  FAIL {c['id']}: {'; '.join(fails)}")
                continue
        db = _db(tmp)
        with db.tx() as con:
            con.execute("INSERT OR REPLACE INTO settings VALUES('self_names', 'Arjun Mehta')")
            for c in cases:
                if c["type"] != "email":
                    continue
                try:
                    pred = run_email(c, con, extract, money, brain)
                except Exception as e:  # a crash is a miss on every field
                    pred = {"outcome": f"error:{type(e).__name__}"}
                exp = c["expect"]
                if c.get("xfail"):
                    got = [f for f in FIELDS if (f in CORE or f in exp) and _norm(f, exp.get(f), brain) != _norm(f, pred.get(f), brain)]
                    xfail[c["id"]] = bool(got)  # True = still failing as documented; False = XPASS, drop the marker
                    continue
                bad = []
                for f in FIELDS:
                    if f not in CORE and f not in exp:
                        continue
                    e_v, p_v = _norm(f, exp.get(f), brain), _norm(f, pred.get(f), brain)
                    k = counts[f]
                    k["n"] += 1
                    if e_v is None and p_v is None:
                        continue
                    if e_v == p_v:
                        k["tp"] += 1
                        continue
                    bad.append(f"{f}: want {e_v!r} got {p_v!r}")
                    if p_v is not None:
                        k["fp"] += 1
                    if e_v is not None:
                        k["fn"] += 1
                (passing if not bad else failing).append(c["id"])
                if bad and verbose:
                    print(f"  FAIL {c['id']}: {'; '.join(bad)}")
    fields = {}
    for f, k in counts.items():
        pr = k["tp"] / (k["tp"] + k["fp"]) if k["tp"] + k["fp"] else 1.0
        rc = k["tp"] / (k["tp"] + k["fn"]) if k["tp"] + k["fn"] else 1.0
        fields[f] = {"precision": round(pr, 4), "recall": round(rc, 4), "n": k["n"]}
    n_email = sum(1 for c in cases if c["type"] == "email" and not c.get("xfail"))
    return {"cases": n_email, "xfail": xfail, "scenarios": len(scen), "fields": fields,
            "scenarios_passed": sorted(i for i, f in scen.items() if not f), "passing": sorted(passing),
            "exact": round(sum(1 for c in cases if c["type"] == "email" and c["id"] in passing and not c.get("xfail")) / max(n_email, 1), 4)}


def regressions(cur, base):
    out = []
    for f, b in base.get("fields", {}).items():
        c = cur["fields"].get(f)
        if not c:
            continue
        for m in ("precision", "recall"):
            if c[m] + EPS < b[m]:
                out.append(f"{f}.{m} {c[m]:.4f} < baseline {b[m]:.4f}")
    lost = sorted(set(base.get("passing", [])) - set(cur["passing"]))
    if lost:
        out.append(f"cases that passed in the baseline now fail: {', '.join(lost)}")
    return out


def report(r):
    print(f"golden eval: {r['cases']} emails, {r['scenarios']} scenarios")
    print(f"{'field':<12} {'precision':>9} {'recall':>7} {'n':>4}")
    for f, v in r["fields"].items():
        print(f"{f:<12} {v['precision']:>9.3f} {v['recall']:>7.3f} {v['n']:>4}")
    if r.get("xfail"):
        xp = sorted(i for i, still in r["xfail"].items() if not still)
        print("!" * 60)
        print(f"!!! XFAIL: {len(r['xfail'])} case(s) are excluded from scoring and from the gate: {', '.join(sorted(r['xfail']))}")
        print("!" * 60)
        print(f"known gaps (xfail, unscored): {sum(r['xfail'].values())} still failing of {len(r['xfail'])}"
              + (f"; XPASS (fixed, remove xfail): {', '.join(xp)}" if xp else ""))
    print(f"exact-match emails: {r['exact']:.3f}   scenarios passed: {len(r['scenarios_passed'])}/{r['scenarios']}")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--update-baseline", action="store_true")
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    r = evaluate(a.verbose)
    if a.json:
        print(json.dumps({k: r[k] for k in ("cases", "scenarios", "fields", "exact", "scenarios_passed")}))
    else:
        report(r)
    if a.update_baseline:
        BASELINE.write_text(json.dumps(r, indent=1, sort_keys=True) + "\n")
        print(f"baseline written: {BASELINE}")
        return 0
    if not BASELINE.exists():
        print("no baseline yet: run `make eval-baseline`")
        return 1
    reg = regressions(r, json.loads(BASELINE.read_text(encoding="utf-8")))
    for x in reg:
        print("REGRESSION:", x)
    return 1 if reg else 0


if __name__ == "__main__":
    sys.exit(main())
