"""Monzo -> Sure bridge.

Reads the owner's own Monzo accounts through the Monzo Developer API (a confidential
client created at developers.monzo.com) and writes them into Sure through its API:

- transactions, keyed by Monzo transaction id (Sure `source=monzo`, `external_id`), so a
  re-run never duplicates; pending amounts that change on settlement are patched;
  declined ones are removed;
- pot transfers, mirrored into the Sure account mapped to the pot, so Sure pairs the two
  legs as a transfer;
- a balance update (Sure valuation) when Sure's balance drifts from Monzo's, which covers
  pot interest and any history older than Monzo's 90-day API window;
- optionally, Monzo payments to and from Trading 212 that are not Stocks ISA deposits or
  withdrawals (read with a Stocks ISA API key), mirrored into the Sure account of the
  Cash ISA, which has no API of its own.

Monzo hands out full history only during the 5 minutes after the owner approves access in
the Monzo app, then the last 90 days. Approval must be repeated every 90 days; the bridge
then reports sure_monzo_authorized 0 and the UI shows "Reconnect".

State (tokens, the fetched Monzo transactions and what was written to Sure) lives in
SQLite on the pod's volume. UI on :8080 (behind Tiny Auth), metrics on :9102.
"""

import base64
import datetime as dt
import hashlib
import html
import json
import os
import secrets
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CLIENT_ID = os.environ["MONZO_CLIENT_ID"]
CLIENT_SECRET = os.environ["MONZO_CLIENT_SECRET"]
REDIRECT_URI = os.environ["MONZO_REDIRECT_URI"]
MONZO_API = os.environ.get("MONZO_API_URL", "https://api.monzo.com")
MONZO_AUTH = os.environ.get("MONZO_AUTH_URL", "https://auth.monzo.com")
SURE_URL = os.environ["SURE_URL"].rstrip("/")
# Sure answers only to its public host (ALLOWED_HOSTS), so in-cluster calls send it.
SURE_HOST = os.environ.get("SURE_HOST", "")
SURE_API_KEY = os.environ["SURE_API_KEY"]
DB_PATH = os.environ.get("DB_PATH", "/data/bridge.db")
SYNC_SECONDS = int(os.environ.get("SYNC_SECONDS", "900"))
UI_PORT = int(os.environ.get("UI_PORT", "8080"))
METRICS_PORT = int(os.environ.get("METRICS_PORT", "9102"))
# Optional, read-only Trading 212 API key of the Stocks ISA (the API covers only Invest and
# Stocks ISA accounts). Without it the Cash ISA split is off.
T212_API_KEY = os.environ.get("T212_API_KEY", "")
T212_API_SECRET = os.environ.get("T212_API_SECRET", "")
T212_API = os.environ.get("T212_API_URL", "https://live.trading212.com/api/v0")
# Optional Amex feed: GetBankFeed's Google Sheet (id below), read with a Google service
# account (JSON key) the sheet is shared with as a viewer. Without both, it is off.
AMEX_SHEET_ID = os.environ.get("AMEX_SHEET_ID", "")
GOOGLE_SERVICE_ACCOUNT = os.environ.get("GOOGLE_SERVICE_ACCOUNT", "")
SHEETS_API = os.environ.get("SHEETS_API_URL", "https://sheets.googleapis.com/v4/spreadsheets")

PAGE = 100
# Pending card payments settle, and can change amount, within days; re-read this far back
# every cycle, and the whole 90-day API window once a day.
RECENT_DAYS = 14
WINDOW_DAYS = 89
# Full-history reads go in windows this long; a longer since..before range is refused.
HISTORY_DAYS = 30
# After the OAuth callback, poll for the in-app approval this often, for this long.
APPROVAL_POLL_SECONDS = 5
APPROVAL_POLL_WINDOW = 15 * 60
# Sure recomputes balances asynchronously; compare them only this long after a write.
SETTLE_SECONDS = 600
# Trading 212: re-read the Stocks ISA cash history at most this often (its history
# endpoints allow 6 requests a minute); a Monzo payment matches a Stocks ISA movement of
# the same amount within this many days; a payment younger than the hold is not classified
# yet, because Trading 212 can list a deposit a while after Monzo sends it.
T212_REFRESH_SECONDS = 3600
T212_MATCH_DAYS = 4
T212_HOLD_SECONDS = 2 * 3600
CASH_ISA = "t212_cash_isa"
AMEX = "amex_getbankfeed"
# Sure tag on both sides of a payment between two of the owner's Monzo accounts.
INTERNAL_TAG = "Monzo transfer"

wake = threading.Event()
heartbeat = {"at": time.time()}


def log(msg):
    print(f"[sure-monzo] {msg}", flush=True)


# --- storage -------------------------------------------------------------------------


