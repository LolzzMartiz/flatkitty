# FlatKitty

**The shared-flat money pot that keeps itself.** FlatKitty (the app is called FlatSplit inside) is a self-hosted expense
tracker for flatmates. It reads your order receipts and bank/UPI alerts, works out who paid for what, and keeps a
running "who owes whom" with one-tap settle-up. Your data stays on your own machine.

[![CI](https://github.com/LolzzMartiz/flatkitty/actions/workflows/ci.yml/badge.svg)](https://github.com/LolzzMartiz/flatkitty/actions/workflows/ci.yml)
[![Licence: AGPL v3](https://img.shields.io/badge/licence-AGPL--3.0-blue.svg)](LICENSE)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)
![Tests](https://img.shields.io/badge/tests-566%20passing-brightgreen.svg)
[![PRs welcome](https://img.shields.io/badge/PRs-welcome-brightgreen.svg)](CONTRIBUTING.md)

## Why FlatKitty

- **No typing.** Receipts and bank alerts become ledger entries on their own; only unsure items land in "Needs review".
- **Built for Indian flats.** Understands UPI debit/credit alerts, card bills, refunds, reversals and the usual food,
  grocery and rental apps, with a golden test set of real-world message shapes (all synthetic data).
- **Self-hosted and private.** FastAPI + SQLite, one database file per household. No cloud account, no tracking.
- **Runs anywhere.** `make dev` on a laptop, or Docker Compose on a 1 GB free-tier VM.
- **Safe to change.** 566 tests plus a golden extraction eval run on every pull request.

Built with FastAPI and SQLite, with a plain HTML/JS front end (no build step).

## Features

- Inbound parsing of order receipts and bank alerts into ledger entries, with a "Needs review" queue for unsure items
- Per-order splits between flatmates and running balances, with settle-up
- Recurring payments and subscriptions
- Email login, multi-household (one database per household)
- Optional local LLM fallback for extraction (off by default)
- Optional integrations behind configuration: SMS relay, Gmail, email worker, edge worker

## Quickstart (local)

Prerequisites: Linux or macOS, Python 3.12, [uv](https://docs.astral.sh/uv/), and make.
On Windows, use WSL2.

```sh
git clone <this repository>
cd flatkitty
cp .env.example .env
make venv      # creates .venv and installs pinned dependencies
make dev       # starts the server on http://127.0.0.1:8790
```

Open http://127.0.0.1:8790. The first screen asks you to set an owner PIN; do this from the same machine (localhost). `make dev` uses a
throwaway data directory (`data-dev/`) and needs no further configuration.

## Self-hosting

See [DEPLOY.md](DEPLOY.md) for running FlatSplit with Docker Compose on a server.

## Tests

```sh
make check     # test suite plus the golden extraction eval
```

## Contributing and security

See [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md) and
[CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md). Privacy notes for operators are in [PRIVACY.md](PRIVACY.md).
Third-party licences are in [LICENSES/](LICENSES/).

## Licence

FlatKitty is free software under the [GNU Affero General Public License v3.0](LICENSE) (AGPL-3.0-only).
If you run a modified version as a network service, you must offer its source to your users.
