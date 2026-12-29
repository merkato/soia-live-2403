import csv
import io

import numpy as np
import pytest

pytest.importorskip("numba")
pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402
from pyproj import Transformer  # noqa: E402

from soia.live.app import create_app  # noqa: E402
from soia.live.dataset import Dataset, Grid, load_dataset, save_dataset  # noqa: E402

TO_WGS = Transformer.from_crs(2180, 4326, always_xy=True)
X0, Y0 = 480000.0, 220000.0


def place(dx: float, dy: float) -> dict[str, float]:
    lon, lat = TO_WGS.transform(X0 + dx, Y0 - dy)
    return {"lat": lat, "lon": lon}


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    root = tmp_path_factory.mktemp("live")
    grid = Grid(X0, Y0, 50.0, 160, 160)
    surface = Grid(X0 - 2000, Y0 + 2000, 20.0, 600, 600)
    gmina = np.ones(grid.shape, np.uint8)
    gmina[:, 80:] = 2
    gmina[:4] = 0
    population = np.full(grid.shape, 0.5, np.float32)
    population[gmina == 0] = 0
    sirens = [
        {"nr_ref": f"S-{i}", "moc_w": 300.0, "wysokosc_nad_terenem_m": 10.0,
         "rodzaj_syreny": "cyfrowa", "gmina": "A", "in_powiat": True, **place(*xy)}
        for i, xy in enumerate([(2000, 4000), (2400, 4000)])
    ]
    save_dataset(Dataset(
        meta={"teryt": "9999", "nazwa": "testowy", "sources": [], "terrain": "płaski", "created": "2026-01-01",
              "gminy": [{"teryt": "9999011", "nazwa": "A"}, {"teryt": "9999022", "nazwa": "B"}]},
        grid=grid, surface_grid=surface,
        terrain=np.full(surface.shape, 300, np.float32),
        forest=np.zeros(surface.shape, np.uint8), built=np.zeros(surface.shape, np.uint8),
        gmina=gmina, population=population, v10_class=np.zeros(grid.shape, np.uint8),
        sirens=sirens, proposals=[], boundary={"type": "FeatureCollection", "features": []},
    ), root / "data")
    with TestClient(create_app(root / "data", root / "state")) as test_client:
        yield test_client


def evaluate(client, *operations):
    response = client.post("/api/scenario", json={"operations": list(operations)})
    assert response.status_code == 200, response.text
    return response.json()


def test_baseline_population_is_conserved(client):
    total, a, b = evaluate(client)["population"]
    assert total["total"] == round(156 * 160 * 0.5) == a["total"] + b["total"]
    assert total["ge65"] >= total["ge70"] >= total["ge75"] > 0


def test_disable_add_and_exclusive_coverage(client):
    base = evaluate(client)
    without = evaluate(client, {"operation": "disable", "nr_ref": "S-0"})
    lost = base["population"][0]["ge65"] - without["population"][0]["ge65"]
    assert lost == pytest.approx(base["only_covered_by"]["S-0"], abs=1) and lost > 0
    assert without["active_sirens"] == 1
    added = evaluate(client, {"operation": "add", "nr_ref": "N", "moc_w": 600,
                              "wysokosc_nad_terenem_m": 12, **place(6000, 4000)})
    assert added["population"][2]["ge65"] > base["population"][2]["ge65"]
    assert added["baseline"] == base["population"]


@pytest.mark.parametrize("layer", ["coverage", "diff", "redundancy", "v10"])
def test_render(client, layer):
    key = evaluate(client)["key"]
    response = client.get(f"/api/render/{key}/{layer}.png")
    assert response.status_code == 200 and response.content.startswith(b"\x89PNG")
    assert client.get(f"/api/render/brak/{layer}.png").status_code == 404


@pytest.mark.parametrize("operation", [
    {"operation": "disable", "nr_ref": "NIE-MA"},
    {"operation": "update", "nr_ref": "S-0"},
    {"operation": "add", "nr_ref": "S-0", "moc_w": 600, "wysokosc_nad_terenem_m": 12, **place(1000, 1000)},
    {"operation": "add", "nr_ref": "N", "moc_w": 600, "wysokosc_nad_terenem_m": 12, **place(1000, 50)},
    {"operation": "add", "nr_ref": "N", **place(1000, 1000)},
    {"operation": "update", "nr_ref": "S-0", "moc_w": 9000},
])
def test_invalid_operations_are_rejected(client, operation):
    assert client.post("/api/scenario", json={"operations": [operation]}).status_code == 422


