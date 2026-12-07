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

## Test

Run `python3 -m unittest discover -s tests -v`. The tests exercise a full-balance transfer, an insufficient-funds refusal, and two simultaneous transfers that compete for the same funds.

## One thing I would change

Add idempotency keys to deposits and transfers. I would store the key, request parameters, and result in the same database transaction as the balance update so a retry after a lost response can return the original result without moving funds again.