class Store:
    def __init__(self, path):
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS monzo_tx (
                id TEXT PRIMARY KEY, account_id TEXT NOT NULL, created TEXT NOT NULL,
                body TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS monzo_tx_account ON monzo_tx (account_id, created);
            CREATE TABLE IF NOT EXISTS mapping (
                monzo_id TEXT PRIMARY KEY, sure_account_id TEXT NOT NULL);
            -- One row per Sure entry written. sure_id NULL: deleted in Sure by the user,
            -- left alone from then on.
            CREATE TABLE IF NOT EXISTS pushed (
                key TEXT PRIMARY KEY, sure_id TEXT, amount TEXT NOT NULL, date TEXT NOT NULL);
            """
        )

    def get(self, key, default=None):
        with self.lock:
            row = self.db.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, key, value):
        with self.lock:
            self.db.execute(
                "INSERT INTO kv (key, value) VALUES (?, ?) "
                "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                (key, json.dumps(value)),
            )

    def delete(self, key):
        with self.lock:
            self.db.execute("DELETE FROM kv WHERE key = ?", (key,))

    def save_transactions(self, txs):
        with self.lock:
            self.db.execute("BEGIN")
            self.db.executemany(
                "INSERT INTO monzo_tx (id, account_id, created, body) VALUES (?, ?, ?, ?) "
                "ON CONFLICT (id) DO UPDATE SET body = excluded.body",
                [(t["id"], t["account_id"], t["created"], json.dumps(t)) for t in txs],
            )
            self.db.execute("COMMIT")

    def transactions(self, account_id):
        with self.lock:
            rows = self.db.execute(
                "SELECT body FROM monzo_tx WHERE account_id = ? ORDER BY created", (account_id,)
            ).fetchall()
        return [json.loads(r[0]) for r in rows]

    def count_transactions(self, account_id):
        with self.lock:
            return self.db.execute(
                "SELECT count(*) FROM monzo_tx WHERE account_id = ?", (account_id,)
            ).fetchone()[0]

    def mapping(self):
        with self.lock:
            return dict(self.db.execute("SELECT monzo_id, sure_account_id FROM mapping"))

    def set_mapping(self, mapping):
        with self.lock:
            self.db.execute("BEGIN")
            self.db.execute("DELETE FROM mapping")
            self.db.executemany("INSERT INTO mapping VALUES (?, ?)", mapping.items())
            self.db.execute("COMMIT")

    def pushed(self, key):
        with self.lock:
            row = self.db.execute(
                "SELECT sure_id, amount, date FROM pushed WHERE key = ?", (key,)
            ).fetchone()
        return {"sure_id": row[0], "amount": row[1], "date": row[2]} if row else None

    def set_pushed(self, key, sure_id, amount, date):
        with self.lock:
            self.db.execute(
                "INSERT INTO pushed VALUES (?, ?, ?, ?) ON CONFLICT (key) DO UPDATE SET "
                "sure_id = excluded.sure_id, amount = excluded.amount, date = excluded.date",
                (key, sure_id, amount, date),
            )

    def drop_pushed(self, key):
        with self.lock:
            self.db.execute("DELETE FROM pushed WHERE key = ?", (key,))

    def pushed_keys(self, prefix):
        """(key, date) of everything written under a key prefix."""
        with self.lock:
            return self.db.execute(
                "SELECT key, date FROM pushed WHERE key >= ? AND key < ?", (prefix, prefix + "\uffff")
            ).fetchall()


store = None


# --- HTTP clients --------------------------------------------------------------------


class ApiError(Exception):
    def __init__(self, status, code="", message=""):
        super().__init__(f"HTTP {status} {code} {message}".strip())
        self.status = status
        self.code = code


def request(method, url, headers=None, data=None, timeout=60):
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            body = {}
        code = body.get("code") or body.get("error") or ""
        raise ApiError(e.code, str(code), str(body.get("message", ""))[:200]) from None
    return json.loads(raw) if raw else {}


def token_request(form):
    return request(
        "POST",
        f"{MONZO_API}/oauth2/token",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data=urllib.parse.urlencode(form).encode(),
    )


def save_tokens(resp):
    store.set(
        "tokens",
        {
            "access_token": resp["access_token"],
            "refresh_token": resp.get("refresh_token"),
            "expires_at": time.time() + int(resp.get("expires_in", 21600)),
        },
    )


def refresh_tokens():
    tokens = store.get("tokens")
    if not tokens or not tokens.get("refresh_token"):
        raise ApiError(401, "no_refresh_token")
    resp = token_request(
        {
            "grant_type": "refresh_token",
            "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET,
            "refresh_token": tokens["refresh_token"],
        }
    )
    # A refresh token works once: store its successor before anything else can fail.
    save_tokens(resp)
    log("refreshed Monzo access token")


def monzo(path, params=None):
    tokens = store.get("tokens")
    if not tokens:
        raise ApiError(401, "not_connected")
    if tokens["expires_at"] - 300 < time.time():
        refresh_tokens()
    url = f"{MONZO_API}{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params, doseq=True)
    for attempt in (1, 2):
        token = store.get("tokens")["access_token"]
        try:
            return request("GET", url, headers={"Authorization": f"Bearer {token}"})
        except ApiError as e:
            if e.status == 401 and attempt == 1:
                refresh_tokens()
                continue
            raise


def sure(method, path, body=None, params=None):
    url = f"{SURE_URL}{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    headers = {"X-Api-Key": SURE_API_KEY, "Accept": "application/json"}
    if SURE_HOST:
        headers["Host"] = SURE_HOST
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode()
    return request(method, url, headers=headers, data=data)


# --- mapping Monzo onto Sure ---------------------------------------------------------


def _last_sunday(year, month):
    day = (dt.date(year + month // 12, month % 12 + 1, 1)) - dt.timedelta(days=1)
    return day - dt.timedelta(days=(day.weekday() + 1) % 7)


def london_date(ts):
    """Date in Europe/London of an RFC 3339 timestamp (BST: last Sunday of March to last
    Sunday of October, 01:00 UTC). The image has no tz database."""
    t = dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(dt.timezone.utc)
    utc = dt.timezone.utc
    bst_start = dt.datetime.combine(_last_sunday(t.year, 3), dt.time(1), utc)
    bst_end = dt.datetime.combine(_last_sunday(t.year, 10), dt.time(1), utc)
    offset = 1 if bst_start <= t < bst_end else 0
    return (t + dt.timedelta(hours=offset)).date().isoformat()


def today():
    return london_date(dt.datetime.now(dt.timezone.utc).isoformat())


def pounds(minor):
    return str((Decimal(minor) / 100).quantize(Decimal("0.01")))


def entry_for(tx, pots):
    """The Sure transaction for a Monzo one, or None if it should not exist in Sure.
    Sure stores expenses as positive amounts; Monzo debits are negative."""
    if tx.get("decline_reason") or not tx.get("amount"):
        return None
    pot_id = (tx.get("metadata") or {}).get("pot_id")
    if pot_id:
        pot = pots.get(pot_id, {}).get("name", "pot")
        name = f"Transfer to {pot}" if tx["amount"] < 0 else f"Transfer from {pot}"
    else:
        merchant = tx.get("merchant")
        counterparty = tx.get("counterparty") or {}
        name = (
            (merchant.get("name") if isinstance(merchant, dict) else None)
            or counterparty.get("name")
            or tx.get("description")
            or "Monzo transaction"
        )
    notes = []
    if tx.get("notes"):
        notes.append(tx["notes"])
    local_currency = tx.get("local_currency")
    if local_currency and local_currency != tx.get("currency"):
        notes.append(f"Paid {pounds(abs(tx.get('local_amount', 0)))} {local_currency}")
    return {
        "amount": pounds(-tx["amount"]),
        "date": london_date(tx["created"]),
        "name": name,
        "currency": tx.get("currency", "GBP"),
        "notes": "\n".join(notes) or None,
        "pot_id": pot_id,
    }


class Writer:
    def __init__(self):
        self.writes = 0

    def push(self, key, sure_account, external_id, entry, source="monzo"):
        row = store.pushed(key)
        if entry is None:
            if row and row["sure_id"]:
                try:
                    sure("DELETE", f"/api/v1/transactions/{row['sure_id']}")
                except ApiError as e:
                    if e.status != 404:
                        raise
                self.writes += 1
            if row:
                store.drop_pushed(key)
            return
        if row is None:
            body = {
                "transaction": {
                    "account_id": sure_account,
                    "date": entry["date"],
                    "amount": entry["amount"],
                    "name": entry["name"],
                    "currency": entry["currency"],
                    "source": source,
                    "external_id": external_id,
                }
            }
            if entry["notes"]:
                body["transaction"]["notes"] = entry["notes"]
            try:
                resp = sure("POST", "/api/v1/transactions", body)
            except ApiError as e:
                # One transaction Sure refuses must not stall the rest; it is retried
                # every cycle and logged each time.
                if e.status != 422:
                    raise
                log(f"Sure refused {external_id}: {e}")
                return
            store.set_pushed(key, resp["id"], entry["amount"], entry["date"])
            self.writes += 1
            return
        if row["sure_id"] is None:
            return
        if (row["amount"], row["date"]) != (entry["amount"], entry["date"]):
            try:
                sure(
                    "PATCH",
                    f"/api/v1/transactions/{row['sure_id']}",
                    {"transaction": {"amount": entry["amount"], "date": entry["date"]}},
                )
            except ApiError as e:
                if e.status != 404:
                    raise
                store.set_pushed(key, None, entry["amount"], entry["date"])
                return
            store.set_pushed(key, row["sure_id"], entry["amount"], entry["date"])
            self.writes += 1


def pots_by_id():
    pots = {}
    for account in store.get("accounts", []):
        for pot in store.get(f"pots:{account['id']}", []):
            pots[pot["id"]] = pot
    return pots


def push_all():
    """Write every fetched Monzo transaction of a mapped account into Sure."""
    mapping = store.mapping()
    pots = pots_by_id()
    writer = Writer()
    for account in store.get("accounts", []):
        target = mapping.get(account["id"])
        if not target:
            continue
        for tx in store.transactions(account["id"]):
            entry = entry_for(tx, pots)
            # Keys carry the Sure account, so remapping writes fresh copies there.
            writer.push(f"{target}:{tx['id']}", target, tx["id"], entry)
            pot_target = mapping.get(entry["pot_id"]) if entry and entry["pot_id"] else None
            if pot_target:
                mirror = dict(entry, amount=pounds(-Decimal(entry["amount"]) * 100))
                writer.push(f"{pot_target}:{tx['id']}:pot", pot_target, f"{tx['id']}:pot", mirror)
    push_cash_isa(writer, mapping, pots)
    tag_internal(mapping)
    if writer.writes:
        store.set("last_write_at", time.time())
        log(f"wrote {writer.writes} change(s) to Sure")
    return writer.writes


def internal_tag_id():
    tag = store.get("internal_tag_id")
    if not tag:
        tags = sure("GET", "/api/v1/tags")
        tag = next((t["id"] for t in tags if t["name"] == INTERNAL_TAG), None)
        tag = tag or sure("POST", "/api/v1/tags", {"tag": {"name": INTERNAL_TAG}})["id"]
        store.set("internal_tag_id", tag)
    return tag


def tag_internal(mapping):
    """Tag each side of a payment between two of the owner's mapped Monzo accounts
    (personal <-> joint). Each side comes from its own account's feed, so nothing ties
    them together in Sure; the sure-transfers job pairs the tagged legs as a transfer."""
    own = {a["id"] for a in store.get("accounts", [])}
    tagged = set(store.get("internal_tagged", []))
    done = 0
    for account in store.get("accounts", []):
        target = mapping.get(account["id"])
        if not target:
            continue
        for tx in store.transactions(account["id"]):
            other = (tx.get("counterparty") or {}).get("account_id")
            if other not in own or other == account["id"] or not mapping.get(other):
                continue
            key = f"{target}:{tx['id']}"
            row = store.pushed(key)
            if key in tagged or not row or not row["sure_id"]:
                continue
            path = f"/api/v1/transactions/{row['sure_id']}"
            try:
                tags = [t["id"] for t in sure("GET", path).get("tags") or []]
                tag = internal_tag_id()
                if tag not in tags:
                    sure("PATCH", path, {"transaction": {"tag_ids": tags + [tag]}})
            except ApiError as e:
                if e.status == 422:
                    store.delete("internal_tag_id")  # the tag was deleted in Sure
                if e.status != 404:
                    raise
            tagged.add(key)
            done += 1
    if done:
        store.set("internal_tagged", sorted(tagged))
        log(f"tagged {done} Monzo-to-Monzo transfer leg(s)")


def t212_movements():
    """Stocks ISA deposits and withdrawals, or None when unknown (no key, or the API
    failed with nothing cached): without them no payment may be reclassified."""
    if not T212_API_KEY:
        return None
    cached = store.get("t212_movements")
    if cached is not None and time.time() - store.get("t212_fetched_at", 0) < T212_REFRESH_SECONDS:
        return cached
    auth = "Basic " + base64.b64encode(f"{T212_API_KEY}:{T212_API_SECRET}".encode()).decode()
    items, path = [], "/equity/history/transactions?limit=50"
    try:
        while path:
            data = request("GET", T212_API + path.removeprefix("/api/v0"), headers={"Authorization": auth})
            items += data.get("items") or []
            path = data.get("nextPagePath")
            if path:
                time.sleep(11)
    except ApiError as e:
        log(f"Trading 212 history failed: {e}")
        store.set("t212_error", str(e)[:200])
        return cached
    moves = [
        {
            "type": item["type"],
            "pennies": round(abs(float(item["amount"])) * 100),
            "date": london_date(item["dateTime"]),
        }
        for item in items
        if item.get("type") in ("DEPOSIT", "WITHDRAW")
    ]
    store.set("t212_movements", moves)
    store.set("t212_fetched_at", time.time())
    store.set("t212_error", "")
    return moves


def is_trading212(tx):
    counterparty = (tx.get("counterparty") or {}).get("name") or ""
    merchant = tx.get("merchant") if isinstance(tx.get("merchant"), dict) else {}
    name = f"{counterparty} {(merchant or {}).get('name') or ''}".lower()
    return "trading 212" in name or "trading212" in name or "twoonetwo" in name


def split_trading212(txs, moves):
    """Monzo Trading 212 payments -> "stocks" (matches a Stocks ISA movement), "cash"
    (matches none, so the Cash ISA) or "pending" (too recent to tell). Oldest first, each
    Stocks ISA movement used once, the closest date winning."""
    pool = list(moves)
    result = {}
    for tx in sorted(txs, key=lambda t: t["created"]):
        kind = "DEPOSIT" if tx["amount"] < 0 else "WITHDRAW"
        day = dt.date.fromisoformat(london_date(tx["created"]))
        candidates = [
            m
            for m in pool
            if m["type"] == kind
            and m["pennies"] == abs(tx["amount"])
            and abs((dt.date.fromisoformat(m["date"]) - day).days) <= T212_MATCH_DAYS
        ]
        if candidates:
            best = min(candidates, key=lambda m: abs((dt.date.fromisoformat(m["date"]) - day).days))
            pool.remove(best)
            result[tx["id"]] = "stocks"
        else:
            created = dt.datetime.fromisoformat(tx["created"].replace("Z", "+00:00")).timestamp()
            result[tx["id"]] = "pending" if time.time() - created < T212_HOLD_SECONDS else "cash"
    return result


def push_cash_isa(writer, mapping, pots):
    """Mirror Cash ISA payments into its Sure account, so Sure pairs them as transfers."""
    target = mapping.get(CASH_ISA)
    if not target:
        return
    moves = t212_movements()
    if moves is None:
        return
    txs = []
    for account in store.get("accounts", []):
        if mapping.get(account["id"]):
            txs += [
                t
                for t in store.transactions(account["id"])
                if is_trading212(t) and entry_for(t, pots)
            ]
    split = split_trading212(txs, moves)
    store.set("t212_split", {k: sum(1 for v in split.values() if v == k) for k in ("cash", "stocks", "pending")})
    for tx in txs:
        verdict = split[tx["id"]]
        if verdict == "pending":
            continue
        entry = None
        if verdict == "cash":
            entry = dict(
                entry_for(tx, pots),
                amount=pounds(tx["amount"]),
                name="Deposit from Monzo" if tx["amount"] < 0 else "Withdrawal to Monzo",
                notes=None,
            )
        writer.push(f"{target}:{tx['id']}:t212", target, f"{tx['id']}:t212", entry)


# --- Amex through GetBankFeed --------------------------------------------------------


def _der(buf, i):
    """One DER element at buf[i]: (tag, value, index after it)."""
    tag, length = buf[i], buf[i + 1]
    i += 2
    if length & 0x80:
        size = length & 0x7F
        length = int.from_bytes(buf[i : i + size], "big")
        i += size
    return tag, buf[i : i + length], i + length


def rsa_private_key(pem):
    """(n, d) of a PKCS#8 RSA key: the stdlib has no RSA, and a JWT needs only these."""
    body = "".join(line for line in pem.strip().splitlines() if "-----" not in line)
    _, info, _ = _der(base64.b64decode(body), 0)
    _, _, i = _der(info, 0)  # version
    _, _, i = _der(info, i)  # algorithm
    _, octets, _ = _der(info, i)
    _, rsa, _ = _der(octets, 0)
    ints, i = [], 0
    while len(ints) < 4:
        _, value, i = _der(rsa, i)
        ints.append(int.from_bytes(value, "big"))
    return ints[1], ints[3]  # version, n, e, d


def rs256(message, n, d):
    digest = hashlib.sha256(message).digest()
    prefix = bytes.fromhex("3031300d060960864801650304020105000420")  # DigestInfo, SHA-256
    size = (n.bit_length() + 7) // 8
    encoded = b"\x00\x01" + b"\xff" * (size - len(prefix) - len(digest) - 3) + b"\x00" + prefix + digest
    return pow(int.from_bytes(encoded, "big"), d, n).to_bytes(size, "big")


google_token = {"value": None, "expires_at": 0}


def google_access_token():
    if google_token["value"] and google_token["expires_at"] - 120 > time.time():
        return google_token["value"]
    account = json.loads(GOOGLE_SERVICE_ACCOUNT)
    b64 = lambda raw: base64.urlsafe_b64encode(raw).rstrip(b"=")  # noqa: E731
    now = int(time.time())
    claims = {
        "iss": account["client_email"],
        "scope": "https://www.googleapis.com/auth/spreadsheets.readonly",
        "aud": account["token_uri"],
        "iat": now,
        "exp": now + 3600,
    }
    unsigned = b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode()) + b"." + b64(json.dumps(claims).encode())
    jwt = unsigned + b"." + b64(rs256(unsigned, *rsa_private_key(account["private_key"])))
    resp = request(
        "POST",
        account["token_uri"],
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data=urllib.parse.urlencode(
            {"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": jwt.decode()}
        ).encode(),
    )
    google_token.update(value=resp["access_token"], expires_at=now + int(resp.get("expires_in", 3600)))
    return google_token["value"]


