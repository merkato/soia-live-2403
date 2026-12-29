"""Dobór miejsc na nowe syreny dla wszystkich mieszkańców, liczony modelem terenowym.

Zachłanne maksymalne pokrycie: w każdym kroku wygrywa miejsce, które obejmuje najwięcej
osób pozostających poza zasięgiem. Wynik jest co najmniej w 63% tak dobry jak najlepszy
możliwy zestaw spośród tych samych miejsc.
"""

from __future__ import annotations

from typing import Any

import numpy as np

from .dataset import Grid

MAST_BLOCK_M = 500.0
MAST_MIN_PEOPLE = 30.0
MAST_SITE_DISTANCE_M = 1000.0


def mast_sites(
    grid: Grid, uncovered: np.ndarray, sites: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Maszty wolnostojące tam, gdzie mieszkają ludzie poza zasięgiem, a brak budynku publicznego."""
    step = max(1, round(MAST_BLOCK_M / grid.cell))
    rows, cols = -(-grid.rows // step), -(-grid.cols // step)
    padded = np.zeros((rows * step, cols * step), dtype=np.float64)
    padded[: grid.rows, : grid.cols] = uncovered
    blocks = padded.reshape(rows, step, cols, step).transpose(0, 2, 1, 3).reshape(rows, cols, -1)
    xs, ys = (np.array([site[axis] for site in sites]) for axis in ("x", "y"))
    masts = []
    for r, c in zip(*np.nonzero(blocks.sum(2) >= MAST_MIN_PEOPLE), strict=True):
        i, j = divmod(int(blocks[r, c].argmax()), step)
        row, col = int(r) * step + i, int(c) * step + j
        x = grid.x0 + (col + 0.5) * grid.cell
        y = grid.y0 - (row + 0.5) * grid.cell
        if len(xs) and np.hypot(xs - x, ys - y).min() <= MAST_SITE_DISTANCE_M:
            continue
        masts.append({"id": f"M{row}-{col}", "x": x, "y": y, "kind": "maszt wolnostojący"})
    return masts


def choose(
    reach: list[np.ndarray], people: np.ndarray, count: int, minimum: float = 1.0,
) -> list[tuple[int, float]]:
    """Kolejne wybory (indeks miejsca, liczba nowych osób).

    reach[i] to indeksy zaludnionych komórek w zasięgu miejsca i, a people to ludność
    komórek, które są jeszcze poza zasięgiem. Zysk miejsca nigdy nie rośnie, więc
    wystarczy przeliczać miejsca, których dawny zysk przekracza najlepszy bieżący.
    """
    left = people.astype(np.float64).copy()
    bound = np.array([left[cells].sum() for cells in reach])
    chosen = []
    while len(chosen) < count and len(bound):
        best, gain = -1, 0.0
        for i in np.argsort(-bound, kind="stable"):
            if bound[i] <= gain:
                break
            bound[i] = left[reach[i]].sum()
            if bound[i] > gain:
                best, gain = int(i), float(bound[i])
        if best < 0 or gain < minimum:
            break
        chosen.append((best, gain))
        left[reach[best]] = 0
        bound[best] = 0
    return chosen
