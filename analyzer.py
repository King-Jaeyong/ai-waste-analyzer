"""Compatibility entry point for source checkouts."""

from ai_waste_analyzer.analyzer import *  # noqa: F403
from ai_waste_analyzer.analyzer import main

if __name__ == "__main__":
    raise SystemExit(main())
