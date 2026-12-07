import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from pathlib import Path

from wallet import create_server


class WalletTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.server = create_server(Path(directory.name) / "test.sqlite3", port=0)
        thread = threading.Thread(target=self.server.serve_forever)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)
        self.source = self.create_account(1000)
        self.destination = self.create_account(200)

    def request(self, method, path, body=None):
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            data = None if body is None else json.dumps(body)
            connection.request(method, path, data, {"Content-Type": "application/json"})
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def create_account(self, amount):
        status, account = self.request("POST", "/accounts")
        self.assertEqual(status, 201)
        self.assertEqual(account["balance_paise"], 0)
        account_id = account["account_id"]
        status, deposited = self.request(
            "POST", f"/accounts/{account_id}/deposits", {"amount_paise": amount}
        )
        self.assertEqual((status, deposited["balance_paise"]), (200, amount))
        return account_id

    def transfer(self, amount):
        return self.request("POST", "/transfers", {
            "from_account_id": self.source,
            "to_account_id": self.destination,
            "amount_paise": amount,
        })

    def assert_balance(self, account_id, amount):
        self.assertEqual(
            self.request("GET", f"/accounts/{account_id}/balance"),
            (200, {"account_id": account_id, "balance_paise": amount}),
        )

    def test_transfer_can_spend_entire_balance(self):
        status, payload = self.transfer(1000)
        self.assertEqual(status, 200)
        self.assertEqual(payload["from_account"]["balance_paise"], 0)
        self.assertEqual(payload["to_account"]["balance_paise"], 1200)
        self.assert_balance(self.source, 0)
        self.assert_balance(self.destination, 1200)

    def test_insufficient_funds_preserves_both_balances(self):
        self.assertEqual(self.transfer(1001), (409, {"error": "insufficient_funds"}))
        self.assert_balance(self.source, 1000)
        self.assert_balance(self.destination, 200)

    def test_concurrent_transfers_preserve_total(self):
        ready = threading.Barrier(2, timeout=5)

        def transfer_at_same_time():
            ready.wait()
            return self.transfer(700)

        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(transfer_at_same_time)
            second = executor.submit(transfer_at_same_time)
            responses = [first.result(), second.result()]

        self.assertEqual(sorted(status for status, _ in responses), [200, 409])
        self.assertIn((409, {"error": "insufficient_funds"}), responses)
        self.assert_balance(self.source, 300)
        self.assert_balance(self.destination, 900)
