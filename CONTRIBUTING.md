# Contributing to Vesper

Thanks for your interest in improving Vesper.

## Principles

- **Stdlib only:** Core runtime and installer code must stay Python 3.11+ standard library only with zero external dependencies.
- **Privacy first:** Never weaken visibility gates, `--state` separation, or SHA-256 verification.
- **Small, verified changes:** Every bug fix or behavior change needs an offline regression test in `tests/`.

## Running Tests

```sh
python3 -B -m unittest discover -s tests -q
```

To verify the clean release package and zero-install smoke test:

```sh
python3 -B scripts/build_release.py --smoke-test
```

## Pull Requests

1. Keep changes focused on a single topic.
2. Add or update tests covering the change.
3. Ensure the full test suite passes on macOS, Linux, and Windows CI.
