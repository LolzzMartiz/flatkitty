"""Paths and fixed settings, all from environment variables (12-factor). User-editable settings live in each
tenant's `settings` table instead. See .env.example for every variable."""
import os
import re
import time
from pathlib import Path


def env(name, default=None):
    """FLATSPLIT_<NAME> wins over the bare <NAME>; both are accepted so compose files stay short."""
    return os.environ.get(f"FLATSPLIT_{name}", os.environ.get(name, default))


def env_bool(name, default=False):
    v = env(name)
    return default if v is None else v.strip().lower() not in ("", "0", "false", "no", "off")


# The app always works in India time, whatever the host or container clock says (K09): month boundaries, "today"
# and stored dates must not move by 5.5 hours in a UTC container.
APP_TZ_NAME = "Asia/Kolkata"
os.environ["TZ"] = APP_TZ_NAME
if hasattr(time, "tzset"):
    time.tzset()

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(env("DATA", env("DATA_DIR", ROOT / "data")))
SECRETS_DIR = Path(env("SECRETS_DIR", ROOT / "secrets"))
STATIC_DIR = ROOT / "static"
LOG_DIR = Path(env("LOG_DIR", ROOT / "logs"))
CONTROL_DB_PATH = DATA_DIR / "control.sqlite"     # users, tenants, memberships, sessions (app/control.py)
TENANTS_DIR = DATA_DIR / "tenants"                # one SQLite file per household: tenants/<id>.db

# saas: every request belongs to a tenant resolved from the session; single: the legacy one-file app (tests, CLI).
MODE = env("MODE", "saas")
GOOGLE_CLIENT_FILE = SECRETS_DIR / "google_client.json"
ANTHROPIC_KEY_FILE = SECRETS_DIR / "anthropic_key"


def __getattr__(name):
    """DB_PATH, LOCK_PATH and TOKEN_DIR follow the tenant of the current request or job (app/tenancy.py), so the
    rest of the code keeps using config.DB_PATH unchanged. Tests may still assign them directly."""
    if name in ("DB_PATH", "LOCK_PATH", "TOKEN_DIR"):
        from . import tenancy
        return tenancy.path_for(name)
    raise AttributeError(name)


# Feature flags. Gmail OAuth needs a verified Google app (CASA) before it can serve the public: off by default.
FEATURE_GMAIL = env_bool("FEATURE_GMAIL", False)
FEATURE_SIGNUP = env_bool("FEATURE_SIGNUP", False)  # off (default) = invite-only; 1 = open self-service signup
# Optional passkey (WebAuthn) sign-in next to email + password / code (app/passkey.py). Off by default.
FEATURE_PASSKEY = env_bool("FEATURE_PASSKEY", False)
# The relying party is the site's public host (the workers.dev host in production, localhost in dev). A passkey made
# for one host never works on another, so changing DOMAIN orphans existing passkeys: password/code still work.
DOMAIN = (env("DOMAIN", "localhost") or "localhost").strip().lower()
PASSKEY_RP_ID = DOMAIN
# Extra allowed browser origins (comma separated); default is derived from DOMAIN and PUBLIC in app/passkey.py.
PASSKEY_ORIGIN = env("PASSKEY_ORIGIN", "")
# Operator-only endpoints (server-wide Anthropic key, Google OAuth client, model pulls). In SaaS mode they answer 404
# unless this is set, because a household owner is not the server's operator. Single-user mode ignores it.
OPERATOR_ADMIN = env_bool("OPERATOR_ADMIN", False)
# OPERATOR_ADMIN alone is not enough: the signed-in user's email must also equal this (case-insensitive).
OPERATOR_EMAIL = env("OPERATOR_EMAIL", "").strip().lower()

