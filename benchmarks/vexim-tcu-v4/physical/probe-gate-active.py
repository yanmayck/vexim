"""Reproduce the GATE.ACTIVE.S.4 rule separately from the full ASAP7 audit."""
from klayout_drc import nm, projection


DESCRIPTION = "ASAP7 GATE.ACTIVE.S.4 diagnostic"
MODE = "deep"
THREADS = 1


def drc(deck):
    gate = deck.input(7, 0)
    cut = deck.input(10, 0)
    active = deck.input(11, 0)
    uncut_gate = gate - cut
    spacing = uncut_gate.separation(active, nm(9), projection).polygons().without_area(0)
    spacing.not_interacting(gate & active).output("GATE.ACTIVE.S.4", "Minimum horizontal spacing of 9 nm")
