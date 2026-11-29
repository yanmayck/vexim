"""Run the ORFS deck with fewer workers while preserving its rules."""
import os
from pathlib import Path
import sys

from klayout_drc import load_deck

platform = os.environ["PLATFORM"]
kind = "lvs" if Path(sys.argv[0]).name == "klayout_lvs.py" else "drc"
source = Path(os.environ["PLATFORM_DIR"]) / kind / f"{platform}_{kind}.py"
deck = load_deck(source)
THREADS = 1 if kind == "lvs" else 2
if kind == "lvs":
    lvs = deck.lvs
else:
    DESCRIPTION = deck.DESCRIPTION
    MODE = deck.MODE
    drc = deck.drc