# Platform adapters (app/host.py). Linux-friendly defaults; macOS-only ones must be chosen explicitly.
LOCK_BACKEND = env("LOCK_BACKEND", "sqlite")        # sqlite (works across containers on one volume) | fcntl
NOTIFY_BACKEND = env("NOTIFY_BACKEND", "log")       # log | webhook | osascript (macOS)
NOTIFY_WEBHOOK_URL = env("NOTIFY_WEBHOOK_URL", "")  # e.g. an ntfy topic URL
CA_SOURCE = env("CA_SOURCE", "env")                 # env (CA_BUNDLE path, if set) | macos-keychain
CA_BUNDLE = env("CA_BUNDLE", "")
PUBLIC_URL = env("PUBLIC_URL", "").rstrip("/")      # https://flatsplit.example.com, used in links and mail

# Mail: OTP codes and invites. backend log prints the mail to the logs (development only).
MAIL_BACKEND = env("MAIL_BACKEND", "log")           # log | smtp
SMTP_HOST, SMTP_PORT = env("SMTP_HOST", ""), int(env("SMTP_PORT", "587"))
SMTP_USER, SMTP_PASSWORD = env("SMTP_USER", ""), env("SMTP_PASSWORD", "")
MAIL_FROM = env("MAIL_FROM", "FlatSplit <no-reply@localhost>")
INBOUND_DOMAIN = env("INBOUND_DOMAIN", "in.localhost")  # forward-to address: <token>@INBOUND_DOMAIN

# Auth limits
SESSION_DAYS = int(env("SESSION_DAYS", "30"))
RATE_IP_PER_MIN = int(env("RATE_IP_PER_MIN", "20"))         # auth attempts per IP per minute
RATE_ACCOUNT_PER_HOUR = int(env("RATE_ACCOUNT_PER_HOUR", "10"))  # failed logins / OTP sends per account per hour
TRUST_PROXY = env_bool("TRUST_PROXY", False)  # behind Caddy: take the client IP from X-Forwarded-For

# Local LLM: an OpenAI-compatible server (llama.cpp `llama-server` or Ollama's /v1). No cloud LLM by default.
LLM_PROVIDER = env("LLM_PROVIDER", "openai")        # openai (compatible endpoint) | ollama (native API) | off
LLM_URL = env("LLM_URL", "http://llm:8080/v1").rstrip("/")
LLM_MODEL = env("LLM_MODEL", "qwen2.5-3b-instruct-q4_k_m")
LLM_TIMEOUT = float(env("LLM_TIMEOUT", "90"))       # read timeout in seconds; on timeout the email is saved as "needs review"
# Deployment layout switch: local = llama-server in this compose project (layout A+), remote = llama-server on
# another VM reached over WireGuard (layout B), off = rules only, everything unsure goes to "needs review".
LLM_MODE = (env("LLM_MODE", "local") or "local").strip().lower()
if LLM_MODE not in ("local", "remote", "off"):
    LLM_MODE = "off"                                # an unknown value must never silently call a model
LLM_CONNECT_TIMEOUT = float(env("LLM_CONNECT_TIMEOUT", "2"))
LLM_HEALTH_TIMEOUT = float(env("LLM_HEALTH_TIMEOUT", "3"))
LLM_BREAKER_FAILS = int(env("LLM_BREAKER_FAILS", "3"))          # consecutive transport failures that open the breaker
LLM_BREAKER_COOLDOWN = float(env("LLM_BREAKER_COOLDOWN", "300"))  # seconds without calling the model once it is open
LLM_API_KEY = env("LLM_API_KEY", "")
try:  # extra JSON merged into every chat request, e.g. {"reasoning_effort": "none"}
    import json as _json
    LLM_EXTRA = dict(_json.loads(env("LLM_EXTRA_JSON", "") or "{}"))
except ValueError:
    LLM_EXTRA = {}
ALLOW_CLOUD_LLM = env_bool("ALLOW_CLOUD_LLM", False)  # the anthropic provider sends email text out (F08): off


def _trust_store():
    from . import host
    host.configure_trust_store()


_trust_store()