def test_csv_round_trip_uses_repository_format(client, tmp_path):
    from soia.inventory import apply_updates, read_updates

    operations = [
        {"operation": "disable", "nr_ref": "S-0"},
        {"operation": "update", "nr_ref": "S-1", "moc_w": 1200},
        {"operation": "add", "nr_ref": "N", "moc_w": 600, "wysokosc_nad_terenem_m": 12, **place(6000, 4000)},
    ]
    text = client.post("/api/export", json={"operations": operations}).text
    assert list(csv.DictReader(io.StringIO(text)))[2]["teryt_gmi"] == "9999022"
    path = tmp_path / "zmiany.csv"
    path.write_text(text, encoding="utf-8")
    inventory = [{k: str(v) for k, v in s.items()} for s in client.get("/api/config").json()["sirens"]]
    apply_updates(inventory, read_updates(path), valid_gmina_codes={"9999022"})
    imported = client.post("/api/import", content=text.encode()).json()["operations"]
    assert evaluate(client, *imported)["key"] == evaluate(client, *operations)["key"]


def test_bad_csv_is_rejected(client):
    for content in (b"a,b\n1,2\n", b"operation,nr_ref,moc_w\nupdate,S-0,abc\n", b"\xff\xfe\x00"):
        assert client.post("/api/import", content=content).status_code == 422


def test_saved_scenario_and_point(client):
    operations = [{"operation": "disable", "nr_ref": "S-0"}]
    saved = client.post("/api/scenarios", json={"name": "W1", "operations": operations}).json()
    assert client.get(f"/api/scenarios/{saved['id']}").json()["operations"][0]["nr_ref"] == "S-0"
    assert client.get("/api/scenarios/brak").status_code == 404
    heard = client.post("/api/point", json={**place(2050, 4100), "operations": operations}).json()
    assert [s["nr_ref"] for s in heard["sirens"]] == ["S-1"]
    assert client.post("/api/point", json=place(1000, 50)).status_code == 422


def test_missing_dataset_has_actionable_error(tmp_path):
    with pytest.raises(FileNotFoundError, match="soia live prepare"):
        load_dataset(tmp_path)


def small_dataset(root):
    grid, surface = Grid(X0, Y0, 50.0, 40, 40), Grid(X0 - 500, Y0 + 500, 10.0, 300, 300)
    relief = np.random.default_rng(1).uniform(200, 1300, surface.shape).astype(np.float32)
    save_dataset(Dataset(
        meta={"teryt": "2403", "nazwa": "t", "terrain": "Copernicus 30 m", "created": "2026-01-01",
              "sources": ["Teren: Copernicus", "Las: x"], "gminy": []},
        grid=grid, surface_grid=surface, terrain=relief,
        forest=np.zeros(surface.shape, np.uint8), built=np.zeros(surface.shape, np.uint8),
        gmina=np.ones(grid.shape, np.uint8), population=np.ones(grid.shape, np.float32),
        v10_class=np.zeros(grid.shape, np.uint8), sirens=[], proposals=[], boundary={},
    ), root)
    return relief


def test_terrain_survives_packing(tmp_path):
    relief = small_dataset(tmp_path)
    assert np.abs(load_dataset(tmp_path).terrain - relief).max() <= 0.0501


def test_terrain_replacement_requires_full_coverage(tmp_path, monkeypatch):
    from soia.live import sources
    from soia.live.prepare import replace_terrain

    relief = small_dataset(tmp_path)
    holes = np.full(relief.shape, 400, np.float32)
    holes[:, 100:] = np.nan
    monkeypatch.setattr(sources, "gugik_terrain", lambda *a: holes)
    with pytest.raises(sources.SourceError, match="dane bez zmian. Niepełne"):
        replace_terrain(tmp_path, tmp_path)
    assert load_dataset(tmp_path).meta["terrain"] == "Copernicus 30 m"

    border = np.full(relief.shape, 400, np.float32)
    border[:, :10] = np.nan
    monkeypatch.setattr(sources, "gugik_terrain", lambda *a: border)
    assert replace_terrain(tmp_path, tmp_path)["terrain"] == "NMT GUGiK"
    changed = load_dataset(tmp_path)
    assert (changed.terrain[:, 10:] == 400).all() and np.isfinite(changed.terrain).all()
    assert changed.meta["sources"][0].startswith("Teren: NMT GUGiK")
