#!/usr/bin/env python3
"""Staging scenarios a-g for the FlatSplit SaaS stack (compose project fsstaging). Run ON the staging VM:

    python3 ops/staging/scenarios.py [--reset] [a b c d e f g]      (default: all, in order)

Talks to http://127.0.0.1:18000 and drives `docker` locally. Refuses to run against anything but 127.0.0.1:18000 and
a compose project named fsstaging. Secrets (INBOUND_SECRET, BACKUP_PASSPHRASE) are read from /srv/flatsplit-staging/.env
and never printed. Households B and C are created through a test-only `docker exec` (no mail is sent in staging:
MAIL_BACKEND=log). Prints PASS/FAIL per check with evidence, and a JSON summary on the last line.
"""
import http.cookiejar
import json
import os
import random
import re
import secrets
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import replay  # noqa: E402

BASE = "http://127.0.0.1:18000"
ROOT = "/srv/flatsplit-staging"
STATE = f"{ROOT}/state.json"
RELEASE = f"{ROOT}/release"
COMPOSE = ("docker compose -p fsstaging -f docker-compose.yml -f docker-compose.micro.yml "
           "-f ops/staging/docker-compose.staging.yml")
RESULTS = []
N = {"A": 50, "B": 60, "C": 55}  # different sizes so B/C-only expense ids exist that A does not have


def sh(cmd, check=False, timeout=300, cwd=None):
    p = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout, cwd=cwd)
    if check and p.returncode:
        raise RuntimeError(f"{cmd[:80]}: {p.stderr[-300:]}")
    return p.stdout.strip() + (("\n" + p.stderr.strip()) if p.returncode and p.stderr else "")


def env_file():
    out = {}
    for line in open(f"{ROOT}/.env"):
        if "=" in line and not line.startswith("#"):
            k, _, v = line.rstrip("\n").partition("=")
            out[k] = v
    return out


ENV = env_file()
SECRET = ENV["INBOUND_SECRET"]
TAG = ENV["STAGING_TAG"]


def check(sid, desc, ok, evidence=""):
    RESULTS.append({"id": sid, "desc": desc, "ok": bool(ok), "evidence": str(evidence)})
    print(f"{'PASS' if ok else 'FAIL'} {sid} {desc} :: {evidence}", flush=True)


class Client:
    def __init__(self, ip="10.9.0.1"):
        self.jar = http.cookiejar.CookieJar()
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.ip = ip

    def req(self, method, path, body=None, timeout=30):
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(BASE + path, data=data, method=method,
                                   headers={"Content-Type": "application/json", "X-Real-IP": self.ip})
        t0 = time.perf_counter()
        try:
            with self.op.open(r, timeout=timeout) as resp:
                code, raw = resp.status, resp.read()
        except urllib.error.HTTPError as e:
            code, raw = e.code, e.read()
        except Exception as e:
            code, raw = 0, str(e).encode()
        ms = (time.perf_counter() - t0) * 1000
        try:
            js = json.loads(raw)
        except Exception:
            js = None
        return code, js, ms

    def get(self, p):
        return self.req("GET", p)

    def post(self, p, b=None):
        return self.req("POST", p, b if b is not None else {})


def load_state():
    return json.load(open(STATE)) if os.path.exists(STATE) else {}