GMAIL_SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
ANTHROPIC_MODEL = "claude-haiku-4-5"    # only if a tenant opts in to the anthropic provider (off by default)
OLLAMA_URL = env("OLLAMA_URL", os.environ.get("OLLAMA_HOST_URL", "http://127.0.0.1:11434"))
# One context size and keep-alive for every call to the local model: Ollama reloads the model whenever num_ctx changes.
OLLAMA_NUM_CTX = 12288
OLLAMA_KEEP_ALIVE = "2m"   # unload soon after use: the host may share memory with other workloads
OLLAMA_MODELS = [  # offered in Setup; first is the default
    ("qwen2.5:3b", "Qwen2.5 3B: default, ~1.9 GB, fits the 12 GB server"),
    ("qwen2.5:7b", "Qwen2.5 7B: best accuracy, ~4.7 GB, too slow on a 2-core ARM server"),
    ("llama3.2:3b", "Llama 3.2 3B: alternative small model, ~2 GB"),
]

# No household is built in (F02): the owner and flatmates are created at signup and in Setup.
DEFAULT_COLORS = ["#7e5af2", "#ec4899", "#facc15", "#66ff80", "#38bdf8", "#fb923c", "#a3e635", "#f43f5e"]

# Public mode by default (F06): nothing is trusted for coming "from this machine", the session cookie is Secure and
# HSTS is sent. FLATSPLIT_PUBLIC=0 only for plain-http local development.
HOST = env("HOST", "0.0.0.0")
PORT = int(env("PORT", 8787))
PUBLIC = env_bool("PUBLIC", True)

# Defaults for the settings table; editable from the dashboard.
DEFAULT_SETTINGS = {
    "start_date": "2026-01-01",       # first day of mail to import on a fresh account
    "min_sync_gap_seconds": "120",    # network-change events fire in bursts; ignore repeats
    "ai_provider": LLM_PROVIDER,      # openai (local llama.cpp/Ollama /v1) | ollama | off (anthropic: opt-in only)
    "ollama_model": LLM_MODEL,
    "self_names": "",                 # Nebula: your name(s) as banks print them, comma separated (self-transfers)
    "member_expense_approval": "0",   # 1 = a flatmate's own expense waits as pending until the owner approves
    "recurring_notify": "0",          # Recurring: a notification (NOTIFY_BACKEND) when an item turns due soon / overdue (opt-in)
}

# Gmail search used on every sync, on top of the `after:` checkpoint.
# Broad on purpose: false positives get filtered by the parser, misses are lost.
GMAIL_QUERY = (
    '-in:spam -in:trash ('
    'category:purchases OR invoice OR receipt OR "order summary" OR "your order" OR order OR delivered OR '
    'debited OR spent OR "transaction alert" OR "payment successful" OR "payment received" OR paid OR payment OR '
    'bill OR "has been charged" OR UPI OR txn OR transaction OR recharge OR subscription OR renewal OR booking OR '
    'trip OR ride OR purchase OR INR OR Rs OR '
    # money coming in, for the personal tracker (Nebula tab)
    'credited OR deposit OR salary OR refund OR refunded OR received OR NEFT OR IMPS OR RTGS OR cashback OR '
    # recurring payments: mandates, statements and due reminders
    'mandate OR NACH OR ECS OR autopay OR "auto-debit" OR statement OR "due date" OR "next billing"'
    ')'
)

CATEGORY_RULES = [
    ("Food", ["swiggy", "zomato", "eatsure", "dominos", "domino's", "mcdonald", "kfc", "pizza", "restaurant", "cafe"]),
    ("Groceries", ["blinkit", "zepto", "instamart", "bigbasket", "dmart", "jiomart", "grocer", "milkbasket", "country delight"]),
    ("Utilities", ["bescom", "electricity", "power", "water", "gas", "airtel", "jio", "act fibernet", "broadband", "wifi", "recharge", "bbps", "indane", "bharat gas"]),
    ("Rent & Home", ["rent", "nobroker", "maintenance", "society", "urban company", "housing"]),
    ("Shopping", ["amazon", "flipkart", "myntra", "ajio", "meesho", "ikea", "nykaa"]),
    ("Transport", ["uber", "ola", "rapido", "namma yatri", "metro", "irctc", "fuel", "petrol"]),
]


