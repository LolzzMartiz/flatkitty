#!/usr/bin/env python3
"""Dummy mail relay + SMS gateway for staging. Stdlib only; SYNTHETIC data only (fake names, amounts, refs).

Plays the part of the Cloudflare email worker (deploy/cf-email-worker.js) and the Android SMS forwarder: it builds
realistic bank alerts / order mails / SBI UPI texts, signs them exactly as production does and POSTs them to a target.

  replay.py gen    --households 3 --n 50 --out DIR            write .eml/.sms.json fixtures + manifest.json
  replay.py send   --target http://127.0.0.1:18000 --config hh.json --n 50 --rate 5 [--duration 120] [--dup]
  replay.py sample --out ops/staging/fixtures/sample          regenerate the committed sample fixtures

hh.json: [{"name": "A", "token": "<inbound token>", "sms_token": "...", "sms_key": "<hex hmac key>"}, ...]
INBOUND_SECRET comes from the environment (never printed). Prints one line per request (status, latency) to stderr with
--verbose, and a summary (per status code, p50/p95/p99/max latency, throughput) to stdout. Importable: scenarios.py uses
gen_email(), gen_sms(), post_email(), post_sms() and run().
"""
import argparse
import hashlib
import hmac
import json
import os
import random
import secrets
import statistics
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

IST = timezone(timedelta(hours=5, minutes=30))

AUTH = {  # the relay's Authentication-Results for each sending domain (all pass)
    "hdfcbank.net": "mx.relay.test; dkim=pass header.d=hdfcbank.net header.s=sel; spf=pass smtp.mailfrom=alerts@hdfcbank.net; dmarc=pass header.from=hdfcbank.net",
    "sbicard.com": "mx.relay.test; dkim=pass header.d=sbicard.com header.s=sel; spf=pass smtp.mailfrom=onlinesbicard@sbicard.com; dmarc=pass header.from=sbicard.com",
    "zomato.com": "mx.relay.test; dkim=pass header.d=zomato.com header.s=s1; spf=pass smtp.mailfrom=noreply@zomato.com; dmarc=pass header.from=zomato.com",
    "dominos.co.in": "mx.relay.test; dkim=pass header.d=dominos.co.in header.s=s1; spf=pass smtp.mailfrom=do-not-reply@dominos.co.in; dmarc=pass header.from=dominos.co.in",
    "eatsure.com": "mx.relay.test; dkim=pass header.d=eatsure.com header.s=s1; spf=pass smtp.mailfrom=noreply@eatsure.com; dmarc=pass header.from=eatsure.com",
}

CARD_MERCHANTS = ["SWIGGY", "AMAZON PAY INDIA", "BLINKIT", "ZEPTO MARKETPLACE", "BIGBASKET", "MYNTRADESIGNSPRIVATEL",
                  "UBER INDIA SYSTEMS", "BOOKMYSHOW", "NETFLIX COM", "DMART AVENUE SUPERMARTS"]
PAYEES = ["Ravi Kumar", "Meera Iyer", "Arjun Nair", "Kiran Rao", "Sana Khan", "Dev Patel", "Test Person", "Omar Sheikh"]


def money_str(paise):
    return f"{paise // 100}.{paise % 100:02d}"


BASE = datetime.now(IST).replace(second=0, microsecond=0)  # fixed per process: a re-generated mail is byte-identical


def _stamp(i, h):
    return BASE - timedelta(minutes=37 * i + 5 + h)


def amount_paise(h, i):
    """Unique per (household, i): no two mails of one household share an amount, so dedup never merges them."""
    return 15000 + 173 * i + 13 * h + (i % 7) * 100 + 1