def sheet_values(title):
    query = urllib.parse.urlencode(
        {"valueRenderOption": "UNFORMATTED_VALUE", "dateTimeRenderOption": "FORMATTED_STRING"}
    )
    url = f"{SHEETS_API}/{AMEX_SHEET_ID}/values/{urllib.parse.quote(title)}?{query}"
    return request("GET", url, headers={"Authorization": f"Bearer {google_access_token()}"}).get("values") or []


def london_epoch(text):
    """Epoch of a GetBankFeed "dd/mm/yyyy HH:MM" timestamp, which is London time."""
    local = dt.datetime.strptime(text, "%d/%m/%Y %H:%M").replace(tzinfo=dt.timezone.utc)
    as_bst = local - dt.timedelta(hours=1)
    bst_start = dt.datetime.combine(_last_sunday(local.year, 3), dt.time(1), dt.timezone.utc)
    bst_end = dt.datetime.combine(_last_sunday(local.year, 10), dt.time(1), dt.timezone.utc)
    return (as_bst if bst_start <= as_bst < bst_end else local).timestamp()


def amount_of(value):
    return Decimal(str(value)).quantize(Decimal("0.01")) if value not in ("", None) else None


def read_amex():
    """The Amex tab's rows and its Summary line. GetBankFeed names the tab after the card;
    the first tab starting "Amex" is the card."""
    meta = request(
        "GET",
        f"{SHEETS_API}/{AMEX_SHEET_ID}?fields=sheets.properties.title",
        headers={"Authorization": f"Bearer {google_access_token()}"},
    )
    titles = [s["properties"]["title"] for s in meta.get("sheets", [])]
    tab = next((t for t in titles if t.lower().startswith("amex")), None)
    if not tab:
        raise ApiError(404, "no_amex_tab", f"no Amex tab in {titles}")
    rows = []
    seen = {}
    for row in sheet_values(tab)[1:]:
        row = list(row) + [""] * (6 - len(row))
        date, description, _, money_out, money_in = row[:5]
        out, into = amount_of(money_out), amount_of(money_in)
        if not date or (out is None and into is None):
            continue
        # No row id in the sheet: identical rows (two equal charges on one day) are told
        # apart by how many of them came before.
        base = hashlib.sha1(f"{date}|{description}|{out}|{into}".encode()).hexdigest()[:16]
        seen[base] = seen.get(base, 0) + 1
        day = dt.datetime.strptime(str(date), "%d/%m/%Y").date().isoformat()
        rows.append(
            {
                "key": f"amex:{base}:{seen[base]}",
                "entry": {
                    # Sure: spending positive, money in (payments, refunds) negative.
                    "amount": str(out if out is not None else -into),
                    "date": day,
                    "name": str(description).strip() or "Amex transaction",
                    "currency": "GBP",
                    "notes": None,
                },
            }
        )
    summary = next((r for r in sheet_values("Summary") if r and r[0] == tab), None)
    return rows, summary


