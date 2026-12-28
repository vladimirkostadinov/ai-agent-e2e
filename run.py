#!/usr/bin/env python3
"""Thin wrapper: python3 run.py [args]  (see agent_e2e/cli.py for flags)."""
import sys

from agent_e2e.cli import main

if __name__ == "__main__":
    sys.exit(main())