def gen_email(h, i, kind=None, tag=""):
    """One synthetic email for household index h, sequence number i. Returns dict(raw, auth, envelope, expect_paise, kind, id)."""
    rnd = random.Random(f"{h}-{i}-{tag}")
    kinds = ["hdfc_card", "sbi_card", "hdfc_upi", "zomato", "dominos", "eatsure"]
    kind = kind or kinds[i % len(kinds)]
    paise = amount_paise(h, i)
    when = _stamp(i, h)
    mid = f"<syn-{tag}{h}-{i}-{hashlib.md5(f'{h}{i}{tag}'.encode()).hexdigest()[:8]}@staging.invalid>"
    amt = f"{paise // 100:,}.{paise % 100:02d}"
    if kind == "hdfc_card":
        sender, dom = "HDFC Bank InstaAlerts <alerts@hdfcbank.net>", "hdfcbank.net"
        subj = "Alert : Update on your HDFC Bank Credit Card"
        body = (f"Dear Customer,\n\nRs. {amt} has been debited from your HDFC Bank Credit Card ending 1111 towards "
                f"{rnd.choice(CARD_MERCHANTS)} on {when:%d %b, %Y} at {when:%H:%M:%S}.\n\nIf you did not authorize this "
                f"transaction, please call us.\n\nWarm Regards,\nHDFC Bank\n")
    elif kind == "sbi_card":
        sender, dom = "SBI Card <onlinesbicard@sbicard.com>", "sbicard.com"
        subj = "Transaction Alert from SBI Card"
        body = (f"Rs.{amt} spent on your SBI Credit Card ending 4444 at {rnd.choice(CARD_MERCHANTS)} on "
                f"{when:%d/%m/%y}. Trxn. not done by you? Report at sbicard.com\n")
    elif kind == "hdfc_upi":
        sender, dom = "HDFC Bank InstaAlerts <alerts@hdfcbank.net>", "hdfcbank.net"
        subj = "You have done a UPI txn. Check details!"
        ref = f"5{h}{i:04d}{rnd.randrange(10**6, 10**7)}"
        body = (f"Dear Customer, Rs.{amt} is debited from your account ending 2222 towards VPA "
                f"{rnd.choice(PAYEES).split()[0].lower()}{h}@okbank ({rnd.choice(PAYEES).upper()}) on {when:%d-%m-%y}. "
                f"Your UPI transaction reference number is {ref}.\n")
    elif kind == "zomato":
        sender, dom = "Zomato <noreply@zomato.com>", "zomato.com"
        subj = "Your Zomato order from Meghana Foods"
        body = (f"Thanks for ordering from Meghana Foods. Item total ₹ {money_str(paise - 5250)} Delivery ₹ 30.00 "
                f"Taxes ₹ 22.50 Total paid ₹ {amt} Paid via UPI\n")
    elif kind == "dominos":
        sender, dom = "Domino's <do-not-reply@dominos.co.in>", "dominos.co.in"
        subj = "Order Confirmed - Domino's Pizza"
        body = f"Your order {90000000 + h * 100000 + i} is confirmed. Grand Total: Rs. {amt}. Estimated delivery 30 minutes.\n"
    else:  # eatsure
        sender, dom = "EatSure <noreply@eatsure.com>", "eatsure.com"
        subj = "Your EatSure order receipt"
        body = f"Order #ES{h}{i:06d}. Subtotal ₹ {money_str(paise - 2500)}. Total amount ₹ {amt}. Thank you for ordering.\n"
    raw = (f"From: {sender}\r\nTo: hh{h}@in.staging.invalid\r\nSubject: {subj}\r\nDate: {format_datetime(when)}\r\n"
           f"Message-ID: {mid}\r\nMIME-Version: 1.0\r\nContent-Type: text/plain; charset=\"utf-8\"\r\n"
           f"Content-Transfer-Encoding: 8bit\r\n\r\n{body}").replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8")
    envelope = sender.split("<")[-1].rstrip(">")
    return {"raw": raw, "auth": AUTH[dom], "envelope": envelope, "expect_paise": paise, "kind": kind, "id": mid}


def gen_order_and_alert(h, i, merchant="Zomato"):
    """An order mail plus the card alert for the same payment (the dedup case of commit 73cb911). Alert is sent 1 h
    BEFORE the order mail, as card alerts arrive first. Expect: one spend of `paise`, not two."""
    o = gen_email(h, i, "zomato", tag="ord")
    paise = o["expect_paise"]
    when = BASE - timedelta(hours=3 + i % 5)
    amt = f"{paise // 100:,}.{paise % 100:02d}"
    body = (f"Dear Customer,\n\nRs. {amt} has been debited from your HDFC Bank Credit Card ending 1111 towards "
            f"ZOMATO on {when:%d %b, %Y} at {when:%H:%M:%S}.\n\nWarm Regards,\nHDFC Bank\n")
    raw = (f"From: HDFC Bank InstaAlerts <alerts@hdfcbank.net>\r\nTo: hh{h}@in.staging.invalid\r\n"
           f"Subject: Alert : Update on your HDFC Bank Credit Card\r\nDate: {format_datetime(when)}\r\n"
           f"Message-ID: <syn-alert-{h}-{i}@hdfcbank.net>\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n{body}").encode()
    # the order mail is dated a little after the alert
    o["raw"] = o["raw"].replace(b"Date: ", b"X-Orig-Date: ", 1)
    od = format_datetime(when + timedelta(minutes=40)).encode()
    o["raw"] = o["raw"].replace(b"Message-ID:", b"Date: " + od + b"\r\nMessage-ID:", 1)
    alert = {"raw": raw, "auth": AUTH["hdfcbank.net"], "envelope": "alerts@hdfcbank.net", "expect_paise": paise,
             "kind": "hdfc_card_dup", "id": f"syn-alert-{h}-{i}"}
    return o, alert