def amex_cycle():
    """Write the Amex tab into the Sure account mapped to it, drop rows GetBankFeed
    removed, and keep Sure's balance at the sheet's."""
    if not (AMEX_SHEET_ID and GOOGLE_SERVICE_ACCOUNT):
        return
    rows, summary = read_amex()
    store.set("amex_read_at", time.time())
    store.set("amex_rows", len(rows))
    if summary and len(summary) >= 6:
        store.set("amex_summary", {"balance": summary[2], "synced": summary[3], "expires": summary[4], "status": summary[5]})
        try:
            store.set("amex_synced_at", london_epoch(str(summary[3])))
        except ValueError:
            pass
    target = store.mapping().get(AMEX)
    if not target:
        return
    writer = Writer()
    keys = set()
    for row in rows:
        key = f"{target}:{row['key']}"
        keys.add(key)
        writer.push(key, target, row["key"], row["entry"], source="getbankfeed")
    if rows:
        first = min(r["entry"]["date"] for r in rows)
        for key, day in store.pushed_keys(f"{target}:amex:"):
            if key not in keys and day >= first:
                writer.push(key, target, None, None)
    if writer.writes:
        store.set("last_write_at", time.time())
        log(f"Amex: wrote {writer.writes} change(s) to Sure")
    elif summary and time.time() - store.get("last_write_at", 0) >= SETTLE_SECONDS:
        # Sure keeps a card's balance as the amount owed; the sheet shows it negative.
        owed = int((-Decimal(str(summary[2])) * 100).quantize(Decimal("1")))
        current = sure("GET", f"/api/v1/accounts/{target}")["balance_cents"]
        if current != owed:
            sure(
                "POST",
                "/api/v1/valuations",
                {
                    "valuation": {"account_id": target, "amount": pounds(owed), "date": today(), "notes": "Balance from GetBankFeed"},
                    "upsert": True,
                },
            )
            store.set("last_write_at", time.time())
            log(f"Amex balance: Sure {pounds(current)}, GetBankFeed {pounds(owed)}; updated")


