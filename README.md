# Wallet service

A small HTTP API for account balances, deposits, and transfers. All amounts are integer paise.

## Run

From the project directory, run `python3 -m wallet` with Python 3.11 or later. The API listens on `127.0.0.1:8000`. No dependencies need installing.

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

## Test

Run `python3 -m unittest discover -s tests -v`. The tests cover successful and refused transfers, competing transfers, and deposit and transfer retries.

## One thing I would change

Define a key retention period and prune older records. The API would document how long clients can safely retry a request, and the database could reclaim storage once that window closes.