def gen_sms(h, i):
    """An SBI UPI debit text. Refno is unique per (household, i). Returns dict(body(bytes), ref, expect_paise)."""
    paise = 20000 + 91 * i + 17 * h + 3
    ref = f"6{h}{i:05d}{random.Random(f'{h}{i}').randrange(10**5, 10**6)}"
    when = BASE - timedelta(hours=1 + i % 20)
    text = (f"Dear UPI user A/C X1234 debited by {paise // 100}.{paise % 100:02d} on date {when:%d%b%y} trf to "
            f"{PAYEES[i % len(PAYEES)].upper()} Refno {ref} If not u? call 1800111109 -SBI")
    body = json.dumps({"from": "VM-SBIUPI-S", "text": text, "receivedStamp": int(when.timestamp() * 1000)}).encode()
    return {"body": body, "ref": ref, "expect_paise": paise, "text": text}


# ---------- HTTP ----------

def relay_signature(secret, ts, nonce, path, envelope, auth, body):
    canon = "\n".join(["v1", str(ts), nonce, path, envelope, auth, hashlib.sha256(body).hexdigest()])
    return hmac.new(secret.encode(), canon.encode("utf-8", "surrogateescape"), hashlib.sha256).hexdigest()


def _do(req, timeout=30):
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            code, data = r.status, r.read()
    except urllib.error.HTTPError as e:
        code, data = e.code, e.read()
    except Exception as e:  # connection refused/reset/timeout
        code, data = 0, str(e).encode()[:200]
    return code, data, (time.perf_counter() - t0) * 1000


def post_email(target, token, mail, secret, bad_sig=False, nonce=None, ts=None, ip=None):
    path = f"/inbound/{token}"
    ts, nonce = str(ts or int(time.time())), nonce or secrets.token_hex(16)
    sig = relay_signature(secret, ts, nonce, path, mail["envelope"], mail["auth"], mail["raw"])
    if bad_sig:
        sig = "0" * 64
    req = urllib.request.Request(target + path, data=mail["raw"], method="POST", headers={
        "Content-Type": "message/rfc822", "X-FS-Timestamp": ts, "X-FS-Nonce": nonce, "X-FS-Envelope-From": mail["envelope"],
        "X-FS-Auth": mail["auth"], "X-FS-Signature": sig, **({"X-Real-IP": ip} if ip else {})})
    return _do(req)


def post_sms(target, token, key, sms, bad_sig=False, ip=None):
    sig = hmac.new(key.encode(), sms["body"], hashlib.sha256).hexdigest()
    if bad_sig:
        sig = "f" * 64
    req = urllib.request.Request(f"{target}/api/sms/ingest/{token}", data=sms["body"], method="POST",
                                 headers={"Content-Type": "application/json", "X-Signature": sig,
                                          **({"X-Real-IP": ip} if ip else {})})
    return _do(req)


def _parse(data):
    try:
        return json.loads(data)
    except Exception:
        return {}


