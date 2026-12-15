"""Entrypoint for `python -m nx_proxy`."""

from __future__ import annotations

from nx_proxy.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