def save_state(s):
    fd = os.open(STATE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(s, f, indent=1)


def compose(args, timeout=300):
    return sh(f"{COMPOSE} {args}", cwd=RELEASE, timeout=timeout)


def wait_healthy(name, secs=150):
    t0 = time.time()
    while time.time() - t0 < secs:
        st = sh(f"docker inspect -f '{{{{.State.Health.Status}}}}' {name}")
        if st == "healthy":
            return round(time.time() - t0, 1)
        time.sleep(2)
    return None


def stats(c):
    code, js, _ = c.get("/api/expenses-stats")
    return js if code == 200 else {"count": -1, "total": -1}


def expenses(c):
    code, js, _ = c.get("/api/expenses")
    return js if code == 200 else []


def login(email, pw, ip):
    c = Client(ip)
    code, js, _ = c.post("/api/auth/login", {"email": email, "password": pw})
    return c, code


# ---------------------------------------------------------------- reset
def reset():
    compose("down -v --remove-orphans")
    sh("sudo sh -c 'rm -rf /srv/flatsplit-staging/data/* /srv/flatsplit-staging/data/.[!.]* /srv/flatsplit-staging/backups/*'")
    sh("sudo chown 10001:10001 /srv/flatsplit-staging/data /srv/flatsplit-staging/backups; sudo chmod 700 /srv/flatsplit-staging/data /srv/flatsplit-staging/backups")
    if os.path.exists(STATE):
        os.remove(STATE)
    print(compose("up -d web worker backup", timeout=400)[-300:])
    print("web healthy after", wait_healthy("fsstaging-web-1"), "s")


# ---------------------------------------------------------------- a
def scenario_a():
    st = {}
    c = Client("10.9.1.1")
    code, js, _ = c.get("/api/auth/state")
    check("a1", "fresh install reports setup_required", code == 200 and js.get("setup_required") is True, f"{code} {js}")
    token = None
    for line in sh("docker logs fsstaging-web-1 2>&1").splitlines():
        m = re.search(r"setup token: (\S+)", line)
        if m:
            token = m.group(1)
    check("a2", "setup token is in the web logs", bool(token), "found" if token else "missing")
    email, pw = "owner.a@staging.invalid", "stg-" + secrets.token_urlsafe(12)
    code, js, _ = c.post("/api/auth/setup", {"setup_token": "wrong-token-xxxxxxxx", "email": email, "password": pw,
                                             "name": "Asha Rao", "household": "Flat A"})
    check("a3", "setup with a wrong token is refused", code == 403, f"{code} {js}")
    code, js, _ = c.post("/api/auth/setup", {"setup_token": token, "email": email, "password": pw, "name": "Asha Rao",
                                             "household": "Flat A"})
    check("a4", "setup with the right token creates the owner and a session", code == 200, f"{code} {js}")
    code, js, _ = c.get("/api/me")
    check("a5", "session works after setup (/api/me)", code == 200 and js.get("is_owner"), f"{code} {js and js.get('name')}")
    code, js, _ = c.post("/api/auth/setup", {"setup_token": token, "email": "x@staging.invalid", "password": pw,
                                             "name": "Eve", "household": "Evil"})
    check("a6", "second setup is refused", code in (409, 403), f"{code}")
    code, js, _ = c.post("/api/auth/logout")
    code2, _, _ = c.get("/api/me")
    check("a7", "logout ends the session", code == 200 and code2 == 401, f"logout {code}, /api/me after {code2}")
    c2, code = login(email, pw, "10.9.1.2")
    code2, _, _ = c2.get("/api/me")
    check("a8", "login with the password works", code == 200 and code2 == 200, f"login {code}, /api/me {code2}")
    codes = []
    for k in range(13):
        _, code = login(email, "wrong-password-" + str(k), "10.9.1.3")
        codes.append(code)
    _, good = login(email, pw, "10.9.1.3")
    check("a9", "wrong passwords hit 401 then 429; right password is then locked for that IP+account",
          codes[0] == 401 and 429 in codes and good == 429, f"wrong x13 -> {codes}; right pw after -> {good}")
    _, other = login(email, pw, "10.9.1.4")
    check("a10", "lockout is per IP+account: same account from another IP still logs in", other == 200, f"{other}")
    st["A"] = {"email": email, "password": pw}
    save_state({**load_state(), **st})


# ---------------------------------------------------------------- household helpers
CREATE = """
import sys, json
from app import auth, control
with control.tx() as con:
    uid, tid = auth.create_household(con, sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4], verified=True)
print(json.dumps({"uid": uid, "tid": tid}))
"""


def make_household(name, email, pw):
    out = subprocess.run(["docker", "exec", "-i", "fsstaging-web-1", "python", "-", email, "Owner " + name, "Flat " + name, pw],
                         input=CREATE, capture_output=True, text=True)
    return out.returncode == 0, (out.stdout or out.stderr)[-200:]


def household_cfg(name):
    s = load_state()[name]
    c, code = login(s["email"], s["password"], f"10.9.2.{ord(name)}")
    assert code == 200, f"login {name} -> {code}"
    code, js, _ = c.get("/api/household")
    s["token"] = js["inbound_address"].split("@")[0]
    return c, s


def totals(c):
    ex = expenses(c)
    return ex, sorted(e["total"] for e in ex if e["status"] not in ("ignored", "linked", "merged"))


# ---------------------------------------------------------------- b
def replay_household(name, h, token, n, rate=15, start=0, tag=""):
    """Send n mails of household index h through replay.run with a list that puts this household at position h."""
    hh = [{"token": "x"}] * h + [{"token": token}]
    return replay.run(BASE, hh, SECRET, n, rate, start=start, tag=tag, only={h})


def scenario_b():
    state = load_state()
    for name in ("B", "C"):
        if name not in state:
            pw = "stg-" + secrets.token_urlsafe(12)
            ok, ev = make_household(name, f"owner.{name.lower()}@staging.invalid", pw)
            check(f"b0-{name}", f"household {name} created via test-only docker exec", ok, "ok" if ok else ev)
            state[name] = {"email": f"owner.{name.lower()}@staging.invalid", "password": pw}
    save_state(state)
    sess, cfg = {}, {}
    for name in "ABC":
        sess[name], cfg[name] = household_cfg(name)
    tokens = {n: cfg[n]["token"] for n in "ABC"}
    state = load_state()
    for n in "ABC":
        state[n]["token"] = tokens[n]
    save_state(state)
    check("b1", "3 households have 3 distinct inbound tokens", len(set(tokens.values())) == 3,
          {n: t[:4] + ".." for n, t in tokens.items()})
    expected, summ = {}, {}
    for h, name in enumerate("ABC"):
        res = replay_household(name, h, tokens[name], N[name])
        expected[name] = sorted(replay.gen_email(h, i)["expect_paise"] for i in range(N[name]))
        summ[name] = replay.summarize(res)
    time.sleep(2)
    for h, name in enumerate("ABC"):
        ex, tot = totals(sess[name])
        s = summ[name]
        check(f"b2-{name}", f"household {name}: all {N[name]} mails answered 200 and booked",
              s["status"] == {200: N[name]}, f"status={s['status']} results={s['result']} p95={s['p95_ms']}ms")
        check(f"b3-{name}", f"household {name}: expense count and amounts equal the expected set",
              len(ex) == N[name] and tot == expected[name],
              f"count={len(ex)} want={N[name]}; amounts match={tot == expected[name]}"
              + ("" if tot == expected[name] else f"; missing={sorted(set(expected[name]) - set(tot))[:5]} extra={sorted(set(tot) - set(expected[name]))[:5]}"))
    # isolation
    a, b_ids = sess["A"], [e["id"] for e in expenses(sess["B"])]
    a_ids = {e["id"] for e in expenses(a)}
    only_b = [i for i in b_ids if i not in a_ids]
    codes = [a.get(f"/api/expenses/{i}")[0] for i in only_b[:10]]
    check("b4", "A's session asking for B-only expense ids gets 404", only_b and all(c == 404 for c in codes),
          f"ids {only_b[:3]}.. -> {sorted(set(codes))}")
    a_amounts, b_amounts = {e["total"] for e in expenses(a)}, {e["total"] for e in expenses(sess["B"])}
    c_amounts = {e["total"] for e in expenses(sess["C"])}
    leak = (set(expected["B"]) - set(expected["A"])) & a_amounts
    leak |= (set(expected["C"]) - set(expected["A"])) & a_amounts
    check("b5", "A's expense list contains no amount that only B or C received", not leak, f"leaked={sorted(leak)[:5]}")
    anon = Client("10.9.3.1")
    codes = [anon.get(p)[0] for p in ("/api/expenses", "/api/summary", "/api/household", f"/api/expenses/{a_ids and min(a_ids)}")]
    check("b6", "no session -> 401 on data endpoints", all(c == 401 for c in codes), codes)
    code, _, _ = anon.req("POST", f"/inbound/{'0' * 32}")
    t = replay.post_email(BASE, "0" * 32, replay.gen_email(0, 0), SECRET)[0]
    check("b7", "unknown inbound token is 404; unsigned POST is 401", t == 404 and code == 401, f"signed unknown={t} unsigned={code}")
    code = replay.post_email(BASE, tokens["A"], replay.gen_email(0, 1, tag="x"), SECRET, bad_sig=True)[0]
    check("b8", "bad relay signature is refused", code == 401, code)
    code = replay.post_email(BASE, tokens["A"], replay.gen_email(0, 2, tag="y"), SECRET, ts=int(time.time()) - 4000)[0]
    check("b9", "stale relay timestamp is refused", code == 401, code)
    nonce = secrets.token_hex(16)
    m = replay.gen_email(0, 3, tag="nonce")
    c1 = replay.post_email(BASE, tokens["A"], m, SECRET, nonce=nonce)[0]
    c2 = replay.post_email(BASE, tokens["A"], m, SECRET, nonce=nonce)[0]
    check("b10", "re-using a nonce is refused (409)", c1 == 200 and c2 == 409, f"first={c1} second={c2}")
    return sess, tokens


# ---------------------------------------------------------------- c
def scenario_c():
    sess, cfg = {}, {}
    for name in "ABC":
        sess[name], cfg[name] = household_cfg(name)
    before = {n: stats(sess[n]) for n in "ABC"}
    # b10 added one extra mail (nonce test) to A: take the baseline from now
    h, name = 0, "A"
    hh = [{"token": cfg["A"]["token"]}]
    res = replay.run(BASE, hh, SECRET, N["A"], 20, dup=False, tag="")  # same Message-IDs as scenario b
    s = replay.summarize(res)
    after = stats(sess["A"])
    check("c1", f"replaying all {N['A']} of A's emails books nothing new",
          after["count"] == before["A"]["count"] and after["total"] == before["A"]["total"] and s["result"] == {"duplicate": N["A"]},
          f"count {before['A']['count']} -> {after['count']}, total {before['A']['total']} -> {after['total']}, answers={s['result']}")
    # byte-identical second copy with a new nonce, through a different envelope: still one
    m = replay.gen_email(0, 5)
    code, data, _ = replay.post_email(BASE, cfg["A"]["token"], m, SECRET)
    check("c2", "single re-post answers 'duplicate'", json.loads(data).get("status") == "duplicate", data[:120])
    # order mail + card alert (commit 73cb911)
    c_before = stats(sess["C"])
    ex_before = len(expenses(sess["C"]))
    order, alert = replay.gen_order_and_alert(2, 900)
    r1 = replay.post_email(BASE, cfg["C"]["token"], alert, SECRET)
    r2 = replay.post_email(BASE, cfg["C"]["token"], order, SECRET)
    c_after = stats(sess["C"])
    delta = c_after["total"] - c_before["total"]
    ex = expenses(sess["C"])
    check("c3", "card alert then order mail for the same payment counts the spend once",
          delta == order["expect_paise"], f"alert={r1[0]}/{_st(r1)} order={r2[0]}/{_st(r2)}; counted total +{delta} paise, want +{order['expect_paise']}; "
          f"rows +{len(ex) - ex_before}; statuses={sorted(e['status'] for e in ex[:4])}")
    order2, alert2 = replay.gen_order_and_alert(2, 901)
    r3 = replay.post_email(BASE, cfg["C"]["token"], order2, SECRET)
    r4 = replay.post_email(BASE, cfg["C"]["token"], alert2, SECRET)
    c_after2 = stats(sess["C"])
    delta2 = c_after2["total"] - c_after["total"]
    check("c4", "order mail then card alert (other order) counts the spend once",
          delta2 == order2["expect_paise"], f"order={r3[0]}/{_st(r3)} alert={r4[0]}/{_st(r4)}; +{delta2} want +{order2['expect_paise']}")
    # same alert from a second mailbox (new Message-ID, same card/amount/time)
    twin = dict(alert2)
    twin["raw"] = alert2["raw"].replace(b"syn-alert-2-901@hdfcbank.net", b"syn-alert-2-901-copy@hdfcbank.net")
    r5 = replay.post_email(BASE, cfg["C"]["token"], twin, SECRET)
    c_after3 = stats(sess["C"])
    check("c5", "same alert re-sent under another Message-ID is not booked twice",
          c_after3["total"] == c_after2["total"] and c_after3["count"] == c_after2["count"],
          f"{r5[0]}/{_st(r5)}; count {c_after2['count']}->{c_after3['count']}, total same={c_after3['total'] == c_after2['total']}")


def _st(r):
    try:
        return json.loads(r[1]).get("status")
    except Exception:
        return "?"


# ---------------------------------------------------------------- d
def scenario_d():
    a, cfg = household_cfg("A")
    code, js, _ = a.post("/api/household/sms")
    ok = code == 200 and js and js.get("hmac_key")
    check("d0", "household A creates its SMS address + HMAC key", ok, code)
    if not ok:
        return
    tok, key = js["url"].rsplit("/", 1)[1], js["hmac_key"]
    st = load_state()
    st["A"]["sms_token"], st["A"]["sms_key"] = tok, key
    save_state(st)
    base = stats(a)
    sms = [replay.gen_sms(0, i) for i in range(5)]
    rs = [replay.post_sms(BASE, tok, key, s) for s in sms]
    res = [json.loads(r[1]).get("result") for r in rs]
    after = stats(a)
    check("d1", "5 valid signed SMS are booked", [r[0] for r in rs] == [200] * 5 and res == ["booked"] * 5
          and after["count"] - base["count"] == 5 and after["total"] - base["total"] == sum(s["expect_paise"] for s in sms),
          f"codes={[r[0] for r in rs]} results={res} count +{after['count'] - base['count']} total +{after['total'] - base['total']} "
          f"want +{sum(s['expect_paise'] for s in sms)}")
    rb = replay.post_sms(BASE, tok, key, replay.gen_sms(0, 50), bad_sig=True, ip="10.9.4.1")
    ru = replay.post_sms(BASE, "0" * 32, key, replay.gen_sms(0, 51), ip="10.9.4.1")
    other = replay.gen_sms(0, 52)
    wrong_body = dict(other)
    sig_for_other = __import__("hmac").new(key.encode(), other["body"], "sha256").hexdigest()
    import urllib.request as ur
    rq = ur.Request(f"{BASE}/api/sms/ingest/{tok}", data=replay.gen_sms(0, 53)["body"], method="POST",
                    headers={"X-Signature": sig_for_other, "X-Real-IP": "10.9.4.1"})
    try:
        tamper = ur.urlopen(rq).status
    except urllib.error.HTTPError as e:
        tamper = e.code
    after_bad = stats(a)
    check("d2", "bad signature 401, unknown token 404, signature of another body 401, nothing booked",
          rb[0] == 401 and ru[0] == 404 and tamper == 401 and after_bad["count"] == after["count"],
          f"bad={rb[0]} unknown={ru[0]} tampered={tamper}; count {after['count']}->{after_bad['count']}")
    rr = [replay.post_sms(BASE, tok, key, s) for s in sms]
    res2 = [json.loads(r[1]).get("result") for r in rr]
    after_dup = stats(a)
    check("d3", "replay of the same 5 Refnos books nothing (duplicate)", res2 == ["duplicate"] * 5 and after_dup == after_bad,
          f"results={res2} count {after_bad['count']}->{after_dup['count']}")
    codes = [replay.post_sms(BASE, tok, key, replay.gen_sms(0, 60 + k), bad_sig=True, ip="10.9.4.2")[0] for k in range(22)]
    good = replay.post_sms(BASE, tok, key, replay.gen_sms(0, 90), ip="10.9.4.2")[0]
    check("d4", "20+ bad signatures from one IP lock that IP out (429) incl. valid ones", 429 in codes and good == 429,
          f"22 bad -> {sorted(set(codes))}, last codes {codes[-3:]}, valid after -> {good}")
    good2 = replay.post_sms(BASE, tok, key, replay.gen_sms(0, 91), ip="10.9.4.3")[0]
    check("d5", "a different IP is not locked out", good2 == 200, good2)


# ---------------------------------------------------------------- e (load)
class Sampler(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.stop = threading.Event()
        self.peak, self.free_min, self.swap_max, self.n = {}, 10**9, 0, 0

    @staticmethod
    def mib(s):
        m = re.match(r"([\d.]+)\s*([KMG]i?B)", s)
        if not m:
            return 0
        v = float(m.group(1))
        return v * {"KiB": 1 / 1024, "MiB": 1, "GiB": 1024, "kB": 1 / 1024, "MB": 1, "GB": 1024}[m.group(2)]

    def run(self):
        while not self.stop.is_set():
            out = sh("docker stats --no-stream --format '{{.Name}}|{{.MemUsage}}|{{.CPUPerc}}' $(docker ps -q --filter name=fsstaging)")
            for line in out.splitlines():
                p = line.split("|")
                if len(p) == 3:
                    used = self.mib(p[1].split("/")[0].strip())
                    k = p[0].replace("fsstaging-", "").replace("-1", "")
                    if used > self.peak.get(k, (0, 0))[0]:
                        self.peak[k] = (used, p[2])
            fm = sh("free -m").splitlines()
            mem, swap = fm[1].split(), fm[2].split()
            self.free_min = min(self.free_min, int(mem[6]))
            self.swap_max = max(self.swap_max, int(swap[2]))
            self.n += 1


def scenario_e(duration=120, users=25, rate=5.0):
    sess, cfg = {}, {}
    for name in "ABC":
        sess[name], cfg[name] = household_cfg(name)
    base = {n: stats(sess[n])["count"] for n in "ABC"}
    clients = []
    for u in range(users):
        name = "ABC"[u % 3]
        c, code = login(load_state()[name]["email"], load_state()[name]["password"], f"10.9.5.{u + 1}")
        clients.append((name, c, code))
    check("e0", f"{users} concurrent users log in (distinct client IPs)", all(code == 200 for _, _, code in clients),
          f"{sum(1 for _, _, c in clients if c == 200)}/{users}")
    paths = ["/api/me", "/api/summary", "/api/expenses", "/api/expenses-stats", "/api/household", "/api/summary/categories",
             "/", "/static/app.js"]
    lat, errs, lock = [], [], threading.Lock()
    stop_at = time.time() + duration

    def browse(c):
        rnd = random.Random()
        while time.time() < stop_at:
            p = rnd.choice(paths)
            code, _, ms = c.get(p)
            with lock:
                lat.append(ms)
                if code != 200:
                    errs.append((p, code))
            time.sleep(rnd.uniform(0.3, 1.2))

    free0 = sh("free -m").splitlines()[1]
    samp = Sampler()
    samp.start()
    threads = [threading.Thread(target=browse, args=(c,)) for _, c, code in clients if code == 200]
    t0 = time.time()
    for t in threads:
        t.start()
    hh = [{"token": cfg[n]["token"]} for n in "ABC"]
    res = replay.run(BASE, hh, SECRET, 0, rate, duration=duration, start=3000, workers=12)
    for t in threads:
        t.join()
    wall = time.time() - t0
    samp.stop.set()
    samp.join()
    rs = replay.summarize(res, wall)
    p95 = replay.pct(lat, 95)
    oom = {n: sh(f"docker inspect -f '{{{{.State.OOMKilled}}}} {{{{.RestartCount}}}}' fsstaging-{n}-1") for n in ("web", "worker")}
    check("e1", f"browse: {len(lat)} requests by {len(threads)} users, p95 under 2000 ms, no errors",
          p95 < 2000 and not errs, f"p50={replay.pct(lat, 50):.0f} p95={p95:.0f} p99={replay.pct(lat, 99):.0f} max={max(lat):.0f} ms; "
          f"errors={len(errs)} {errs[:3]}")
    ok_mail = sum(1 for r in res if r["status"] == 200)
    check("e2", f"replay at {rate}/s for {duration}s: no errors, p95 under 2000 ms",
          ok_mail == len(res) and rs["p95_ms"] < 2000, f"{rs}")
    now = sum(stats(sess[n])["count"] for n in "ABC") - sum(base.values())
    booked = sum(1 for r in res if r["status"] == 200 and r["result"] not in ("duplicate", "unverified"))
    check("e3", "every replayed mail is in the ledger exactly once", now == booked, f"ledger +{now}, accepted+booked {booked} of {len(res)}")
    web, wk = samp.peak.get("web", (0, "")), samp.peak.get("worker", (0, ""))
    check("e4", "memory within micro limits: web < 448 MiB, worker < 256 MiB, no OOM kill",
          web[0] < 448 and wk[0] < 256 and all(v.startswith("false") for v in oom.values()),
          f"peak web={web[0]:.0f} MiB (cpu {web[1]}) worker={wk[0]:.0f} MiB backup={samp.peak.get('backup', (0,))[0]:.0f} MiB; "
          f"host min available={samp.free_min} MiB, swap used max={samp.swap_max} MiB (start: {free0}); oom/restarts={oom}; samples={samp.n}")
    return rs


# ---------------------------------------------------------------- f
def scenario_f():
    sess, cfg = {}, {}
    for name in "ABC":
        sess[name], cfg[name] = household_cfg(name)
    base = {n: stats(sess[n])["count"] for n in "ABC"}
    hh = [{"token": cfg[n]["token"]} for n in "ABC"]
    box = {}
    start_i, n_per = 10000 + int(time.time()) % 50000, 20

    def stream():
        box["res"] = replay.run(BASE, hh, SECRET, n_per, 2.0, start=start_i, workers=4)
    th = threading.Thread(target=stream)
    th.start()
    time.sleep(8)
    t0 = time.time()
    sh("docker restart fsstaging-web-1")
    up = wait_healthy("fsstaging-web-1")
    th.join()
    res = box["res"]
    failed = [r for r in res if r["status"] != 200]
    check("f1", "web restart under replay: web healthy again", up is not None, f"healthy after {up}s; {len(failed)} of {len(res)} requests failed during the restart (status {sorted({r['status'] for r in failed})})")
    # the relay retries failed deliveries: do the same, then count exactly once
    for r in failed:
        h = r["h"]
        m = replay.gen_email(h, r["i"])
        for _ in range(5):
            code, data, _ = replay.post_email(BASE, hh[h]["token"], m, SECRET)
            if code == 200:
                break
            time.sleep(2)
    time.sleep(1)
    now = {n: stats(sess[n])["count"] for n in "ABC"}
    # stale session cookie still valid after restart?
    code, _, _ = sess["A"].get("/api/me")
    check("f2", "after restart + retries each household has exactly +20 (no loss, no double); sessions survive",
          all(now[n] - base[n] == n_per for n in "ABC") and code == 200, f"deltas={ {n: now[n] - base[n] for n in 'ABC'} } /api/me={code}")
    # kill worker
    # `docker kill` counts as a manual stop (no restart policy applies), so crash the process the way an OOM kill would:
    # SIGKILL to the container's main process from the host; the daemon then sees an unexpected exit.
    worker_pid = sh("docker inspect -f '{{.State.Pid}}' fsstaging-worker-1")
    sh(f"sudo kill -9 {worker_pid}")
    time.sleep(3)
    web_ok = replay.post_email(BASE, cfg["A"]["token"], replay.gen_email(0, start_i + 500), SECRET)[0]
    healed = wait_healthy("fsstaging-worker-1", 180)
    restarts = sh("docker inspect -f '{{.RestartCount}} {{.State.Status}}' fsstaging-worker-1")
    check("f3", "SIGKILL worker process: web keeps accepting mail; worker restarts by itself and turns healthy",
          web_ok == 200 and healed is not None, f"web accepted during outage={web_ok}; worker healthy after {healed}s; restart_count/state={restarts}")
    n_a = stats(sess["A"])["count"]
    check("f4", "mail accepted while the worker was down is in the ledger", n_a == base["A"] + n_per + 1, f"A count {n_a}, want {base['A'] + n_per + 1}")
    sh(f"sudo kill -9 $(docker inspect -f '{{{{.State.Pid}}}}' fsstaging-backup-1)")
    time.sleep(15)
    st = sh("docker inspect -f '{{.State.Status}}' fsstaging-backup-1")
    check("f5", "SIGKILL backup process: it is restarted by docker", st == "running", st)


# ---------------------------------------------------------------- g
COUNT = """
import sqlite3, sys, json, pathlib
root = pathlib.Path(sys.argv[1]); out = {}
for p in sorted(root.rglob('*')):
    if p.suffix not in ('.sqlite', '.db') or 'backups' in p.parts:
        continue
    con = sqlite3.connect(f'file:{p}?mode=ro', uri=True)
    t = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    out[str(p.relative_to(root))] = {x: con.execute(f'SELECT count(*) FROM "{x}"').fetchone()[0] for x in t}
print(json.dumps(out))
"""


def scenario_g():
    time.sleep(3)
    out = sh("docker exec fsstaging-backup-1 python -m app.backup 2>&1 | tail -3")
    name = (re.findall(r"flatsplit-\d{8}T\d{6}Z\.tar\.gz\.enc", out) or [None])[-1]
    check("g1", "backup container writes an archive", bool(name), out[-160:])
    if not name:
        return
    head = sh(f"docker exec fsstaging-backup-1 sh -c \"head -c 6 /backups/{name} | od -An -tx1\"")
    size = sh(f"docker exec fsstaging-backup-1 stat -c %s /backups/{name}")
    check("g2", "archive is encrypted (no gzip magic 1f 8b, no sqlite header)", "1f 8b" not in head[:6] and size.isdigit(), f"{name} {size} bytes, first bytes: {head.strip()}")
    live = json.loads(sh("docker exec -i fsstaging-web-1 python - /data", ) if False else subprocess.run(
        ["docker", "exec", "-i", "fsstaging-web-1", "python", "-", "/data"], input=COUNT, capture_output=True, text=True).stdout or "{}")
    cmd = (f"docker run --rm -i --network none --read-only --tmpfs /scratch:size=200m --tmpfs /tmp:size=64m "
           f"--env-file {ROOT}/.env -v {ROOT}/backups:/backups:ro flatsplit-backup:{TAG} sh -c "
           f"\"python -m app.backup --restore /backups/{name} --to /scratch >/dev/null 2>&1 && python - /scratch\"")
    p = subprocess.run(cmd, shell=True, input=COUNT, capture_output=True, text=True, timeout=300)
    try:
        restored = json.loads(p.stdout.strip().splitlines()[-1])
    except Exception:
        restored = {}
    check("g3", "archive restores into a scratch container (network off)", bool(restored), f"{len(restored)} databases; {p.stderr[-150:]}")
    diffs = []
    covered = {k: v for k, v in live.items() if k in restored}  # backup.databases(): control + tenants (not premigrate/locks, by design)
    for db, tabs in covered.items():
        r = restored.get(db, {})
        for t, n in tabs.items():
            if r.get(t) != n:
                diffs.append(f"{db}:{t} live={n} restored={r.get(t)}")
    rows_live = sum(sum(t.values()) for t in covered.values())
    rows_rest = sum(sum(t.values()) for t in restored.values())
    check("g4", "restored row counts equal live for every table", restored and not diffs and set(covered) == set(restored) and len(restored) == 4,
          f"dbs live={sorted(live)} restored={sorted(restored)}; total rows live={rows_live} restored={rows_rest}; diffs={diffs[:6]}")
    rep = sh(f"docker exec fsstaging-backup-1 python -m app.backup --drill /backups/{name} --live /data 2>&1 | tail -1")
    check("g5", "built-in restore drill (integrity_check + row ratio vs live) passes", "restore drill: OK" in rep, rep[:200])


ORDER = ["a", "b", "c", "d", "e", "f", "g"]


def main():
    args = sys.argv[1:]
    if sh("docker ps --filter name=fsstaging-web --format {{.Names}}") != "fsstaging-web-1" and "--reset" not in args:
        sys.exit("fsstaging-web-1 is not running (start it: see ops/staging/README.md)")
    if BASE != "http://127.0.0.1:18000":
        sys.exit("refusing a non-staging target")
    if "--reset" in args:
        reset()
        args.remove("--reset")
    todo = args or ORDER
    fns = {"a": scenario_a, "b": scenario_b, "c": scenario_c, "d": scenario_d, "e": scenario_e, "f": scenario_f, "g": scenario_g}
    for k in todo:
        print(f"== scenario {k}", flush=True)
        try:
            fns[k]()
        except Exception as e:
            import traceback
            traceback.print_exc()
            check(f"{k}-crash", "scenario ran to the end", False, f"{type(e).__name__}: {e}")
    fails = [r["id"] for r in RESULTS if not r["ok"]]
    print(json.dumps({"pass": len(RESULTS) - len(fails), "fail": len(fails), "failed": fails}))
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