def category_for(merchant: str) -> str:
    m = (merchant or "").lower()
    for cat, words in CATEGORY_RULES:
        if any(w in m for w in words):
            return cat
    return "Other"


# ---------- Nebula: the owner's personal money map ----------
# name, emoji, colour, counted, what belongs here (shown to the AI when it classifies a new payee).
# counted=False: tracked and shown, but it is not spending (moving your own money around).
SPEND_CATEGORIES = [
    ("Food & Dining",      "🍜", "#f472b6", True,  "restaurants, cafes, food delivery (Swiggy, Zomato), street food, bakeries, sweets, tea stalls"),
    ("Groceries",          "🧺", "#a3e635", True,  "supermarkets, quick commerce (Blinkit, Zepto, Instamart, BigBasket), milk, vegetables, kirana"),
    ("Shopping",           "🛍️", "#c084fc", True,  "clothes, electronics, gadgets, home goods, online marketplaces (Amazon, Flipkart, Myntra)"),
    ("Transport",          "🛺", "#38bdf8", True,  "cabs, autos, bike taxis, metro, bus, parking, tolls, vehicle service"),
    ("Fuel",               "⛽", "#0ea5e9", True,  "petrol pumps, diesel, CNG (HPCL, BPCL, Indian Oil, Shell)"),
    ("Cash & ATM",         "🏧", "#a1a1aa", True,  "ATM cash withdrawals"),
    ("Travel",             "✈️", "#22d3ee", True,  "flights, trains (IRCTC), hotels, bus and holiday bookings (Cleartrip, Goibibo, MakeMyTrip)"),
    ("Bills & Utilities",  "💡", "#facc15", True,  "electricity, water, gas, broadband, mobile recharge, DTH"),
    ("Rent & Home",        "🏠", "#fb923c", True,  "rent, deposit, brokerage, maintenance, furniture/appliance rental, home services, repairs, maid"),
    ("Subscriptions",      "🔁", "#818cf8", True,  "streaming, software, memberships, apps, cloud storage"),
    ("Entertainment",      "🎬", "#f43f5e", True,  "movies, events, concerts, gaming, outings"),
    ("Health",             "🩺", "#34d399", True,  "pharmacy, doctors, hospitals, diagnostics, gym, insurance premiums"),
    ("Personal Care",      "💈", "#f9a8d4", True,  "salon, grooming, cosmetics, spa"),
    ("Education",          "📚", "#60a5fa", True,  "courses, books, exam fees, certifications, tuition"),
    ("Gifts & Donations",  "🎁", "#fda4af", True,  "gifts, gift cards and vouchers, charity"),
    ("Fees & Charges",     "🧾", "#94a3b8", True,  "bank charges, late fees, card fees, taxes and government fees"),
    ("Money to People",    "🤝", "#fbbf24", True,  "UPI payments to an individual person's name where the purpose is unknown"),
    ("Investments",        "📈", "#2dd4bf", False, "stocks, mutual funds, SIPs, brokers (Zerodha, Groww), gold, FD, PPF"),
    ("Self Transfer",      "🔄", "#64748b", False, "moving money between your own accounts, wallets or cards, credit card bill payments"),
    ("Other",              "🪐", "#a8a29e", True,  "anything that fits nowhere else"),
]
INCOME_CATEGORIES = [
    ("Salary",             "💼", "#22c55e", True,  "salary, stipend, payroll credits from an employer"),
    ("From Flatmates",     "🏡", "#7e5af2", False, "a flatmate paying you back for shared flat expenses"),
    ("Money from People",  "🤝", "#fbbf24", True,  "money received from a person (not a flatmate, not yourself)"),
    ("Refunds & Cashback", "↩️", "#38bdf8", True,  "refunds of purchases, cashback, reversals"),
    ("Interest & Returns", "📈", "#2dd4bf", True,  "bank interest, dividends, investment redemptions"),
    ("Self Transfer",      "🔄", "#64748b", False, "money from your own other accounts or wallets"),
    ("Other Income",       "🪙", "#a8a29e", True,  "anything else that came in"),
]
SPEND_NAMES = [c[0] for c in SPEND_CATEGORIES]
INCOME_NAMES = [c[0] for c in INCOME_CATEGORIES]
NOT_SPENDING = {c[0] for c in SPEND_CATEGORIES if not c[3]}
NOT_INCOME = {c[0] for c in INCOME_CATEGORIES if not c[3]}  # From Flatmates is shown on its own line

