#!/usr/bin/env python3
"""Book configured custom keys, alone and with geo, for real-GAM inspection."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tests.manual._gam_smoke_helpers import targeting_main

if __name__ == "__main__":
    targeting_main()
