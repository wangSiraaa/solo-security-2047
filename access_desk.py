"""Backwards-compatible entry point for the relay intake desk."""
import sys

from desk.cli import main

if __name__ == "__main__":
    sys.exit(main())