def run(target, households, secret, n, rate, duration=None, dup=False, verbose=False, sms_every=0, start=0, workers=16, tag="", only=None):
    """Send n emails per household (or keep going until `duration` seconds), interleaved across households at `rate`
    emails/s overall. Returns a list of result dicts {h, i, kind, status, ms, result, expect_paise}."""
    jobs = []
    for i in range(start, start + n):
        for h, hh in enumerate(households):
            if only is not None and h not in only:
                continue
            jobs.append(("mail", h, i))
            if sms_every and i % sms_every == 0 and hh.get("sms_token"):
                jobs.append(("sms", h, i))
    if duration:  # endless generator bounded by time
        total_n = int(rate * duration) + 1
        jobs = [("mail", k % len(households), start + k // len(households)) for k in range(total_n)]
    results, lock, t0 = [], threading.Lock(), time.perf_counter()

    def one(job, k):
        kind, h, i = job
        due = t0 + k / rate if rate else t0
        wait = due - time.perf_counter()
        if wait > 0:
            time.sleep(wait)
        hh = households[h]
        if kind == "mail":
            m = gen_email(h, i, tag=tag)
            code, data, ms = post_email(target, hh["token"], m, secret)
            r = {"h": h, "i": i, "kind": m["kind"], "status": code, "ms": ms, "result": _parse(data).get("status", ""),
                 "expect_paise": m["expect_paise"]}
        else:
            s = gen_sms(h, i)
            code, data, ms = post_sms(target, hh["sms_token"], hh["sms_key"], s)
            r = {"h": h, "i": i, "kind": "sms", "status": code, "ms": ms, "result": _parse(data).get("result", ""),
                 "expect_paise": s["expect_paise"]}
        if verbose:
            print(f"{r['kind']:9s} hh={h} i={i:<5d} {code} {ms:7.1f}ms {r['result']}", file=sys.stderr)
        with lock:
            results.append(r)

    with ThreadPoolExecutor(max_workers=workers) as ex:
        list(ex.map(lambda a: one(*a), [(j, k) for k, j in enumerate(jobs)]))
        if dup:  # replay exactly the same messages again (new nonces, same Message-IDs)
            base = len(jobs)
            list(ex.map(lambda a: one(*a), [(j, base + k) for k, j in enumerate(jobs)]))
    return results


def pct(vals, p):
    if not vals:
        return 0.0
    s = sorted(vals)
    return s[min(len(s) - 1, int(round(p / 100 * (len(s) - 1))))]


def summarize(results, wall=None):
    codes = {}
    for r in results:
        codes[r["status"]] = codes.get(r["status"], 0) + 1
    ms = [r["ms"] for r in results]
    out = {"requests": len(results), "status": dict(sorted(codes.items())),
           "result": {}, "p50_ms": round(pct(ms, 50), 1), "p95_ms": round(pct(ms, 95), 1),
           "p99_ms": round(pct(ms, 99), 1), "max_ms": round(max(ms), 1) if ms else 0,
           "mean_ms": round(statistics.mean(ms), 1) if ms else 0}
    for r in results:
        out["result"][r["result"]] = out["result"].get(r["result"], 0) + 1
    if wall:
        out["wall_s"] = round(wall, 1)
        out["per_s"] = round(len(results) / wall, 2)
    return out


# ---------- CLI ----------

def cmd_gen(a):
    os.makedirs(a.out, exist_ok=True)
    man = []
    for h in range(a.households):
        for i in range(a.n):
            m = gen_email(h, i)
            fn = f"hh{h}-{i:03d}-{m['kind']}.eml"
            with open(os.path.join(a.out, fn), "wb") as f:
                f.write(m["raw"])
            man.append({"file": fn, "household": h, "kind": m["kind"], "expect_paise": m["expect_paise"], "auth": m["auth"],
                        "envelope": m["envelope"]})
        for i in range(a.sms):
            s = gen_sms(h, i)
            fn = f"hh{h}-{i:03d}.sms.json"
            with open(os.path.join(a.out, fn), "wb") as f:
                f.write(s["body"])
            man.append({"file": fn, "household": h, "kind": "sms", "expect_paise": s["expect_paise"]})
    with open(os.path.join(a.out, "manifest.json"), "w") as f:
        json.dump(man, f, indent=1)
    print(f"wrote {len(man)} fixtures to {a.out}")


def cmd_send(a):
    secret = os.environ.get("INBOUND_SECRET") or os.environ.get("FS_INBOUND_SECRET", "")
    if not secret:
        sys.exit("set INBOUND_SECRET in the environment (the relay secret of the target)")
    hhs = json.load(open(a.config))
    t0 = time.perf_counter()
    res = run(a.target.rstrip("/"), hhs, secret, a.n, a.rate, a.duration, a.dup, a.verbose, a.sms_every, a.start, a.workers)
    print(json.dumps(summarize(res, time.perf_counter() - t0), indent=1))
    if a.out:
        with open(a.out, "w") as f:
            json.dump(res, f)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("gen")
    g.add_argument("--households", type=int, default=3)
    g.add_argument("--n", type=int, default=50)
    g.add_argument("--sms", type=int, default=5)
    g.add_argument("--out", required=True)
    s = sub.add_parser("send")
    s.add_argument("--target", required=True)
    s.add_argument("--config", required=True)
    s.add_argument("--n", type=int, default=50)
    s.add_argument("--rate", type=float, default=5.0, help="emails per second overall (0 = as fast as possible)")
    s.add_argument("--duration", type=float, help="run for this many seconds at --rate instead of --n per household")
    s.add_argument("--dup", action="store_true", help="after the run, send every message a second time")
    s.add_argument("--sms-every", type=int, default=0, help="also send one SMS every k-th email index")
    s.add_argument("--start", type=int, default=0)
    s.add_argument("--workers", type=int, default=16)
    s.add_argument("--verbose", action="store_true")
    s.add_argument("--out", help="write per-request JSON here")
    sm = sub.add_parser("sample")
    sm.add_argument("--out", required=True)
    a = ap.parse_args()
    if a.cmd == "gen":
        cmd_gen(a)
    elif a.cmd == "sample":
        a.households, a.n, a.sms = 1, 12, 3
        cmd_gen(a)
    else:
        cmd_send(a)


if __name__ == "__main__":
    main()
