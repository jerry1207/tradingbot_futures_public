"""Process-wide paths and flags. Tests mutate these attributes (not copies)."""
import os
from datetime import timezone, timedelta

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KST = timezone(timedelta(hours=9))
DAY_MS = 86_400_000
VERSION = "3.1.0-futures"
ECON_NET_ENABLED = True          # selftest sets False so the suite never touches the network
LEDGER_DIR = HERE                # selftest points this at a temp dir