def reconcile():
    """Record Monzo's balance in Sure where Sure's own figure differs."""
    if time.time() - store.get("last_write_at", 0) < SETTLE_SECONDS:
        return
    mapping = store.mapping()
    pots = pots_by_id()
    wrote = False
    for monzo_id, sure_account in mapping.items():
        if monzo_id.startswith("pot_"):
            pot = pots.get(monzo_id)
            if not pot or pot.get("deleted"):
                continue
            balance = pot["balance"]
        elif monzo_id.startswith("acc_"):
            balance = monzo("/balance", {"account_id": monzo_id})["balance"]
        else:
            # The Cash ISA and Amex: not Monzo's to know (amex_cycle keeps Amex's).
            continue
        current = sure("GET", f"/api/v1/accounts/{sure_account}")["balance_cents"]
        if current == balance:
            continue
        sure(
            "POST",
            "/api/v1/valuations",
            {
                "valuation": {
                    "account_id": sure_account,
                    "amount": pounds(balance),
                    "date": today(),
                    "notes": "Balance from Monzo",
                },
                "upsert": True,
            },
        )
        log(f"balance of {monzo_id}: Sure {pounds(current)}, Monzo {pounds(balance)}; updated")
        wrote = True
    if wrote:
        store.set("last_write_at", time.time())