# Flat ledger category -> a first personal category (merchant memory, rules and the AI refine it).
FLAT_TO_SPEND = {"Food": "Food & Dining", "Groceries": "Groceries", "Utilities": "Bills & Utilities",
                 "Rent & Home": "Rent & Home", "Shopping": "Shopping", "Transport": "Transport"}
# NOT_SPENDING above is the single list of categories that never count as spend (Self Transfer, Investments).

# Fast first guess from the merchant name. What you teach Nebula and the AI override these.
SPEND_RULES = [
    # Paying your own card bill is moving money; the card spends were counted already. (No bare "cred": it matched
    # shops like "Cred Avenue Snacks". money.personal_only only routes a small Dreamplug payment out of the flat
    # ledger when the alert really says card bill.)
    ("Self Transfer", ["dreamplug", "cred club", "cred.club", "credit card bill", "cc bill payment", "card bill payment",
                         "card bill", "credit card payment", "cc payment", "creditcard", "billpay card", "card billpay",
                         "self transfer", "own account", "own a/c", "to self", "self wallet", "own wallet"]),
    ("Cash & ATM", ["atm cash", "atm", "cash withdrawal", "cash wdl", "atm wdl", "nwd", "cash withdrawn"]),
    ("Investments", ["zerodha", "groww", "upstox", "kuvera", "coin by", "smallcase", "broking", "mutual fund",
                     "indmoney", "securities", "demat", "nps trust", "iccl", "nsdl", "cdsl", "sip", "systematic investment",
                     "bse star", "ppf", "fixed deposit", "recurring deposit", "sovereign gold", "digital gold",
                     "mf utility", "mfu", "paytm money", "et money", "icici prudential", "nippon india", "sbi mutual"]),
    ("Groceries", ["instamart", "blinkit", "zepto", "bigbasket", "dmart", "jiomart", "grocer", "milkbasket",
                   "country delight", "supermarket", "super market", "kirana", "ratnadeep", "provision", "general store",
                   "reliance fresh", "more retail", "spencer", "nature's basket", "licious", "freshtohome", "dunzo",
                   "big bazaar", "star bazaar", "vegetable", "fruits", "dairy", "milk"]),
    ("Food & Dining", ["swiggy", "zomato", "eatsure", "dominos", "domino's", "mcdonald", "kfc", "pizza", "restaurant",
                       "cafe", "bakery", "biryani", "idli", "dosa", "momo", "chai", "coffee", "starbucks", "burger",
                       "tea stall", "lassi", "namkeen", "snacks", "sweets", "dhaba", "eatery", "kitchen", "magicpin", "box8",
                       "faasos", "behrouz", "ovenstory", "food delivery", "foodpanda"]),
    ("Bills & Utilities", ["bescom", "electricity", "power bill", "tata power", "adani electricity", "water board", "airtel", "jio", "act fibernet", "broadband",
                           "wifi", "recharge", "bbps", "indane", "bharat gas", "tata play", "fiber", "bsnl", "vodafone", "postpaid",
                           "mahanagar gas", "igl", "mgl", "piped gas", "lpg", "bwssb", "msedcl", "tneb", "kseb", "dth",
                           "electric", "water bill", "gas bill", "dish tv", "sun direct", "hathway", "bill payment"]),
    ("Rent & Home", ["rent", "nobroker", "maintenance", "society", "urban company", "housing", "furlenco", "rentickle",
                     "rentomojo", "rentmojo", "brokerage", "ava lifestyle", "pg", "hostel", "house rent", "flat rent",
                     "room rent", "landlord", "owner rent", "rent payment", "security deposit"]),
    ("Travel", ["irctc", "cleartrip", "goibibo", "makemytrip", "indigo", "air india", "akasa", "redbus", "oyo", "airbnb",
                "booking.com", "trip.com", "resort", "hotels"]),
    ("Fuel", ["fuel", "petrol", "diesel", "hpcl", "bpcl", "iocl", "indian oil", "indianoil", "bharat petroleum",
              "hindustan petroleum", "shell", "nayara", "reliance bp", "jio-bp", "jio bp", "cng", "petrol pump", "filling station"]),
    ("Transport", ["uber", "ola", "rapido", "namma yatri", "metro", "fastag", "parking", "bmtc",
                   "quickreach", "common fleet", "motors"]),
    ("Subscriptions", ["netflix", "spotify", "prime video", "hotstar", "youtube premium", "apple.com", "google one",
                       "icloud", "chatgpt", "openai", "anthropic", "digitalocean", "adobe", "github", "jiohotstar", "zee5",
                       "sonyliv", "youtube", "microsoft", "msft", "canva", "notion", "dropbox", "audible", "google play",
                       "gaana", "jiosaavn", "subscription", "membership", "linkedin"]),
    ("Entertainment", ["bookmyshow", "pvr", "inox", "steam", "playstation", "district"]),
    ("Health", ["pharmacy", "medical", "apollo", "medplus", "1mg", "pharmeasy", "hospital", "clinic", "diagnostic",
                "cult.fit", "netmeds"]),
    ("Shopping", ["amazon", "flipkart", "myntra", "ajio", "meesho", "ikea", "nykaa", "croma", "reliance digital",
                  "decathlon", "spares", "adani digital"]),
    ("Gifts & Donations", ["woohoo", "gift card", "giftcard", "gyftr", "qwikcilver", "donation", "charity", "ketto"]),
    ("Fees & Charges", ["annual fee", "late fee", "gst on", "penalty", "charges"]),
]
INCOME_RULES = [
    ("Salary", ["salary", "payroll", "stipend"]),
    ("Refunds & Cashback", ["refund", "cashback", "reversal", "reversed", "chargeback"]),
    ("Interest & Returns", ["interest", "dividend", "redemption", "int.pd", "int pd"]),
]


