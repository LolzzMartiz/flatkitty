"""Gmail API access: browser OAuth from the dashboard, token storage, silent refresh, message fetch.

Tokens live in secrets/tokens/<email>.json (chmod 600). google-auth refreshes the short-lived
access token from the refresh token on every run; the refreshed token is written back. Google
only issues long-lived refresh tokens when the OAuth consent screen is "In production" - in
"Testing" they expire after 7 days, which the setup guide covers.
"""
import base64
import json
import os
import secrets
import time

from . import config


def __getattr__(name):
    """The Google client libraries cost ~0.1 s and ~15 MB to import and are only needed when Gmail is used (feature flag
    off by default), so they load on first use. `gmail_client.RefreshError` still works in except clauses."""
    if name == "RefreshError":
        from google.auth.exceptions import RefreshError
        return RefreshError
    raise AttributeError(name)


# Loopback redirect over plain http is how Google's desktop OAuth works; oauthlib needs this
# flag to accept a non-https redirect. The redirect never leaves the machine.
os.environ.setdefault("OAUTHLIB_INSECURE_TRANSPORT", "1")

_pending = {}  # state -> (Flow, created_at)
RETRIES = 3  # googleapiclient retries 429 / 5xx / rate-limit 403 / socket timeouts with exponential backoff


def _write_private(path, text):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)


def client_configured():
    return config.GOOGLE_CLIENT_FILE.exists()


def save_client_file(raw: bytes):
    data = json.loads(raw)
    kind = next(iter(data), None)
    if kind not in ("installed", "web"):
        raise ValueError("Not an OAuth client JSON (expected an 'installed' or 'web' key).")
    if kind == "web":
        raise ValueError("This is a 'Web application' client. Create a 'Desktop app' client instead (step 4).")
    _write_private(config.GOOGLE_CLIENT_FILE, json.dumps(data))


def start_auth(redirect_uri: str) -> str:
    from google_auth_oauthlib.flow import Flow
    flow = Flow.from_client_secrets_file(str(config.GOOGLE_CLIENT_FILE), scopes=config.GMAIL_SCOPES,
                                         redirect_uri=redirect_uri)
    state = secrets.token_urlsafe(24)
    url, _ = flow.authorization_url(access_type="offline", prompt="consent select_account",
                                    include_granted_scopes="true", state=state)
    now = time.time()
    for k in [k for k, (_, t) in _pending.items() if now - t > 900]:
        _pending.pop(k, None)
    _pending[state] = (flow, now)
    return url


def finish_auth(state: str, authorization_response: str) -> str:
    """Exchange the code, store the token, return the connected email address."""
    entry = _pending.pop(state, None)
    if not entry:
        raise ValueError("Sign-in session expired or unknown. Start again from the Setup page.")
    flow, _ = entry
    flow.fetch_token(authorization_response=authorization_response)
    creds = flow.credentials
    if not creds.refresh_token:
        raise ValueError("Google returned no refresh token. Remove the app's access at "
                         "myaccount.google.com/permissions and connect again.")
    from googleapiclient.discovery import build
    email = build("gmail", "v1", credentials=creds, cache_discovery=False) \
        .users().getProfile(userId="me").execute()["emailAddress"]
    _write_private(config.TOKEN_DIR / f"{email}.json", creds.to_json())
    return email


def _timeout_request():
    """Token refresh with a 20 s timeout instead of google-auth's 120 s: on a dark wake the machine sleeps again within
    seconds, and a long-pending refresh is what left runs frozen for hours."""
    from google.auth.transport.requests import Request

    class _TimeoutRequest(Request):
        def __call__(self, url, method="GET", body=None, headers=None, timeout=20, **kwargs):
            return super().__call__(url, method, body, headers, timeout, **kwargs)
    return _TimeoutRequest()


def credentials_for(email: str):
    from google.oauth2.credentials import Credentials
    path = config.TOKEN_DIR / f"{email}.json"
    creds = Credentials.from_authorized_user_info(json.loads(path.read_text()), config.GMAIL_SCOPES)
    if not creds.valid:
        creds.refresh(_timeout_request())  # raises RefreshError when revoked/expired -> needs reconnect
        _write_private(path, creds.to_json())
    return creds


def remove_account(email: str):
    (config.TOKEN_DIR / f"{email}.json").unlink(missing_ok=True)


def service(email: str):
    from googleapiclient.discovery import build
    return build("gmail", "v1", credentials=credentials_for(email), cache_discovery=False)


def list_message_ids(svc, after_epoch: int, query: str):
    q = f"after:{after_epoch} {query}"
    req = svc.users().messages().list(userId="me", q=q, maxResults=500)
    while req is not None:
        resp = req.execute(num_retries=RETRIES)
        for m in resp.get("messages", []):
            yield m["id"]
        req = svc.users().messages().list_next(req, resp)


def get_message(svc, msg_id: str) -> dict:
    """Return {id, internal_ms, sender, subject, date, text, html}."""
    m = svc.users().messages().get(userId="me", id=msg_id, format="full").execute(num_retries=RETRIES)
    raw_headers = m["payload"].get("headers", [])
    headers = {h["name"].lower(): h["value"] for h in raw_headers}
    texts, htmls, atts = [], [], []

    def walk(part):
        mime = part.get("mimeType", "")
        body = part.get("body", {})
        if part.get("filename") and body.get("attachmentId"):
            atts.append({"filename": part["filename"], "mime": mime, "attachment_id": body["attachmentId"],
                         "size": body.get("size", 0)})
        data = body.get("data")
        if data and mime in ("text/plain", "text/html"):
            body = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")
            (texts if mime == "text/plain" else htmls).append(body)
        for p in part.get("parts", []) or []:
            walk(p)

    walk(m["payload"])
    out = {"id": msg_id, "internal_ms": int(m.get("internalDate", 0)),
           "sender": headers.get("from", ""), "subject": headers.get("subject", ""),
           "message_id": headers.get("message-id", ""), "channel": "gmail",  # RFC id: dedup across accounts
           "text": "\n".join(texts), "html": "\n".join(htmls), "attachments": atts, "labels": m.get("labelIds", [])}
    auth = gmail_auth(raw_headers)
    if auth is not None:
        out["auth"] = auth
    return out


def gmail_auth(raw_headers):
    """Google's own verdict: the first Authentication-Results header whose authserv-id is mx.google.com (Google adds
    it on top; one further down could have been written by the sender). None when there is none (legacy trust)."""
    from . import ingest_guard
    for h in raw_headers:
        if h.get("name", "").lower() == "authentication-results":
            parsed = ingest_guard.parse_auth_results(h.get("value", ""))
            if parsed["authserv"] == "mx.google.com":
                return parsed
    return None


__all__ = ["RefreshError"]  # noqa: F822  (provided by the module __getattr__)
