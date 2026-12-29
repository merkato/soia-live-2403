import math

import numpy as np
import pytest

pytest.importorskip("numba")

from soia.live.acoustics import (  # noqa: E402
    AcousticParams,
    compute_footprint,
    decode_level,
    encode_level,
    free_field_radius,
)

CELL = 10.0
SIZE = 1000  # 10 km
GRID = 25.0


def run(relief=None, forest=None, built=None, power=600, height=10.0, **params):
    zeros = np.zeros((SIZE, SIZE), dtype=np.float32)
    n = int(SIZE * CELL / GRID)
    fp = compute_footprint(
        x=5000.0, y=5000.0, height_m=height, power_w=power,
        terrain=zeros if relief is None else relief,
        forest=np.zeros((SIZE, SIZE), np.uint8) if forest is None else forest,
        built=np.zeros((SIZE, SIZE), np.uint8) if built is None else built,
        terrain_origin=(0.0, 10000.0), terrain_cell=CELL,
        mask=np.ones((n, n), dtype=bool), grid_origin=(0.0, 10000.0), grid_cell=GRID,
        params=AcousticParams(**params),
    )
    full = np.zeros((n, n), np.uint8)
    full[fp.window] = fp.levels
    return full


def at(levels, x, y):
    return float(decode_level(levels[int((10000 - y) / GRID), int(x / GRID)]))


def test_free_field_matches_v10_formula_and_terrain_only_attenuates():
    free = run(terrain=False)
    distance = math.hypot(2012.5, 12.5)
    assert at(free, 7000, 5000) == pytest.approx(109 - 20 * math.log10(distance / 30), abs=0.3)
    assert (run() <= free).all()


def test_ridge_shadows_the_far_side_only():
    ridge = np.zeros((SIZE, SIZE), dtype=np.float32)
    ridge[:, 600:606] = 80.0  # grzbiet 1 km na wschód od syreny
    flat, shadowed = run(power=1200), run(relief=ridge, power=1200)
    assert at(flat, 6500, 5000) - at(shadowed, 6500, 5000) > 10
    assert at(shadowed, 3500, 5000) == at(flat, 3500, 5000)


def test_screening_loss_is_capped():
    wall = np.zeros((SIZE, SIZE), dtype=np.float32)
    wall[:, 510:512] = 2000.0
    assert at(run(power=1200), 5400, 5000) - at(run(relief=wall, power=1200), 5400, 5000) <= 25.5


def test_forest_and_housing_attenuate_receivers_inside():
    forest = np.zeros((SIZE, SIZE), np.uint8)
    forest[:, 600:] = 1
    built = np.zeros((SIZE, SIZE), np.uint8)
    built[:, 600:] = 25
    base = run(power=1200)
    for kwargs in ({"forest": forest}, {"built": built}):
        changed = run(power=1200, **kwargs)
        assert 5 < at(base, 6500, 5000) - at(changed, 6500, 5000) <= 10.25
        assert at(base, 5500, 5000) == at(changed, 5500, 5000)


def test_higher_mast_never_worse_behind_a_hill():
    hill = np.zeros((SIZE, SIZE), dtype=np.float32)
    hill[:, 550:560] = 15.0
    low, high = run(relief=hill, height=5), run(relief=hill, height=30)
    assert at(high, 6500, 5000) > at(low, 6500, 5000)


def test_quantisation_keeps_thresholds_exact():
    for threshold in (65.0, 70.0, 75.0):
        assert decode_level(np.array([encode_level(threshold)]))[0] == threshold
        assert encode_level(threshold - 0.01) < encode_level(threshold)


def test_radius_matches_published_table():
    assert round(free_field_radius(103, 65)) == 2383
    assert round(free_field_radius(115, 65)) == 9487
