"""HTTP wallet API for integer paise balances stored in SQLite."""

import json
import os
import re
import sqlite3
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from time import time
from uuid import uuid4


MAX_BALANCE = 2**63 - 1
KEY_RETENTION_SECONDS = 24 * 60 * 60
ACCOUNT_ROUTE = re.compile(r"/accounts/([0-9a-f]{32})/(balance|deposits)")


class RequestError(Exception):
    """Carry an HTTP status and a stable error code for the JSON response."""
    def __init__(self, status, code):
        self.status = status
        self.code = code


def amount_from(body):
    """Return a positive integer amount in paise within SQLite's integer range."""
    amount = body.get("amount_paise")
    if type(amount) is not int or not 0 < amount <= MAX_BALANCE:
        raise RequestError(400, "invalid_amount")
    return amount


def balance(db, account_id):
    """Return the account's current balance or raise a 404 for an unknown account."""
    row = db.execute(
        "SELECT balance FROM accounts WHERE id = ?", (account_id,)
    ).fetchone()
    if row is None:
        raise RequestError(404, "account_not_found")
    return {"account_id": account_id, "balance_paise": row[0]}


def credit(db, account_id, amount):
    """Credit an account in the caller's transaction, rejecting overflow."""
    result = db.execute(
        "UPDATE accounts SET balance = balance + ? WHERE id = ? AND balance <= ?",
        (amount, account_id, MAX_BALANCE - amount),
    )
    if not result.rowcount:
        balance(db, account_id)
        raise RequestError(409, "balance_limit_exceeded")


def transfer(db, body):
    """Move paise between accounts in the caller's transaction.

    The conditional debit prevents overdrafts. If the credit fails, the
    caller must roll back the debit as part of the same transaction.
    """
    amount = amount_from(body)
    source = body.get("from_account_id")
    destination = body.get("to_account_id")
    if any(
        not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{32}", value)
        for value in (source, destination)
    ):
        raise RequestError(400, "invalid_account_id")
    if source == destination:
        raise RequestError(400, "same_account")

    result = db.execute(
        "UPDATE accounts SET balance = balance - ? WHERE id = ? AND balance >= ?",
        (amount, source, amount),
    )
    if not result.rowcount:
        balance(db, source)
        raise RequestError(409, "insufficient_funds")
    credit(db, destination, amount)
    return {"from_account": balance(db, source), "to_account": balance(db, destination)}


def prune_expired_keys(db, now):
    """Delete retry records whose retention window has closed."""
    db.execute("DELETE FROM idempotency_keys WHERE expires_at <= ?", (now,))


class WalletHandler(BaseHTTPRequestHandler):
    """Serve the wallet's JSON API with one SQLite connection per request."""
    def do_GET(self):
        """Dispatch a GET request through the wallet's JSON response handler."""
        self.handle_request()

    def do_POST(self):
        """Dispatch a POST request through the wallet's JSON response handler."""
        self.handle_request()

    def read_json(self):
        """Read a UTF-8 JSON object with a maximum body size of 4 KiB."""
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise RequestError(400, "invalid_content_length") from None
        if length > 4096:
            raise RequestError(413, "request_too_large")
        if length <= 0:
            raise RequestError(400, "invalid_json")
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, RecursionError):
            raise RequestError(400, "invalid_json") from None
        if not isinstance(body, dict):
            raise RequestError(400, "invalid_json")
        return body

    def handle_request(self):
        """Commit successful writes before replying and roll back failed requests."""
        try:
            with closing(sqlite3.connect(self.server.database)) as db, db:
                status, payload = self.route(db)
        except RequestError as error:
            status, payload = error.status, {"error": error.code}
        except sqlite3.Error as error:
            if getattr(error, "sqlite_errorcode", None) == sqlite3.SQLITE_BUSY:
                status, payload = 503, {"error": "database_busy"}
            else:
                self.log_error("Database error: %s", error)
                status, payload = 500, {"error": "database_error"}
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def route(self, db):
        """Return the HTTP status and response payload for a supported route."""
        if self.command == "POST" and self.path == "/accounts":
            account_id = uuid4().hex
            db.execute("INSERT INTO accounts (id) VALUES (?)", (account_id,))
            return 201, balance(db, account_id)
        if self.command == "POST" and self.path == "/transfers":
            return 200, self.move_money(db)
        match = ACCOUNT_ROUTE.fullmatch(self.path)
        if match:
            account_id, action = match.groups()
            if self.command == "GET" and action == "balance":
                return 200, balance(db, account_id)
            if self.command == "POST" and action == "deposits":
                return 200, self.move_money(db, account_id)
        raise RequestError(404, "route_not_found")

    def move_money(self, db, account_id=None):
        """Apply a deposit or transfer, or replay an earlier keyed success.

        Store the response in the same transaction as the balance change.
        A key already bound to another path or request body raises a 409.
        """
        key = self.headers.get("Idempotency-Key")
        if key is not None and not re.fullmatch(r"[!-~]{1,128}", key):
            raise RequestError(400, "invalid_idempotency_key")
        body = self.read_json()
        if key is not None:
            request_body = json.dumps(body, sort_keys=True, separators=(",", ":"))
            # Acquire the write lock before checking whether this key was used.
            db.execute("BEGIN IMMEDIATE")
            prune_expired_keys(db, time())
            previous = db.execute(
                "SELECT path, request_body, response FROM idempotency_keys WHERE key = ?",
                (key,),
            ).fetchone()
            if previous is not None:
                if previous[:2] != (self.path, request_body):
                    raise RequestError(409, "idempotency_key_conflict")
                return json.loads(previous[2])

        if account_id is None:
            response = transfer(db, body)
        else:
            credit(db, account_id, amount_from(body))
            response = balance(db, account_id)

        if key is not None:
            db.execute(
                """INSERT INTO idempotency_keys (key, path, request_body, response, expires_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (key, self.path, request_body, json.dumps(response), time() + KEY_RETENTION_SECONDS),
            )
        return response


def create_server(database, host="127.0.0.1", port=8000):
    """Initialize missing SQLite tables and return a bound HTTP server."""
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""
            CREATE TABLE IF NOT EXISTS accounts (
                id TEXT PRIMARY KEY NOT NULL,
                balance INTEGER NOT NULL DEFAULT 0
                    CHECK (typeof(balance) = 'integer' AND balance >= 0)
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS idempotency_keys (
                key TEXT PRIMARY KEY NOT NULL,
                path TEXT NOT NULL,
                request_body TEXT NOT NULL,
                response TEXT NOT NULL,
                expires_at REAL NOT NULL
            )
        """)
        now = time()
        columns = {row[1] for row in db.execute("PRAGMA table_info(idempotency_keys)")}
        if "expires_at" not in columns:
            db.execute("ALTER TABLE idempotency_keys ADD COLUMN expires_at REAL NOT NULL DEFAULT 0")
            db.execute("UPDATE idempotency_keys SET expires_at = ?", (now + KEY_RETENTION_SECONDS,))
        db.execute("CREATE INDEX IF NOT EXISTS idempotency_expiry ON idempotency_keys (expires_at)")
        prune_expired_keys(db, now)
    server = ThreadingHTTPServer((host, port), WalletHandler)
    server.database = database
    return server


if __name__ == "__main__":
    database = os.environ.get("WALLET_DB", "wallet.sqlite3")
    port = int(os.environ.get("WALLET_PORT", "8000"))
    with create_server(database, port=port) as server:
        print(f"Wallet API listening on http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
