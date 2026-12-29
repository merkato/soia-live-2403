import zipfile
from types import SimpleNamespace

import numpy as np
import pytest

pytest.importorskip("numba")

import rasterio  # noqa: E402
from rasterio.enums import Resampling  # noqa: E402
from rasterio.io import MemoryFile  # noqa: E402
from rasterio.transform import from_origin  # noqa: E402

from soia.live import sources  # noqa: E402
from soia.live.dataset import Grid  # noqa: E402
from soia.live.prepare import add_points, built_share, grid_for_bounds  # noqa: E402

GRID = Grid(480000.0, 220000.0, 10.0, 30, 40)


def geotiff(array, box):
    rows, cols = array.shape
    transform = from_origin(box[0], box[3], (box[2] - box[0]) / cols, (box[3] - box[1]) / rows)
    with MemoryFile() as memory:
        with memory.open(driver="GTiff", height=rows, width=cols, count=1, dtype="float32",
                         crs="EPSG:2180", transform=transform) as dst:
            dst.write(array.astype("float32"), 1)
        return memory.read()


def test_grid_covers_buffered_bounds():
    grid = grid_for_bounds((468805.3, 183003.2, 501261.5, 230131.9), 10.0, 10_000)
    west, south, east, north = grid.bounds
    assert west <= 458805.3 and south <= 173003.2 and east >= 511261.5 and north >= 240131.9


def test_population_and_built_share():
    xs, ys = np.array([480005.0, 480005.0, 1.0]), np.array([219995.0, 219995.0, 1.0])
    pop = add_points(GRID, xs, ys, np.array([2.0, 3.0, 99.0]))
    assert pop[0, 0] == 5 and pop.sum() == 5
    centre = np.array([480155.0]), np.array([219855.0])
    assert built_share(GRID, *centre, np.array([1000.0])).max() == 40


def test_gugik_tiles_are_assembled_and_gaps_filled(tmp_path, monkeypatch):
    requested = []

    def fake_get(self, url, timeout, params):
        box = [float(v) for v in params["BBOX"].split(",")]
        requested.append((params["WIDTH"], params["HEIGHT"]))
        xs = box[0] + (np.arange(params["WIDTH"]) + 0.5) * 10
        data = np.tile(xs - 480000 + 100, (params["HEIGHT"], 1))
        data[:, xs > 480350] = 0  # poza Polską
        content = geotiff(data, box)
        return SimpleNamespace(content=content, text="", raise_for_status=lambda: None)

    monkeypatch.setattr(sources.requests.Session, "get", fake_get)
    terrain = sources.gugik_terrain(GRID, tmp_path, tile_cells=25)
    assert sorted(set(requested)) == [(15, 5), (15, 25), (25, 5), (25, 25)]
    assert terrain[0, 0] == 105 and terrain[-1, 30] == 405
    assert np.isnan(terrain[:, 36:]).all()
    fallback = np.where(np.isnan(terrain), 500, terrain) - 2
    blended = sources.blend_terrain(terrain, fallback)
    assert np.isfinite(blended).all() and blended[0, 39] == 500


def test_gugik_service_exception_is_reported(tmp_path, monkeypatch):
    reply = SimpleNamespace(content=b"<ServiceException/>", text="<ServiceException/>",
                            raise_for_status=lambda: None)
    monkeypatch.setattr(sources.requests.Session, "get", lambda *a, **k: reply)
    monkeypatch.setattr(sources.time, "sleep", lambda s: None)
    with pytest.raises(sources.SourceError, match="nie jest GeoTIFF"):
        sources.gugik_terrain(GRID, tmp_path)


def gugik_stub(monkeypatch, fails):
    """Usługa zrywająca połączenie, gdy `fails(params, box, numer)` jest prawdą."""
    calls = []

    def fake_get(self, url, timeout, params):
        box = [float(v) for v in params["BBOX"].split(",")]
        calls.append(params["WIDTH"])
        if fails(params, box, len(calls)):
            raise sources.requests.ConnectionError("Remote end closed connection")
        xs = box[0] + (np.arange(params["WIDTH"]) + 0.5) * 10
        content = geotiff(np.tile(xs - 480000 + 100, (params["HEIGHT"], 1)), box)
        return SimpleNamespace(content=content, text="", raise_for_status=lambda: None)

    monkeypatch.setattr(sources.requests.Session, "get", fake_get)
    monkeypatch.setattr(sources.time, "sleep", lambda s: None)
    return calls


EXPECTED = np.tile(np.arange(40) * 10 + 105, (30, 1))


def test_gugik_splits_tiles_the_service_refuses(tmp_path, monkeypatch):
    calls = gugik_stub(monkeypatch, lambda p, box, n: p["WIDTH"] > 10)
    terrain = sources.gugik_terrain(GRID, tmp_path, tile_cells=20, min_cells=5)
    assert np.array_equal(terrain, EXPECTED)
    assert calls.count(20) == 4  # po pierwszym podziale nie próbuje już dużych
    calls.clear()
    sources.gugik_terrain(GRID, tmp_path, tile_cells=10, min_cells=5)
    assert not calls  # wznowienie korzysta z zapisanych fragmentów


