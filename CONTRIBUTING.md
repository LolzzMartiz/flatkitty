# Contributing to FlatSplit

Thanks for helping. Please read the [Code of Conduct](CODE_OF_CONDUCT.md) first.

## Dev setup

Prerequisites: Linux or macOS (Windows: WSL2), Python 3.12, [uv](https://docs.astral.sh/uv/), make.

```sh
make venv            # .venv with pinned dependencies from requirements.lock.txt
cp .env.example .env
make dev             # http://127.0.0.1:8790, throwaway data in data-dev/
```

To change dependencies, edit `requirements.in` and run `make lock`.

## Tests

```sh
make test            # pytest
make check           # pytest plus the golden extraction eval (this is what CI runs)
```

New behaviour needs a test. Test data must be synthetic: never commit real names, card digits,
addresses or messages.

## Code style

- Python 3.12, type hints where they help, small functions, no new dependencies without a reason.
- Match the surrounding code. Keep comments for the why, not the what.
- Money is stored as integer paise; dates as `YYYY-MM-DD`.
- Some code comments carry old `T-NNNN` references; these are historical and have no public meaning.

## Pull request flow

1. Open an issue first for anything large.
2. Fork, branch from `main`, keep the change focused.
3. Run `make check` and make sure it passes.
4. Open a PR using the template; describe what and why.
5. A maintainer reviews; address comments by pushing more commits.

## Sign-off (DCO)

Every commit must carry a Developer Certificate of Origin sign-off, certifying you have the right to
submit it under the project's licence (see https://developercertificate.org):

```
Signed-off-by: Your Name <you@example.com>
```

Add it with `git commit -s`.

## Security issues

Do not open public issues for vulnerabilities; see [SECURITY.md](SECURITY.md).
