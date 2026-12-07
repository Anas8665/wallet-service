# Wallet service

A small HTTP API for account balances, deposits, and transfers. All amounts are integer paise.

## Install and run

You need Git and Python 3.11 or later. The manual walkthrough uses `curl`, and the database examples use the optional `sqlite3` command-line tool. The service uses Python's standard library, so there is no `pip install` step.

```sh
git clone https://github.com/Anas8665/wallet-service.git
cd wallet-service
python3 -m wallet
```

If you already have the repository, run `python3 -m wallet` from its root. Leave the server running in this terminal. It listens on `http://127.0.0.1:8000` by default. Press Ctrl+C to stop it.

The default database is `wallet.sqlite3` in the working directory. Restart with the same database file to retain balances. Set `WALLET_DB` to use another file or `WALLET_PORT` to use another port.

## API

Send JSON for requests with a body. Replace `{id}` with the account ID from the create response.

| Method and path | JSON request | Success |
| --- | --- | --- |
| `POST /accounts` | None | `201` with `account_id` and `balance_paise` |
| `POST /accounts/{id}/deposits` | `{"amount_paise": 1000}` | `200` with the updated account |
| `POST /transfers` | `{"from_account_id":"<source>","to_account_id":"<destination>","amount_paise":400}` | `200` with updated accounts under `from_account` and `to_account` |
| `GET /accounts/{id}/balance` | None | `200` with `account_id` and `balance_paise` |

For example, `curl -X POST http://127.0.0.1:8000/accounts` creates an account with zero paise.

Errors use `{"error":"code"}`. Invalid input and self-transfers return `400`, a missing account returns `404`, and insufficient funds or a resulting balance above SQLite's signed 64-bit integer limit returns `409`.

A transfer debits the source with a conditional SQL update inside a SQLite transaction, then credits the destination in the same transaction. SQLite serializes writers, and an error rolls back both changes.

## Retry a deposit or transfer

Send an optional `Idempotency-Key` header with deposits and transfers. Use a fresh UUID for each new operation and resend the same key with the same path and JSON body if the response is lost. Keys can contain 1–128 visible ASCII characters. JSON object field order and whitespace are ignored.

The service stores the successful response in SQLite in the same transaction as the balance change. A retry returns the original response, including the balances at the time of the original operation. Once a key has recorded a success, it is reserved across all deposit and transfer endpoints in that database. Using it with another path or body returns `409 idempotency_key_conflict`. Failed requests leave the key available for retry.

The retry window lasts **24 hours from the original success**. Retries do not extend it. At expiry, using the same key can execute a new operation and move money again, so stop automatic retries before the window closes.

The service prunes expired keys on startup and during successful keyed requests. SQLite can reuse the freed space for future writes, though the database file may stay the same size. Keys created before this change receive a full 24-hour window when the database is first opened by the upgraded service.

## Test

Run `python3 -m unittest discover -s tests -v`. The tests cover successful and refused transfers, competing transfers, and deposit and transfer retries.

### Manual walkthrough

In a second terminal, run these commands in order. Keep using that terminal so the account IDs stay available.

1. Create two accounts and deposit 1,000 paise into the source account.

   ```sh
   BASE=http://127.0.0.1:8000
   SOURCE=$(curl -fsS -X POST "$BASE/accounts" |
     python3 -c 'import json, sys; print(json.load(sys.stdin)["account_id"])')
   DEST=$(curl -fsS -X POST "$BASE/accounts" |
     python3 -c 'import json, sys; print(json.load(sys.stdin)["account_id"])')
   printf 'Source: %s\nDestination: %s\n' "$SOURCE" "$DEST"

   curl -fsS -X POST "$BASE/accounts/$SOURCE/deposits" \
     -H 'Content-Type: application/json' \
     -d '{"amount_paise":1000}'
   echo
   ```

   Both IDs should be 32 characters. The deposit response should show a balance of 1,000 paise.

2. Run the same transfer twice. Both responses should show 600 paise in the source account and 400 paise in the destination account.

   ```sh
   for attempt in 1 2; do
     curl -fsS -X POST "$BASE/transfers" \
       -H 'Content-Type: application/json' \
       -H "Idempotency-Key: manual-$SOURCE" \
       -d "{\"from_account_id\":\"$SOURCE\",\"to_account_id\":\"$DEST\",\"amount_paise\":400}"
     echo
   done
   ```

3. Try to transfer 601 paise. Expect HTTP `409` with `{"error":"insufficient_funds"}`. The two balance reads should still show 600 and 400 paise.

   ```sh
   curl -sS -i -X POST "$BASE/transfers" \
     -H 'Content-Type: application/json' \
     -d "{\"from_account_id\":\"$SOURCE\",\"to_account_id\":\"$DEST\",\"amount_paise\":601}"
   echo
   curl -fsS "$BASE/accounts/$SOURCE/balance"
   echo
   curl -fsS "$BASE/accounts/$DEST/balance"
   echo
   ```

4. To verify persistence, stop the server with Ctrl+C in the first terminal and run `python3 -m wallet` again from the same directory. Repeat the two balance reads in the second terminal and confirm the balances are still 600 and 400 paise.

### Inspect SQLite directly

Run these commands from the directory where you started the server. If you set `WALLET_DB`, use that file instead of `wallet.sqlite3`.

```sh
sqlite3 -readonly -header -column wallet.sqlite3 \
  'SELECT id AS account_id, balance AS balance_paise FROM accounts;'

sqlite3 -readonly -header -column wallet.sqlite3 \
  'SELECT key, path FROM idempotency_keys;'
```

Look for the two account IDs from the walkthrough and one saved row for the transfer key.
