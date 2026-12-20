#!/usr/bin/env python3
"""Invoice backend: pure Python standard library (http.server + sqlite3).

Run:   python3 server.py
Open:  http://localhost:8000
Env:   PORT (default 8000), HOST (default 127.0.0.1), INVOICE_DB (default ./invoices.db)
"""
import json
import os
import re
import sqlite3
import sys
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
import time
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP, InvalidOperation
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("INVOICE_DB", os.path.join(BASE, "invoices.db"))
HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8000"))
MAX_BODY = 6 * 1024 * 1024
Q3 = Decimal("0.001")
ALLOWED_SETTINGS = {"signature_image", "company_cfg"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS customers (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL UNIQUE COLLATE NOCASE,
    address     TEXT NOT NULL DEFAULT '',
    phone       TEXT NOT NULL DEFAULT '',
    vat_no      TEXT NOT NULL DEFAULT '',
    updated_at  TEXT
);
CREATE TABLE IF NOT EXISTS invoices (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    number           TEXT NOT NULL UNIQUE,
    invoice_date     TEXT NOT NULL,
    customer_id      INTEGER REFERENCES customers(id) ON DELETE SET NULL,
    customer_name    TEXT NOT NULL,
    customer_address TEXT NOT NULL DEFAULT '',
    customer_phone   TEXT NOT NULL DEFAULT '',
    customer_vat_no  TEXT NOT NULL DEFAULT '',
    notes            TEXT NOT NULL DEFAULT '',
    taxable_total    REAL NOT NULL,
    tax_total        REAL NOT NULL,
    grand_total      REAL NOT NULL,
    created_at       TEXT,
    updated_at       TEXT
);
CREATE TABLE IF NOT EXISTS invoice_items (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_id  INTEGER NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
    position    INTEGER NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    details     TEXT NOT NULL DEFAULT '',
    qty         REAL NOT NULL DEFAULT 1,
    unit        TEXT NOT NULL DEFAULT '',
    price       REAL NOT NULL DEFAULT 0,
    tax_rate    REAL NOT NULL DEFAULT 0,
    taxable     REAL NOT NULL DEFAULT 0,
    tax         REAL NOT NULL DEFAULT 0,
    total       REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);
CREATE INDEX IF NOT EXISTS idx_items_invoice ON invoice_items(invoice_id, position);
CREATE INDEX IF NOT EXISTS idx_invoices_date ON invoices(invoice_date);
CREATE INDEX IF NOT EXISTS idx_invoices_customer ON invoices(customer_name);
"""


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    with connect() as conn:
        conn.executescript(SCHEMA)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def dec(value, default="0"):
    try:
        if value is None or value == "":
            return Decimal(default)
        return Decimal(str(value))
    except InvalidOperation:
        raise ApiError(400, "Invalid number: %r" % (value,))


def r3(x):
    return x.quantize(Q3, rounding=ROUND_HALF_UP)


def text(value, limit=2000):
    return str(value or "").strip()[:limit]


def clean_payload(data):
    if not isinstance(data, dict):
        raise ApiError(400, "JSON object expected")
    number = text(data.get("number"), 50)
    if not number:
        raise ApiError(400, "Invoice number is required")
    date = text(data.get("date"), 10)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        raise ApiError(400, "Date must be YYYY-MM-DD")
    cust = data.get("customer") or {}
    cname = text(cust.get("name"), 200)
    if not cname:
        raise ApiError(400, "Customer name is required")
    items_in = data.get("items") or []
    if not isinstance(items_in, list) or not items_in:
        raise ApiError(400, "At least one item is required")
    if len(items_in) > 200:
        raise ApiError(400, "Too many items")
    items = []
    taxable_sum = tax_sum = Decimal("0")
    for it in items_in:
        qty = dec(it.get("qty"), "1")
        price = dec(it.get("price"))
        rate = dec(it.get("tax_rate"))
        if qty < 0 or price < 0 or rate < 0:
            raise ApiError(400, "Negative values are not allowed")
        taxable = r3(qty * price)
        tax = r3(taxable * rate / Decimal(100))
        taxable_sum += taxable
        tax_sum += tax
        items.append({
            "description": text(it.get("description"), 300),
            "details": text(it.get("details"), 500),
            "qty": qty, "unit": text(it.get("unit"), 30),
            "price": price, "tax_rate": rate,
            "taxable": taxable, "tax": tax, "total": taxable + tax,
        })
    return {
        "number": number, "date": date,
        "customer": {
            "name": cname,
            "address": text(cust.get("address")),
            "phone": text(cust.get("phone"), 50),
            "vat_no": text(cust.get("vat_no"), 50),
        },
        "notes": text(data.get("notes"), 3000),
        "items": items,
        "taxable_total": taxable_sum, "tax_total": tax_sum,
        "grand_total": taxable_sum + tax_sum,
    }


def upsert_customer(conn, c):
    ts = now()
    row = conn.execute("SELECT id FROM customers WHERE name = ?", (c["name"],)).fetchone()
    if row:
        conn.execute(
            "UPDATE customers SET address=?, phone=?, vat_no=?, updated_at=? WHERE id=?",
            (c["address"], c["phone"], c["vat_no"], ts, row["id"]))
        return row["id"]
    cur = conn.execute(
        "INSERT INTO customers(name,address,phone,vat_no,updated_at) VALUES (?,?,?,?,?)",
        (c["name"], c["address"], c["phone"], c["vat_no"], ts))
    return cur.lastrowid


def get_invoice(conn, inv_id):
    row = conn.execute("SELECT * FROM invoices WHERE id = ?", (inv_id,)).fetchone()
    if not row:
        raise ApiError(404, "Invoice not found")
    items = conn.execute(
        "SELECT description,details,qty,unit,price,tax_rate,taxable,tax,total "
        "FROM invoice_items WHERE invoice_id = ? ORDER BY position", (inv_id,)).fetchall()
    return {
        "id": row["id"], "number": row["number"], "date": row["invoice_date"],
        "customer": {
            "name": row["customer_name"], "address": row["customer_address"],
            "phone": row["customer_phone"], "vat_no": row["customer_vat_no"],
        },
        "notes": row["notes"],
        "items": [dict(i) for i in items],
        "taxable_total": row["taxable_total"], "tax_total": row["tax_total"],
        "grand_total": row["grand_total"],
        "created_at": row["created_at"], "updated_at": row["updated_at"],
    }


def save_invoice(conn, data, inv_id=None):
    p = clean_payload(data)
    dup = conn.execute("SELECT id FROM invoices WHERE number = ?", (p["number"],)).fetchone()
    if dup and dup["id"] != inv_id:
        raise ApiError(409, "Invoice number %s already exists" % p["number"])
    c = p["customer"]
    cid = upsert_customer(conn, c)
    ts = now()
    fields = (p["number"], p["date"], cid, c["name"], c["address"], c["phone"], c["vat_no"],
              p["notes"], float(p["taxable_total"]), float(p["tax_total"]), float(p["grand_total"]))
    if inv_id is None:
        cur = conn.execute(
            "INSERT INTO invoices(number,invoice_date,customer_id,customer_name,customer_address,"
            "customer_phone,customer_vat_no,notes,taxable_total,tax_total,grand_total,created_at,updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", fields + (ts, ts))
        inv_id = cur.lastrowid
    else:
        if not conn.execute("SELECT 1 FROM invoices WHERE id = ?", (inv_id,)).fetchone():
            raise ApiError(404, "Invoice not found")
        conn.execute(
            "UPDATE invoices SET number=?,invoice_date=?,customer_id=?,customer_name=?,customer_address=?,"
            "customer_phone=?,customer_vat_no=?,notes=?,taxable_total=?,tax_total=?,grand_total=?,updated_at=?"
            " WHERE id=?", fields + (ts, inv_id))
        conn.execute("DELETE FROM invoice_items WHERE invoice_id = ?", (inv_id,))
    for pos, it in enumerate(p["items"], 1):
        conn.execute(
            "INSERT INTO invoice_items(invoice_id,position,description,details,qty,unit,price,tax_rate,"
            "taxable,tax,total) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (inv_id, pos, it["description"], it["details"], float(it["qty"]), it["unit"],
             float(it["price"]), float(it["tax_rate"]), float(it["taxable"]), float(it["tax"]),
             float(it["total"])))
    return get_invoice(conn, inv_id)


def next_number(conn, prefix="INV-"):
    prefix = (prefix or "INV-")[:20]
    best = 0
    for (n,) in conn.execute("SELECT number FROM invoices"):
        m = re.fullmatch(re.escape(prefix) + r"(\d+)", n or "")
        if m:
            best = max(best, int(m.group(1)))
    return "%s%d" % (prefix, best + 1)


# ---------------------------------------------------------------------------
# Google Drive auto-backup (standard library only)
# Scope drive.file: the app can only see files it created itself.
# ---------------------------------------------------------------------------
CONFIG_PATH = os.environ.get("DRIVE_CONFIG", os.path.join(BASE, "drive_config.json"))
DRIVE_FILE_NAME = os.environ.get("DRIVE_FILE_NAME", "invoices.db")
SYNC_DELAY = 5  # seconds after the last change before uploading
SCOPE = "https://www.googleapis.com/auth/drive.file"


def http_json(url, data=None, headers=None, method=None, raw=False):
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            body = r.read()
    except urllib.error.HTTPError as e:
        body = e.read()
        try:
            err = json.loads(body)
        except Exception:
            err = {"error": body[:200].decode("utf-8", "replace")}
        raise RuntimeError("HTTP %d %s" % (e.code, json.dumps(err)))
    return body if raw else json.loads(body or b"{}")


def form(d):
    return urllib.parse.urlencode(d).encode()


class Drive:
    lock = threading.Lock()
    timer = None

    @staticmethod
    def cfg():
        try:
            with open(CONFIG_PATH) as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    @staticmethod
    def save_cfg(c):
        with open(CONFIG_PATH, "w") as f:
            json.dump(c, f, indent=2)
        try:
            os.chmod(CONFIG_PATH, 0o600)
        except OSError:
            pass

    @classmethod
    def enabled(cls):
        return bool(cls.cfg().get("refresh_token"))

    @classmethod
    def token(cls):
        c = cls.cfg()
        r = http_json("https://oauth2.googleapis.com/token", form({
            "client_id": c["client_id"], "client_secret": c["client_secret"],
            "refresh_token": c["refresh_token"], "grant_type": "refresh_token"}))
        return r["access_token"]

    @staticmethod
    def snapshot():
        """Consistent copy of the live database (safe while the server is writing)."""
        fd, tmp = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            src = sqlite3.connect(DB_PATH)
            dst = sqlite3.connect(tmp)
            src.backup(dst)
            dst.close()
            src.close()
            with open(tmp, "rb") as f:
                return f.read()
        finally:
            os.remove(tmp)

    @classmethod
    def upload(cls):
        with cls.lock:
            c = cls.cfg()
            tok = cls.token()
            data = cls.snapshot()
            auth = {"Authorization": "Bearer " + tok}
            fid = c.get("file_id")
            if fid:
                try:
                    http_json("https://www.googleapis.com/upload/drive/v3/files/%s?uploadType=media" % fid,
                              data=data, method="PATCH",
                              headers=dict(auth, **{"Content-Type": "application/x-sqlite3"}))
                    return
                except RuntimeError as e:
                    if "HTTP 404" not in str(e):
                        raise
            boundary = "invoiceboundary%d" % int(time.time())
            meta = json.dumps({"name": DRIVE_FILE_NAME}).encode()
            body = (b"--" + boundary.encode() + b"\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n" + meta +
                    b"\r\n--" + boundary.encode() + b"\r\nContent-Type: application/x-sqlite3\r\n\r\n" + data +
                    b"\r\n--" + boundary.encode() + b"--")
            r = http_json("https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart&fields=id",
                          data=body, method="POST",
                          headers=dict(auth, **{"Content-Type": "multipart/related; boundary=" + boundary}))
            c["file_id"] = r["id"]
            cls.save_cfg(c)

    @classmethod
    def _run(cls, retry=True):
        try:
            cls.upload()
            print("[drive] backup uploaded", datetime.now().strftime("%H:%M:%S"))
        except Exception as e:
            print("[drive] backup failed:", e)
            if retry:
                t = threading.Timer(60, cls._run, args=(False,))
                t.daemon = True
                t.start()

    @classmethod
    def schedule(cls):
        if not cls.enabled():
            return
        if cls.timer:
            cls.timer.cancel()
        cls.timer = threading.Timer(SYNC_DELAY, cls._run)
        cls.timer.daemon = True
        cls.timer.start()


def drive_setup():
    c = Drive.cfg()
    cid = os.environ.get("GOOGLE_CLIENT_ID") or c.get("client_id") or input("Google OAuth Client ID: ").strip()
    sec = os.environ.get("GOOGLE_CLIENT_SECRET") or c.get("client_secret") or input("Google OAuth Client secret: ").strip()
    d = http_json("https://oauth2.googleapis.com/device/code", form({"client_id": cid, "scope": SCOPE}))
    print("\n1) Open  %s" % d["verification_url"])
    print("2) Enter this code:  %s" % d["user_code"])
    print("3) Sign in with the Google account whose Drive should hold the backup and allow access.\n")
    interval = d.get("interval", 5)
    deadline = time.time() + d.get("expires_in", 1800)
    while time.time() < deadline:
        time.sleep(interval)
        try:
            r = http_json("https://oauth2.googleapis.com/token", form({
                "client_id": cid, "client_secret": sec, "device_code": d["device_code"],
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code"}))
        except RuntimeError as e:
            msg = str(e)
            if "authorization_pending" in msg:
                continue
            if "slow_down" in msg:
                interval += 5
                continue
            raise
        c.update({"client_id": cid, "client_secret": sec, "refresh_token": r["refresh_token"]})
        Drive.save_cfg(c)
        init_db()
        Drive.upload()
        print("Done. Google Drive backup is ON. File '%s' is now in your Drive." % DRIVE_FILE_NAME)
        return
    print("Code expired. Run the setup again.")


def drive_restore():
    """Download the newest backup from Drive into DB_PATH (run while the server is stopped)."""
    tok = Drive.token()
    q = urllib.parse.quote("name='%s' and trashed=false" % DRIVE_FILE_NAME)
    r = http_json("https://www.googleapis.com/drive/v3/files?q=%s&orderBy=modifiedTime%%20desc&fields=files(id,modifiedTime)" % q,
                  headers={"Authorization": "Bearer " + tok})
    if not r.get("files"):
        print("No backup found in Drive.")
        return
    f = r["files"][0]
    data = http_json("https://www.googleapis.com/drive/v3/files/%s?alt=media" % f["id"],
                     headers={"Authorization": "Bearer " + tok}, raw=True)
    if os.path.exists(DB_PATH):
        os.replace(DB_PATH, DB_PATH + ".bak")
    with open(DB_PATH, "wb") as out:
        out.write(data)
    c = Drive.cfg()
    c["file_id"] = f["id"]
    Drive.save_cfg(c)
    print("Restored backup from %s into %s" % (f["modifiedTime"], DB_PATH))


class Handler(BaseHTTPRequestHandler):
    server_version = "InvoiceServer/1.0"

    def log_message(self, fmt, *args):
        print("%s - %s" % (self.address_string(), fmt % args))

    def send_json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            raise ApiError(413, "Request too large")
        try:
            return json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            raise ApiError(400, "Invalid JSON")

    def route(self, method):
        path = self.path.split("?", 1)[0].rstrip("/") or "/"
        if method == "GET" and path in ("/", "/index.html"):
            with open(os.path.join(BASE, "index.html"), "rb") as f:
                body = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if not path.startswith("/api/"):
            raise ApiError(404, "Not found")
        with connect() as conn:
            if path == "/api/ping" and method == "GET":
                return self.send_json(200, {"ok": True, "drive": Drive.enabled()})
            if path == "/api/next-number" and method == "GET":
                q = urllib.parse.parse_qs(self.path.partition("?")[2])
                return self.send_json(200, {"number": next_number(conn, (q.get("prefix") or ["INV-"])[0])})
            if path == "/api/customers" and method == "GET":
                rows = conn.execute("SELECT name,address,phone,vat_no FROM customers ORDER BY name").fetchall()
                return self.send_json(200, [dict(r) for r in rows])
            if path == "/api/settings":
                if method == "GET":
                    rows = conn.execute("SELECT key,value FROM settings").fetchall()
                    return self.send_json(200, {r["key"]: r["value"] for r in rows})
                if method == "PUT":
                    data = self.read_json()
                    for k, v in data.items():
                        if k in ALLOWED_SETTINGS:
                            conn.execute("INSERT INTO settings(key,value) VALUES (?,?) "
                                         "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, str(v or "")))
                    return self.send_json(200, {"ok": True})
            if path == "/api/invoices":
                if method == "GET":
                    rows = conn.execute(
                        "SELECT id,number,invoice_date AS date,customer_name,grand_total AS total "
                        "FROM invoices ORDER BY invoice_date DESC, id DESC").fetchall()
                    return self.send_json(200, [dict(r) for r in rows])
                if method == "POST":
                    result = save_invoice(conn, self.read_json())
                    return self.send_json(201, result)
            m = re.fullmatch(r"/api/invoices/(\d+)", path)
            if m:
                inv_id = int(m.group(1))
                if method == "GET":
                    return self.send_json(200, get_invoice(conn, inv_id))
                if method == "PUT":
                    return self.send_json(200, save_invoice(conn, self.read_json(), inv_id))
                if method == "DELETE":
                    cur = conn.execute("DELETE FROM invoices WHERE id = ?", (inv_id,))
                    if cur.rowcount == 0:
                        raise ApiError(404, "Invoice not found")
                    return self.send_json(200, {"ok": True})
        raise ApiError(404, "Not found")

    def handle_any(self, method):
        try:
            self.route(method)
            if method != "GET":
                Drive.schedule()
        except ApiError as e:
            self.send_json(e.status, {"error": e.message})
        except Exception as e:  # pragma: no cover
            print("ERROR:", repr(e))
            self.send_json(500, {"error": "Server error"})

    def do_GET(self):
        self.handle_any("GET")

    def do_POST(self):
        self.handle_any("POST")

    def do_PUT(self):
        self.handle_any("PUT")

    def do_DELETE(self):
        self.handle_any("DELETE")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "drive-setup":
        drive_setup()
        sys.exit(0)
    if cmd == "drive-restore":
        drive_restore()
        sys.exit(0)
    init_db()
    if Drive.enabled():
        print("Google Drive backup: ON")
        Drive.schedule()
    print("Invoice server running on http://%s:%d  (database: %s)" % (HOST, PORT, DB_PATH))
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