# --- sync loop -----------------------------------------------------------------------


def fetch_transactions(account_id, since, before=None):
    cursor = since
    total = 0
    while True:
        params = {"account_id": account_id, "limit": PAGE, "expand[]": "merchant"}
        if cursor:
            params["since"] = cursor
        if before:
            params["before"] = before
        txs = monzo("/transactions", params)["transactions"]
        for tx in txs:
            tx.setdefault("account_id", account_id)
        store.save_transactions(txs)
        total += len(txs)
        if len(txs) < PAGE:
            return total
        cursor = txs[-1]["id"]


def fetch_history(account):
    """Every transaction since the account opened. Monzo refuses a long since..before
    range (bad_request.invalid_time_range), so walk it in HISTORY_DAYS windows."""
    utc = dt.timezone.utc
    start = dt.datetime.fromisoformat(
        (account.get("created") or "2015-01-01T00:00:00Z").replace("Z", "+00:00")
    ).astimezone(utc)
    now = dt.datetime.now(utc)
    total = 0
    while start < now:
        end = min(start + dt.timedelta(days=HISTORY_DAYS), now + dt.timedelta(minutes=1))
        total += fetch_transactions(
            account["id"], start.strftime("%Y-%m-%dT%H:%M:%SZ"), end.strftime("%Y-%m-%dT%H:%M:%SZ")
        )
        start = end
    return total


def iso_days_ago(days):
    t = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def set_status(status, error=None):
    store.set("auth_status", status)
    if error is not None:
        store.set("last_error", error)


def cycle():
    status = store.get("auth_status", "disconnected")
    if status == "disconnected":
        return
    try:
        accounts = monzo("/accounts")["accounts"]
    except ApiError as e:
        if e.status == 403:
            if status == "ok":
                log("Monzo access needs approving again in the Monzo app")
            set_status("awaiting_approval", "Approve access in the Monzo app, or reconnect")
            return
        if e.status in (400, 401):
            set_status("disconnected", f"Monzo login expired ({e}); reconnect")
            store.delete("tokens")
            return
        raise
    first = status != "ok"
    if first:
        log("Monzo access approved")
        set_status("ok", "")
    accounts = [a for a in accounts if not a.get("closed")]
    store.set("accounts", accounts)
    wide = time.time() - store.get("last_wide_fetch", 0) > 86400
    for account in accounts:
        store.set(f"pots:{account['id']}", monzo("/pots", {"current_account_id": account["id"]})["pots"])
        if first:
            # Full history is readable only for 5 minutes after approval.
            try:
                n = fetch_history(account)
                log(f"{account['id']}: fetched full history, {n} transactions")
                continue
            except ApiError as e:
                log(f"{account['id']}: full history refused ({e}); reading 90 days")
        fetch_transactions(account["id"], iso_days_ago(WINDOW_DAYS if (wide or first) else RECENT_DAYS))
    if wide or first:
        store.set("last_wide_fetch", time.time())
    push_all()
    reconcile()
    store.set("last_success", time.time())
    store.set("last_error", "")


