"""Propagacja dźwięku syreny nad rzeczywistym terenem.

Schemat tłumienia opiera się na ISO 9613-2 dla jednego pasma zastępczego:

    L = SPL30 - 20 log10(d / 30) - A_atm - max(A_gr, D_z) - min(A_fol + A_hous, limit)

Obliczenie jest wykonywane w układzie biegunowym: z syreny wychodzi pęk promieni,
a na każdym z nich górna otoczka profilu terenu jest aktualizowana przyrostowo.
Dzięki temu koszt rośnie z liczbą próbek promieni, a nie z iloczynem
"odbiorniki x długość profilu", i jedna syrena liczy się w ułamku sekundy.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass

import numpy as np
from numba import njit, prange

R_REF_M = 30.0

# Profile SPL zgodne z modelem krajowym V10 (dB(A) w odległości 30 m).
SPL_PROFILES = {300: 103.0, 600: 109.0, 900: 112.0, 1200: 115.0}

# Kwantyzacja poziomu: uint8, krok 0,25 dB, 0 = poza zasięgiem obliczeń.
LEVEL_BASE_DB = 52.0
LEVEL_STEP_DB = 0.25


@dataclass(frozen=True)
class AcousticParams:
    threshold_db: float = 65.0
    frequency_hz: float = 500.0
    speed_of_sound: float = 340.0
    # ISO 9613-1: 500 Hz, 10 stopni C, wilgotność 70%.
    air_db_per_km: float = 1.9
    receiver_height_m: float = 1.5
    canopy_height_m: float = 20.0
    roof_height_m: float = 8.0
    forest_db_per_m: float = 0.05
    forest_max_m: float = 200.0
    housing_window_m: float = 500.0
    housing_max_db: float = 10.0
    misc_max_db: float = 15.0
    single_barrier_max_db: float = 20.0
    multi_barrier_max_db: float = 25.0
    ray_step_m: float = 10.0
    arc_step_m: float = 20.0
    # False wyłącza rzeźbę i pokrycie terenu (porównanie z polem swobodnym).
    terrain: bool = True

    def as_dict(self) -> dict[str, float | bool]:
        return asdict(self)


def profile_for_power(power_w: float) -> int:
    """Klasa mocy według tych samych progów co skrypt V10."""
    if power_w <= 450:
        return 300
    if power_w <= 750:
        return 600
    if power_w <= 1050:
        return 900
    return 1200


def free_field_radius(spl30: float, threshold_db: float) -> float:
    return R_REF_M * 10 ** ((spl30 - threshold_db) / 20.0)


def encode_level(level_db: float) -> int:
    return int(min(255, max(0, math.floor((level_db - LEVEL_BASE_DB) / LEVEL_STEP_DB))))


def decode_level(code: np.ndarray) -> np.ndarray:
    return LEVEL_BASE_DB + code.astype(np.float32) * LEVEL_STEP_DB


@njit(cache=True, inline="always")
def _bilinear(grid, x, y, x0, y0, cell):
    """Interpolacja między środkami komórek; (x0, y0) to lewy górny narożnik."""
    fc = (x - x0) / cell - 0.5
    fr = (y0 - y) / cell - 0.5
    rows, cols = grid.shape
    fc = min(max(fc, 0.0), cols - 1.001)
    fr = min(max(fr, 0.0), rows - 1.001)
    c = int(fc)
    r = int(fr)
    u = fc - c
    v = fr - r
    return (
        (grid[r, c] * (1 - u) + grid[r, c + 1] * u) * (1 - v)
        + (grid[r + 1, c] * (1 - u) + grid[r + 1, c + 1] * u) * v
    )


@njit(cache=True, inline="always")
def _nearest(grid, x, y, x0, y0, cell):
    r = min(max(int((y0 - y) / cell), 0), grid.shape[0] - 1)
    c = min(max(int((x - x0) / cell), 0), grid.shape[1] - 1)
    return float(grid[r, c])


@njit(cache=True)
def _screening(hull_d, hull_z, top, d, zr, wavelength, single_max, multi_max):
    """Tłumienie ekranu D_z na otoczce profilu oraz odległości krawędzi.

    hull[0] to syrena, hull[1..top] to wierzchołki otoczki terenu. Zwraca też
    indeks ostatniej krawędzi (0 = widoczność bezpośrednia) i pierwszej.
    """
    # Wierzchołki poniżej linii do odbiornika nie dotykają "naciągniętej nici".
    k = top
    while k >= 1:
        slope_prev = (hull_z[k] - hull_z[k - 1]) / (hull_d[k] - hull_d[k - 1])
        slope_next = (zr - hull_z[k]) / (d - hull_d[k])
        if slope_next < slope_prev:
            break
        k -= 1
    if k == 0:
        return 0.0, 0
    length = 0.0
    for i in range(1, k + 1):
        length += math.hypot(hull_d[i] - hull_d[i - 1], hull_z[i] - hull_z[i - 1])
    edges = length - math.hypot(hull_d[1] - hull_d[0], hull_z[1] - hull_z[0])
    first = length - edges
    last = math.hypot(d - hull_d[k], zr - hull_z[k])
    direct = math.hypot(d, zr - hull_z[0])
    z = max(length + last - direct, 1e-6)
    c3 = 1.0
    limit = single_max
    if edges > 1.0:
        ratio = (5.0 * wavelength / edges) ** 2
        c3 = (1.0 + ratio) / (1.0 / 3.0 + ratio)
        limit = multi_max
    k_met = math.exp(-math.sqrt(first * last * direct / (2.0 * z)) / 2000.0)
    dz = 10.0 * math.log10(3.0 + 20.0 / wavelength * c3 * z * k_met)
    return min(dz, limit), k


@njit(cache=True, parallel=True)
def _cast_rays(
    terrain, forest, built, x0, y0, cell, sx, sy, zs, hs, spl30, radius,
    n_az, step, wavelength, air_db_m, hr, canopy, roof, forest_db, forest_max,
    housing_window, housing_max, misc_max, single_max, multi_max,
):
    n_r = int(math.ceil(radius / step)) + 1
    out = np.full((n_az, n_r), -999.0, dtype=np.float32)
    for a in prange(n_az):
        theta = 2.0 * math.pi * a / n_az
        ux = math.sin(theta)
        uy = math.cos(theta)
        hull_d = np.empty(n_r + 1, dtype=np.float64)
        hull_z = np.empty(n_r + 1, dtype=np.float64)
        cum_forest = np.zeros(n_r + 1, dtype=np.float64)
        cum_built = np.zeros(n_r + 1, dtype=np.float64)
        hull_d[0] = 0.0
        hull_z[0] = zs
        top = 0
        ground_sum = zs - hs
        out[a, 0] = spl30
        for i in range(1, n_r):
            d = i * step
            x = sx + ux * d
            y = sy + uy * d
            zg = _bilinear(terrain, x, y, x0, y0, cell)
            cum_forest[i] = cum_forest[i - 1] + _nearest(forest, x, y, x0, y0, cell) * step
            cum_built[i] = cum_built[i - 1] + _nearest(built, x, y, x0, y0, cell) * 0.01 * step
            ground_sum += zg
            zr = zg + hr

            dz, k = _screening(
                hull_d, hull_z, top, d, zr, wavelength, single_max, multi_max
            )
            hm = max(0.5 * (zs + zr) - ground_sum / (i + 1), 0.0)
            agr = max(0.0, 4.8 - (2.0 * hm / d) * (17.0 + 300.0 / d))

            # Las i zabudowa tłumią tylko tam, gdzie tor biegnie poniżej koron/dachów,
            # czyli przy odbiorniku i przy syrenie.
            grad_r = (hull_z[k] - zr) / (d - hull_d[k])
            reach_f = canopy / grad_r if grad_r > 1e-4 else 1e9
            reach_b = roof / grad_r if grad_r > 1e-4 else 1e9
            j = max(0, i - int(min(forest_max, reach_f, d) / step + 0.5))
            len_f = cum_forest[i] - cum_forest[j]
            m = max(0, i - int(min(housing_window, reach_b, d) / step + 0.5))
            built_m = cum_built[i] - cum_built[m]
            if hs < canopy:
                if k >= 1:
                    grad_s = (hull_z[1] - zs) / hull_d[1]
                else:
                    grad_s = (zr - zs) / d
                reach_s = (canopy - hs) / grad_s if grad_s > 1e-4 else 1e9
                e = min(j, int(min(forest_max, reach_s) / step + 0.5))
                len_f += cum_forest[e]
            a_fol = forest_db * min(len_f, forest_max) if len_f >= 20.0 else 0.0
            a_hous = min(0.1 * built_m, housing_max)

            dist = max(math.hypot(d, zr - zs), R_REF_M)
            out[a, i] = (
                spl30
                - 20.0 * math.log10(dist / R_REF_M)
                - air_db_m * dist
                - max(agr, dz)
                - min(a_fol + a_hous, misc_max)
            )

            # Dołożenie gruntu do otoczki górnej (Graham, promień rośnie monotonicznie).
            while top >= 1 and (
                (hull_z[top] - hull_z[top - 1]) * (d - hull_d[top])
                <= (zg - hull_z[top]) * (hull_d[top] - hull_d[top - 1])
            ):
                top -= 1
            top += 1
            hull_d[top] = d
            hull_z[top] = zg
    return out


@njit(cache=True, parallel=True)
def _polar_to_grid(polar, mask, gx0, gy0, gcell, row0, col0, nrows, ncols, sx, sy, radius, step, base, qstep):
    n_az, n_r = polar.shape
    out = np.zeros((nrows, ncols), dtype=np.uint8)
    for r in prange(nrows):
        y = gy0 - (row0 + r + 0.5) * gcell
        for c in range(ncols):
            if not mask[row0 + r, col0 + c]:
                continue
            x = gx0 + (col0 + c + 0.5) * gcell
            dx = x - sx
            dy = y - sy
            d = math.hypot(dx, dy)
            if d > radius:
                continue
            az = math.atan2(dx, dy) / (2.0 * math.pi) * n_az
            a = int(math.floor(az + 0.5)) % n_az
            i = min(int(d / step + 0.5), n_r - 1)
            code = math.floor((polar[a, i] - base) / qstep)
            if code > 0:
                out[r, c] = min(code, 255)
    return out


@dataclass(frozen=True)
class Footprint:
    """Poziom jednej syreny w wycinku siatki obliczeniowej."""

    row0: int
    col0: int
    levels: np.ndarray

    @property
    def window(self) -> tuple[slice, slice]:
        rows, cols = self.levels.shape
        return slice(self.row0, self.row0 + rows), slice(self.col0, self.col0 + cols)


def compute_footprint(
    *,
    x: float,
    y: float,
    height_m: float,
    power_w: float,
    terrain: np.ndarray,
    forest: np.ndarray,
    built: np.ndarray,
    terrain_origin: tuple[float, float],
    terrain_cell: float,
    mask: np.ndarray,
    grid_origin: tuple[float, float],
    grid_cell: float,
    params: AcousticParams,
) -> Footprint:
    spl30 = SPL_PROFILES[profile_for_power(power_w)]
    radius = free_field_radius(spl30, params.threshold_db)
    gx0, gy0 = grid_origin
    rows, cols = mask.shape
    col0 = max(0, int((x - radius - gx0) // grid_cell))
    col1 = min(cols, int((x + radius - gx0) // grid_cell) + 1)
    row0 = max(0, int((gy0 - y - radius) // grid_cell))
    row1 = min(rows, int((gy0 - y + radius) // grid_cell) + 1)
    if col0 >= col1 or row0 >= row1:
        return Footprint(0, 0, np.zeros((0, 0), dtype=np.uint8))

    if params.terrain:
        zs = _bilinear(terrain, x, y, *terrain_origin, terrain_cell) + height_m
        n_az = max(360, int(math.ceil(2 * math.pi * radius / params.arc_step_m)))
        polar = _cast_rays(
            terrain, forest, built, *terrain_origin, terrain_cell, x, y, zs, height_m,
            spl30, radius, n_az, params.ray_step_m,
            params.speed_of_sound / params.frequency_hz, params.air_db_per_km / 1000.0,
            params.receiver_height_m, params.canopy_height_m, params.roof_height_m,
            params.forest_db_per_m, params.forest_max_m, params.housing_window_m,
            params.housing_max_db, params.misc_max_db, params.single_barrier_max_db,
            params.multi_barrier_max_db,
        )
    else:
        d = np.arange(int(math.ceil(radius / params.ray_step_m)) + 1) * params.ray_step_m
        line = spl30 - 20 * np.log10(np.maximum(d, R_REF_M) / R_REF_M)
        polar = np.tile(line.astype(np.float32), (8, 1))
    levels = _polar_to_grid(
        polar, mask, gx0, gy0, grid_cell, row0, col0, row1 - row0, col1 - col0,
        x, y, radius, params.ray_step_m, LEVEL_BASE_DB, LEVEL_STEP_DB,
    )
    return Footprint(row0, col0, levels)
