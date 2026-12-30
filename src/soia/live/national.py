"""Metody krajowe V10, V12 i V13 dla jednego powiatu.

Wzory i progi są przeniesione ze skryptów `scripts/build_siren_osm_attenuated_ranges_v10.py`,
`build_decision_model_v12.py` i `build_soia_report_v13.py`; testy porównują je z oryginałem.
Różnica dotyczy danych: straty V10 mogą pochodzić z BDOT10k zamiast z OSM.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
from rasterio import features
from rasterio.transform import from_origin
from scipy import ndimage
from shapely.geometry import shape
from shapely.ops import unary_union

from .acoustics import R_REF_M, SPL_PROFILES, free_field_radius, profile_for_power
from .dataset import Grid

V10_CELL_M = 100.0
BUILDING_LOSS_DB = 10.0
# Kary V10 (CLUTTER_ATTENUATION_DB) przypisane do rodzajów pokrycia BDOT10k.
COVER_LOSS_DB: dict[str, dict[str, float]] = {
    "OT_PTLZ_A": {"las": 10.0, "zagajnik": 10.0, "zadrzewienie": 5.0},
    "OT_PTRK_A": {"*": 5.0},
    "OT_PTZB_A": {
        "jednorodzinna": 6.0, "wielorodzinna": 6.0, "handlowo-usługowa": 7.0,
        "przemysłowo-składowa": 8.0, "pozostała zabudowa": 3.0,
    },
    "OT_PTTR_A": {"roślinność trawiasta": 1.5, "uprawa na gruntach ornych": 1.0},
    "OT_PTUT_A": {"ogródki działkowe": 1.5, "*": 4.0},
    "OT_PTKM_A": {"*": 1.0},
    "OT_PTPL_A": {"*": 1.0},
    "OT_PTNZ_A": {"*": 8.0},
    "OT_PTWZ_A": {"*": 8.0},
    "OT_PTSO_A": {"*": 8.0},
    "OT_PTGN_A": {"*": 0.5},
    "OT_PTWP_A": {"*": 0.0},
}
# 95. percentyl ludności luk w kraju (V12, wydanie 2026.05); skala punktacji jest krajowa.
POP_REF = 122.81034457871822
MIN_GAP_POP = 1.0
MAX_SITE_DISTANCE_M = 2000.0


def national_grid(grid: Grid) -> Grid:
    """Siatka V10 (100 m) pokrywająca siatkę powiatu; obie mają narożnik w pełnych 100 m."""
    if grid.x0 % V10_CELL_M or grid.y0 % V10_CELL_M or V10_CELL_M % grid.cell:
        raise ValueError("Siatka powiatu nie jest zgodna z siatką V10")
    step = int(V10_CELL_M / grid.cell)
    return Grid(
        grid.x0, grid.y0, V10_CELL_M, math.ceil(grid.rows / step), math.ceil(grid.cols / step)
    )


def _blocks(grid: Grid, array: np.ndarray) -> np.ndarray:
    """Tablica [wiersz, i, kolumna, j]: komórki siatki powiatu wewnątrz komórek V10."""
    coarse = national_grid(grid)
    step = int(V10_CELL_M / grid.cell)
    padded = np.zeros((coarse.rows * step, coarse.cols * step), dtype=array.dtype)
    padded[: grid.rows, : grid.cols] = array
    return padded.reshape(coarse.rows, step, coarse.cols, step)


def refine(grid: Grid, coarse: np.ndarray) -> np.ndarray:
    step = int(V10_CELL_M / grid.cell)
    return np.repeat(np.repeat(coarse, step, 0), step, 1)[: grid.rows, : grid.cols]


def v10_levels(
    grid: Grid, loss_db: np.ndarray, sources: list[tuple[float, float, float]],
    minimum_db: float = 65.0,
) -> np.ndarray:
    """Poziom V10 w komórkach 100 m: pole swobodne najgłośniejszej syreny minus kara komórki.

    Syreny poza zasięgiem swobodnym progu nie liczą się, tak jak w oryginale (-inf).
    """
    target = national_grid(grid)
    best = np.full(target.shape, -np.inf, dtype=np.float32)
    for x, y, power in sources:
        spl = SPL_PROFILES[profile_for_power(power)]
        radius = free_field_radius(spl, minimum_db)
        c0 = max(0, math.floor((x - radius - target.x0) / V10_CELL_M))
        c1 = min(target.cols, math.ceil((x + radius - target.x0) / V10_CELL_M))
        r0 = max(0, math.floor((target.y0 - y - radius) / V10_CELL_M))
        r1 = min(target.rows, math.ceil((target.y0 - y + radius) / V10_CELL_M))
        if c0 >= c1 or r0 >= r1:
            continue
        xs = target.x0 + (np.arange(c0, c1) + 0.5) * V10_CELL_M
        ys = target.y0 - (np.arange(r0, r1) + 0.5) * V10_CELL_M
        distance = np.hypot(xs[None, :] - x, ys[:, None] - y)
        level = spl - 20.0 * np.log10(np.maximum(distance, R_REF_M) / R_REF_M)
        level[distance > radius] = -np.inf
        np.maximum(best[r0:r1, c0:c1], level, out=best[r0:r1, c0:c1])
    return best - loss_db


def dominant_loss(classes: np.ndarray, values: list[float], step: int) -> np.ndarray:
    """Kara klasy zajmującej największą część komórki V10; klasa 0 oznacza brak danych.

    Oryginał bierze ostatni obiekt dotykający komórki. Pokrycie BDOT10k jest ciągłe,
    więc o wyniku decydowałaby wtedy kolejność obiektów w pliku.
    """
    rows, cols = classes.shape[0] // step, classes.shape[1] // step
    blocks = classes.reshape(rows, step, cols, step)
    counts = np.stack([(blocks == i).sum((1, 3)) for i in range(1, len(values))])
    loss = np.asarray(values[1:], dtype=np.float32)[counts.argmax(0)]
    return np.where(counts.max(0) > 0, loss, 0).astype(np.float32)


# -- V12: luki i punktacja -----------------------------------------------------------------


def priority_score(
    pop_outside: float, risk: int, outside_share: float, pop_per_ha: float,
    pop_ref: float = POP_REF,
) -> float:
    population = 0.0
    if pop_ref > 0:
        population = 40.0 * min(
            1.0, math.log1p(max(0.0, pop_outside)) / math.log1p(max(1.0, pop_ref))
        )
    risk_part = 25.0 if risk >= 2 else 12.5 if risk == 1 else 0.0
    share = 20.0 * min(1.0, max(0.0, outside_share))
    concentration = 15.0 * min(1.0, max(0.0, pop_per_ha) / 50.0)
    return round(population + risk_part + share + concentration, 2)


def recommended_power(pop_outside: float, area_ha: float) -> int:
    if pop_outside >= 1000 or area_ha >= 100:
        return 1200
    if pop_outside >= 300 or area_ha >= 25:
        return 900
    if pop_outside >= 100 or area_ha >= 5:
        return 600
    return 300


def find_gaps(
    grid: Grid, levels: np.ndarray, risk: np.ndarray, population: np.ndarray, gmina: np.ndarray,
    threshold_db: float = 65.0,
) -> list[dict[str, Any]]:
    """Luki V12: spójne obszary w strefie powodziowej (ISOK) poniżej progu, z ludnością."""
    risk100 = _blocks(grid, risk).max((1, 3))
    inside = _blocks(grid, (gmina > 0).astype(np.uint8)).max((1, 3)) > 0
    # Granica powiatu przecina luki krajowe; tutaj liczy się tylko część w powiecie.
    labels, _ = ndimage.label(
        (risk100 > 0) & (levels < threshold_db) & inside, structure=np.ones((3, 3), np.uint8)
    )
    fine = refine(grid, labels)
    size = int(gmina.max()) + 1
    in_risk = refine(grid, risk100) > 0
    total = np.bincount(gmina[in_risk], weights=population[in_risk], minlength=size)
    outside = np.bincount(gmina[fine > 0], weights=population[fine > 0], minlength=size)
    share = np.divide(outside, total, out=np.zeros(size), where=total > 0)
    gaps = []
    for gap_id, box in enumerate(ndimage.find_objects(labels), 1):
        cells = labels[box] == gap_id
        step = int(V10_CELL_M / grid.cell)
        window = tuple(slice(s.start * step, s.stop * step) for s in box)
        member = fine[window] == gap_id
        weights = np.bincount(
            gmina[window][member], weights=population[window][member], minlength=size
        )
        weights[0] = 0
        people = float(weights.sum())
        if people < MIN_GAP_POP:
            continue
        code = int(weights.argmax())
        area = float(cells.sum()) * V10_CELL_M**2 / 1e4
        level = int(risk100[box][cells].max())
        score = priority_score(people, level, float(share[code]), people / area)
        likely = score >= 60 and people >= 100 and people / area >= 5
        corner = from_origin(
            grid.x0 + box[1].start * V10_CELL_M, grid.y0 - box[0].start * V10_CELL_M,
            V10_CELL_M, V10_CELL_M,
        )
        outline = unary_union([
            shape(geometry) for geometry, _ in features.shapes(
                cells.astype(np.uint8), mask=cells, transform=corner
            )
        ])
        point = outline.representative_point()
        gaps.append({
            "x": point.x, "y": point.y,
            "population": people, "area_ha": area, "risk": level, "gmina": code,
            "score": score, "new_siren_likely": likely,
        })
    return sorted(gaps, key=lambda gap: (-gap["score"], -gap["population"]))


# -- V13: kandydaci ------------------------------------------------------------------------


def v13_candidates(
    gaps: list[dict[str, Any]], sites: list[dict[str, Any]],
    max_distance_m: float = MAX_SITE_DISTANCE_M,
) -> list[dict[str, Any]]:
    """Najbliższy budynek publiczny do 2 km od luki, inaczej punkt w luce."""
    xs = np.array([site["x"] for site in sites])
    ys = np.array([site["y"] for site in sites])
    rows = []
    for gap in gaps:
        site = None
        if len(xs):
            distance = np.hypot(xs - gap["x"], ys - gap["y"])
            nearest = int(distance.argmin())
            if distance[nearest] <= max_distance_m:
                site = sites[nearest]
        rows.append({
            "gap": gap, "site": site,
            "x": site["x"] if site else gap["x"], "y": site["y"] if site else gap["y"],
            "power": recommended_power(gap["population"], gap["area_ha"]),
            "score": round(min(100.0, gap["score"] + (5.0 if site else 0.0)), 2),
            "action": "nowa_syrena" if gap["new_siren_likely"] else "walidacja_terenowa",
        })
    return rows