def worker():
    while True:
        heartbeat["at"] = time.time()
        try:
            cycle()
        except Exception as e:  # keep the loop alive; the UI and logs show the error
            log(f"sync failed: {e}")
            store.set("last_error", str(e)[:300])
        try:
            amex_cycle()
            store.set("amex_error", "")
        except Exception as e:  # Monzo keeps syncing when the sheet cannot be read
            log(f"Amex sync failed: {e}")
            store.set("amex_error", str(e)[:300])
        status = store.get("auth_status", "disconnected")
        recent_auth = time.time() - store.get("auth_started_at", 0) < APPROVAL_POLL_WINDOW
        timeout = APPROVAL_POLL_SECONDS if status == "awaiting_approval" and recent_auth else SYNC_SECONDS
        wake.wait(timeout)
        wake.clear()


# --- web UI --------------------------------------------------------------------------

STYLE = """
body{font-family:system-ui,sans-serif;max-width:52rem;margin:2rem auto;padding:0 1rem;color:#222}
table{border-collapse:collapse;width:100%}td,th{padding:.4rem;border-bottom:1px solid #ddd;text-align:left}
.btn{display:inline-block;padding:.5rem 1rem;background:#14233c;color:#fff;border:0;border-radius:6px;
text-decoration:none;cursor:pointer}.muted{color:#666}.err{color:#b00020}select{padding:.3rem}
"""


def ago(ts):
    if not ts:
        return "never"
    s = int(time.time() - ts)
    return f"{s // 3600}h {s % 3600 // 60}m ago" if s >= 3600 else f"{s // 60}m ago"


def account_label(account):
    kind = {"uk_retail": "Current account", "uk_retail_joint": "Joint account"}.get(
        account.get("type"), account.get("type", "account")
    )
    number = account.get("account_number")
    return f"{kind} ····{number[-4:]}" if number else kind


def render_page(message=""):
    e = html.escape
    status = store.get("auth_status", "disconnected")
    csrf = store.get("csrf")
    if not csrf:
        csrf = secrets.token_urlsafe(24)
        store.set("csrf", csrf)
    labels = {
        "disconnected": "Not connected",
        "awaiting_approval": "Waiting for approval in the Monzo app",
        "ok": "Connected",
    }
    parts = [f"<!doctype html><title>Monzo → Sure</title><style>{STYLE}</style><h1>Monzo → Sure</h1>"]
    if message:
        parts.append(f"<p><strong>{e(message)}</strong></p>")
    parts.append(
        f"<p>Status: <strong>{e(labels.get(status, status))}</strong> · last sync "
        f"{e(ago(store.get('last_success')))}</p>"
    )
    if store.get("last_error"):
        parts.append(f"<p class=err>{e(store.get('last_error'))}</p>")
    button = "Connect Monzo" if status == "disconnected" else "Reconnect Monzo"
    parts.append(f"<p><a class=btn href=/connect>{button}</a></p>")
    if status == "awaiting_approval":
        parts.append(
            "<p>Open the Monzo app and allow access. Full history is read in the 5 minutes "
            "after you approve; after that Monzo only shares the last 90 days.</p>"
        )
    accounts = store.get("accounts", [])
    if accounts:
        try:
            sure_accounts = sure("GET", "/api/v1/accounts", params={"per_page": 100})["accounts"]
        except Exception as ex:  # show the page anyway
            sure_accounts = []
            parts.append(f"<p class=err>Could not list Sure accounts: {e(str(ex))}</p>")
        mapping = store.mapping()

        def select(monzo_id):
            current = mapping.get(monzo_id, "")
            opts = ['<option value="">Don\'t sync</option>']
            for a in sure_accounts:
                sel = " selected" if a["id"] == current else ""
                opts.append(
                    f'<option value="{e(a["id"])}"{sel}>{e(a["name"])} ({e(a.get("account_type") or "")})</option>'
                )
            return f'<select name="map:{e(monzo_id)}">{"".join(opts)}</select>'

        rows = []
        for account in accounts:
            n = store.count_transactions(account["id"])
            rows.append(
                f"<tr><td>{e(account_label(account))}<br><span class=muted>{n} transactions fetched"
                f"</span></td><td>{select(account['id'])}</td></tr>"
            )
            for pot in store.get(f"pots:{account['id']}", []):
                if pot.get("deleted"):
                    continue
                rows.append(
                    f"<tr><td>&nbsp;&nbsp;Pot: {e(pot['name'])}<br><span class=muted>"
                    f"£{e(pounds(pot['balance']))}</span></td><td>{select(pot['id'])}</td></tr>"
                )
        if T212_API_KEY:
            stats = store.get("t212_split") or {}
            rows.append(
                "<tr><td>Trading 212 Cash ISA<br><span class=muted>Monzo payments to and from "
                "Trading 212 that are not Stocks ISA deposits or withdrawals: "
                f"{stats.get('cash', 0)} Cash ISA, {stats.get('stocks', 0)} Stocks ISA, "
                f"{stats.get('pending', 0)} too recent to tell</span></td>"
                f"<td>{select(CASH_ISA)}</td></tr>"
            )
            if store.get("t212_error"):
                parts.append(f"<p class=err>Trading 212: {e(store.get('t212_error'))}</p>")
        if AMEX_SHEET_ID and GOOGLE_SERVICE_ACCOUNT:
            summary = store.get("amex_summary") or {}
            rows.append(
                "<tr><td>American Express (GetBankFeed sheet)<br><span class=muted>"
                f"{store.get('amex_rows', 0)} rows, sheet synced {e(str(summary.get('synced', '?')))}, "
                f"consent {e(str(summary.get('status', '?')))} until {e(str(summary.get('expires', '?')))}"
                f", read {ago(store.get('amex_read_at'))}</span></td><td>{select(AMEX)}</td></tr>"
            )
            if store.get("amex_error"):
                parts.append(f"<p class=err>Amex: {e(store.get('amex_error'))}</p>")
        parts.append(
            "<h2>Accounts</h2><p class=muted>Choose the Sure account each Monzo account or pot "
            "writes to. Create them in Sure first (Accounts → New → Enter account balance).</p>"
            f'<form method=post action=/mapping><input type=hidden name=csrf value="{e(csrf)}">'
            f"<table><tr><th>Monzo</th><th>Sure account</th></tr>{''.join(rows)}</table>"
            "<p><button class=btn>Save and sync</button></p></form>"
        )
    parts.append(
        f'<form method=post action=/sync><input type=hidden name=csrf value="{e(csrf)}">'
        "<button class=btn>Sync now</button></form>"
    )
    return "".join(parts)


