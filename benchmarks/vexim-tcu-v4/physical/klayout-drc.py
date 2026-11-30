"""Run the ASAP7 rules with two workers and log each completed check."""
import os
from pathlib import Path

from klayout_drc import load_deck


rules = load_deck(Path(os.environ["PLATFORM_DIR"]) / "drc/asap7_drc.py")
DESCRIPTION = rules.DESCRIPTION
MODE = rules.MODE
THREADS = 2


def drc(deck):
    output = deck.output

    def log_check(data, name, description=None):
        output(data, name, description)
        deck.info(f"TCU_DRC_CHECK {name} cumulative_items={deck.rdb.num_items()}")

    deck.output = log_check
    rules.drc(deck)