def test_gugik_retries_a_dropped_connection(tmp_path, monkeypatch):
    gugik_stub(monkeypatch, lambda p, box, n: n % 2 == 1)
    assert np.array_equal(sources.gugik_terrain(GRID, tmp_path, tile_cells=20), EXPECTED)


def test_gugik_does_not_repeat_a_rejected_request(tmp_path, monkeypatch):
    calls = []

    def fake_get(self, url, timeout, params):
        calls.append(1)
        raise sources.requests.HTTPError("403", response=SimpleNamespace(status_code=403))

    monkeypatch.setattr(sources.requests.Session, "get", fake_get)
    with pytest.raises(sources.SourceError, match="403"):
        sources.gugik_terrain(GRID, tmp_path)
    assert len(calls) == 1


def test_gugik_distinguishes_gap_from_outage(tmp_path, monkeypatch):
    gugik_stub(monkeypatch, lambda p, box, n: box[0] >= 480300)
    terrain = sources.gugik_terrain(GRID, tmp_path / "a", tile_cells=10, min_cells=10)
    assert np.isnan(terrain[:, 30:]).all() and np.array_equal(terrain[:, :30], EXPECTED[:, :30])
    gugik_stub(monkeypatch, lambda p, box, n: n > 3)
    with pytest.raises(sources.SourceError, match="dokończy resztę"):
        sources.gugik_terrain(GRID, tmp_path / "b", tile_cells=10, min_cells=10)


def test_gugik_fills_gaps_from_second_layer_and_small_tiles(tmp_path, monkeypatch):
    def fake_get(self, url, timeout, params):
        box = [float(v) for v in params["BBOX"].split(",")]
        xs = box[0] + (np.arange(params["WIDTH"]) + 0.5) * 10 - 480000
        data = np.tile(xs + 100, (params["HEIGHT"], 1))
        if params["COVERAGE"] == sources.GUGIK_KRON:
            data[:, (xs > 200) & (xs < 300)] = 0  # arkusze tylko w EVRF2007
            if params["WIDTH"] > 5:
                data[:, xs > 300] = 0  # puste miejsce przy zbyt dużym zapytaniu
        else:
            data += 7
            data[:, xs > 300] = 0
        return SimpleNamespace(content=geotiff(data, box), text="", raise_for_status=lambda: None)

    monkeypatch.setattr(sources.requests.Session, "get", fake_get)
    required = np.ones(GRID.shape, bool)
    terrain = sources.gugik_terrain(
        GRID, tmp_path, required, tile_cells=20, small_cells=5, min_cells=5
    )
    assert np.isfinite(terrain).all()
    assert np.allclose(np.delete(terrain, range(20, 30), 1), np.delete(EXPECTED, range(20, 30), 1))
    assert np.allclose(terrain[:, 20:30] - EXPECTED[:, 20:30], terrain[0, 20] - EXPECTED[0, 20])
    assert terrain[0, 20] - EXPECTED[0, 20] in (0, 7)  # 7, gdy warstwy nie mają części wspólnej


def test_zip_member_is_fetched_by_range_and_verified(tmp_path, monkeypatch):
    archive, payload = tmp_path / "a.zip", bytes(range(256)) * 4000
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as handle:
        handle.writestr("x/inny.bin", b"0" * 5000)
        handle.writestr("x/plik.bin", payload)
    raw = archive.read_bytes()
    monkeypatch.setattr(sources, "_fetch_range", lambda s, u, a, b: raw[a:b])
    monkeypatch.setattr(sources, "CHUNK", 1000)
    target = sources.fetch_zip_member("u", len(raw), "/plik.bin", tmp_path / "out.bin")
    assert target.read_bytes() == payload
    with pytest.raises(sources.SourceError):
        sources.fetch_zip_member("u", len(raw), "/brak.bin", tmp_path / "brak.bin")


def test_warp_identity(tmp_path):
    values = np.arange(1200, dtype="float32").reshape(GRID.shape) + 1
    path = tmp_path / "a.tif"
    path.write_bytes(geotiff(values, GRID.bounds))
    with rasterio.open(path) as src:
        assert src.crs.to_epsg() == 2180
    assert np.allclose(sources.warp_to_grid([path], GRID, Resampling.nearest), values)


def test_garden_trees_are_not_forest():
    trees = np.zeros((100, 100), np.uint8)
    trees[::3, ::3] = 1
    trees[:, 60:] = 1
    forest = sources.dense_forest(trees, 10.0)
    assert forest[:, :50].sum() == 0 and forest[:, 70:].all()