class UI(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, status, body="", headers=None):
        data = body.encode()
        self.send_response(status)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        if body:
            self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def redirect(self, location):
        self.send(303, headers={"Location": location})

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        query = dict(urllib.parse.parse_qsl(url.query))
        if url.path == "/":
            self.send(200, render_page(query.get("msg", "")))
        elif url.path == "/connect":
            state = secrets.token_urlsafe(24)
            store.set("oauth_state", state)
            params = {
                "client_id": CLIENT_ID,
                "redirect_uri": REDIRECT_URI,
                "response_type": "code",
                "state": state,
            }
            self.redirect(f"{MONZO_AUTH}/?{urllib.parse.urlencode(params)}")
        elif url.path == "/callback":
            self.callback(query)
        else:
            self.send(404, "not found")

    def callback(self, query):
        expected = store.get("oauth_state")
        store.delete("oauth_state")
        if not expected or not secrets.compare_digest(query.get("state", ""), expected):
            return self.send(400, "OAuth state mismatch; start again from the Connect button.")
        if "code" not in query:
            return self.send(400, html.escape(query.get("error", "Monzo returned no code")))
        try:
            resp = token_request(
                {
                    "grant_type": "authorization_code",
                    "client_id": CLIENT_ID,
                    "client_secret": CLIENT_SECRET,
                    "redirect_uri": REDIRECT_URI,
                    "code": query["code"],
                }
            )
        except ApiError as e:
            return self.send(502, f"Token exchange failed: {html.escape(str(e))}")
        save_tokens(resp)
        store.set("auth_started_at", time.time())
        set_status("awaiting_approval", "")
        log("Monzo login done; waiting for approval in the app")
        wake.set()
        self.redirect("/?msg=" + urllib.parse.quote("Now approve access in the Monzo app"))

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        form = dict(urllib.parse.parse_qsl(self.rfile.read(length).decode()))
        if not secrets.compare_digest(form.get("csrf", ""), store.get("csrf") or "\0"):
            return self.send(403, "Stale form; reload the page.")
        if self.path == "/mapping":
            mapping = {
                k[4:]: v for k, v in form.items() if k.startswith("map:") and v
            }
            store.set_mapping(mapping)
            wake.set()
            self.redirect("/?msg=" + urllib.parse.quote("Saved; syncing"))
        elif self.path == "/sync":
            wake.set()
            self.redirect("/?msg=" + urllib.parse.quote("Syncing"))
        else:
            self.send(404, "not found")


class Metrics(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/healthz":
            alive = time.time() - heartbeat["at"] < SYNC_SECONDS + 600
            body = b"ok\n" if alive else b"sync loop stalled\n"
            self.send_response(200 if alive else 500)
        elif self.path == "/metrics":
            authorized = 1 if store.get("auth_status") == "ok" else 0
            body = (
                "# HELP sure_monzo_authorized 1 while the bridge may read Monzo.\n"
                "# TYPE sure_monzo_authorized gauge\n"
                f"sure_monzo_authorized {authorized}\n"
                "# HELP sure_monzo_last_success_timestamp_seconds End of the last complete sync.\n"
                "# TYPE sure_monzo_last_success_timestamp_seconds gauge\n"
                f"sure_monzo_last_success_timestamp_seconds {store.get('last_success', 0)}\n"
            )
            if AMEX_SHEET_ID and GOOGLE_SERVICE_ACCOUNT:
                active = 1 if (store.get("amex_summary") or {}).get("status") == "Active" else 0
                body += (
                    "# HELP sure_amex_read_timestamp_seconds Last time the bridge read the GetBankFeed sheet.\n"
                    "# TYPE sure_amex_read_timestamp_seconds gauge\n"
                    f"sure_amex_read_timestamp_seconds {store.get('amex_read_at', 0)}\n"
                    "# HELP sure_amex_feed_synced_timestamp_seconds GetBankFeed's last sync of the Amex tab.\n"
                    "# TYPE sure_amex_feed_synced_timestamp_seconds gauge\n"
                    f"sure_amex_feed_synced_timestamp_seconds {store.get('amex_synced_at', 0)}\n"
                    "# HELP sure_amex_feed_active 1 while GetBankFeed reports the Amex consent Active.\n"
                    "# TYPE sure_amex_feed_active gauge\n"
                    f"sure_amex_feed_active {active}\n"
                )
            body = body.encode()
            self.send_response(200)
        else:
            body = b"not found\n"
            self.send_response(404)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main():
    global store
    store = Store(DB_PATH)
    threading.Thread(target=worker, daemon=True).start()
    threading.Thread(
        target=ThreadingHTTPServer(("", METRICS_PORT), Metrics).serve_forever, daemon=True
    ).start()
    log(f"UI on :{UI_PORT}, metrics on :{METRICS_PORT}")
    ThreadingHTTPServer(("", UI_PORT), UI).serve_forever()


if __name__ == "__main__":
    main()