_RULE_RE_CACHE = {}


def _compiled_rules(direction):
    """(category, [(short-word-with-spaces | None, compiled regex | None)]) per direction, built once."""
    got = _RULE_RE_CACHE.get(direction)
    if got is None:
        got = [(cat, [(f" {w} ", None) if len(w) <= 4 else (None, re.compile(r"(?<![a-z])" + re.escape(w)))
                      for w in words]) for cat, words in (SPEND_RULES if direction == "out" else INCOME_RULES)]
        _RULE_RE_CACHE[direction] = got
    return got


def rule_category(text: str, direction: str = "out"):
    """First keyword match, or None."""
    m = f" {(text or '').lower()} "
    for cat, words in _compiled_rules("out" if direction == "out" else "in"):
        # Short words match whole words; longer ones must start a word ("swiggy" in "swiggyinstamart" yes,
        # "power" inside "superpowers" no).
        if any((short in m) if short else rx.search(m) for short, rx in words):
            return cat
    return None


def category_meta(name, direction="out"):
    for n, emoji, color, counted, _ in (SPEND_CATEGORIES if direction == "out" else INCOME_CATEGORIES):
        if n == name:
            return {"name": n, "emoji": emoji, "color": color, "counted": counted}
    return {"name": name, "emoji": "🪐", "color": "#a8a29e", "counted": True}
