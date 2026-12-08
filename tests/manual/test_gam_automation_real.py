#!/usr/bin/env python3
"""Explicit real-GAM booking/lifecycle smoke; use only designated test resources."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tests.manual._gam_smoke_helpers import main

if __name__ == "__main__":
    main()
