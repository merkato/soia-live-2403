"""Budowa zestawu danych jednego powiatu dla modelu interaktywnego."""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import pyogrio
from rasterio import features
from rasterio.enums import Resampling
from rasterio.transform import from_origin
from scipy.ndimage import uniform_filter

from soia.data import read_csv, table_path
from soia.release import load_manifest
from soia.teryt import parse_teryt

from . import national, sources
from .dataset import Dataset, Grid, load_dataset, save_dataset

BUFFER_M = 10_000.0  # większy niż zasięg swobodny syreny 1200 W (9 487 m)
PROPOSAL_HEIGHT_M = 12.0
GUGIK_LABEL = "NMT GUGiK"
GUGIK_NOTE = "Teren: NMT GUGiK (PZGiK); poza Polską Copernicus DEM GLO-30"
COVER_NOTES = {
    "Las:": "Las: BDOT10k (GUGiK), las i zagajniki; poza powiatem ESA WorldCover 2021 v200, 10 m",
    "Zabudowa:": "Zabudowa: BDOT10k (GUGiK); poza powiatem OpenStreetMap (ODbL), warstwa V11",
}


def grid_for_bounds(bounds: tuple[float, float, float, float], cell: float, buffer: float) -> Grid:
    x0 = math.floor((bounds[0] - buffer) / 100) * 100
    y0 = math.ceil((bounds[3] + buffer) / 100) * 100
    cols = math.ceil((bounds[2] + buffer - x0) / cell)
    rows = math.ceil((y0 - bounds[1] + buffer) / cell)
    return Grid(float(x0), float(y0), cell, rows, cols)


def add_points(grid: Grid, xs: np.ndarray, ys: np.ndarray, values: np.ndarray) -> np.ndarray:
    cols = ((xs - grid.x0) // grid.cell).astype(np.int64)
    rows = ((grid.y0 - ys) // grid.cell).astype(np.int64)
    ok = (cols >= 0) & (cols < grid.cols) & (rows >= 0) & (rows < grid.rows)
    flat = np.bincount(
        rows[ok] * grid.cols + cols[ok], weights=values[ok], minlength=grid.rows * grid.cols
    )
    return flat.reshape(grid.shape).astype(np.float32)


def built_share(grid: Grid, xs: np.ndarray, ys: np.ndarray, areas: np.ndarray) -> np.ndarray:
    """Procent powierzchni pod budynkami w oknie ok. 50 m."""
    area = add_points(grid, xs, ys, areas)
    share = uniform_filter(area, max(1, round(50 / grid.cell)), mode="constant") / grid.cell**2
    return np.clip(share * 100, 0, 100).round().astype(np.uint8)


def _sirens(data_root: Path, area: Any, powiat: Any) -> list[dict[str, Any]]:
    rows = read_csv(table_path(data_root, "inventory-v9.csv"))
    points = gpd.GeoSeries(
        gpd.points_from_xy([float(r["lon"]) for r in rows], [float(r["lat"]) for r in rows]),
        crs=4326,
    ).to_crs(2180)
    near, inside = points.within(area).to_numpy(), points.within(powiat).to_numpy()
    return [
        {
            "nr_ref": row["nr_ref"],
            "lat": float(row["lat"]),
            "lon": float(row["lon"]),
            "moc_w": float(row["moc_w"]),
            "wysokosc_nad_terenem_m": float(row["wysokosc_nad_terenem_m"]),
            "rodzaj_syreny": row["rodzaj_syreny"],
            "gmina": row["gmina"],
            "in_powiat": bool(inside[i]),
        }
        for i, row in enumerate(rows)
        if near[i]
    ]


def _proposals(layers: Path, code: str) -> list[dict[str, Any]]:
    frame = pyogrio.read_dataframe(layers, layer="candidates", where=f"teryt_gmi LIKE '{code}%'")
    return [
        {
            "nr_ref": row.candidate_id,
            "lat": float(row.lat),
            "lon": float(row.lon),
            "moc_w": float(row.recommended_power_class_w),
            "wysokosc_nad_terenem_m": PROPOSAL_HEIGHT_M,
            "gmina": row.gmina,
            "new_population": float(row.new_pop_ge65_proxy),
        }
        for row in frame.itertuples()
    ]


def _boundary(gminy: gpd.GeoDataFrame, powiat: Any) -> dict[str, Any]:
    outline = gpd.GeoDataFrame(
        {"level": ["gmina"] * len(gminy) + ["powiat"], "nazwa": [*gminy.gmina, ""]},
        geometry=[*gminy.geometry.simplify(10), powiat.simplify(10)], crs=2180,
    ).to_crs(4326)
    outline.geometry = outline.geometry.set_precision(1e-5)
    return json.loads(outline.to_json())


def prepare(
    teryt: str,
    *,
    data_root: Path,
    manifest_path: Path,
    cache: Path,
    output: Path,
    terrain_source: str = "auto",
    cell_m: float = 25.0,
    surface_cell_m: float = 10.0,
) -> dict[str, Any]:
    code = parse_teryt(teryt)
    if code.level != "powiat":
        raise ValueError("Model interaktywny wymaga czterocyfrowego kodu powiatu")
    layers = data_root / "layers/soia-quickstart.gpkg"
    gminy = pyogrio.read_dataframe(layers, layer="gminy", where=f"teryt_pow='{teryt}'")
    if gminy.empty:
        raise ValueError(f"Brak powiatu {teryt} w danych wydania")
    gminy = gminy.to_crs(2180).sort_values("gmina").reset_index(drop=True)
    powiat = gminy.union_all()
    grid = grid_for_bounds(powiat.bounds, cell_m, 0.0)
    surface = grid_for_bounds(powiat.bounds, surface_cell_m, BUFFER_M)
    # Komórka należy do gminy, w której leży jej środek.
    gmina = features.rasterize(
        [(geom, i + 1) for i, geom in enumerate(gminy.geometry)], out_shape=grid.shape,
        transform=from_origin(grid.x0, grid.y0, grid.cell, grid.cell), fill=0, dtype="uint8",
    )

    print("Las i teren…", flush=True)
    forest = sources.worldcover_forest(surface, cache)
    terrain = sources.copernicus_surface(surface, cache)
    terrain_label = "Copernicus 30 m"
    terrain_note = (
        "Teren: Copernicus DEM GLO-30, 30 m; zawiera część wysokości lasu i zabudowy, "
        "więc może zawyżać przeszkody"
    )
    if terrain_source != "copernicus":
        try:
            terrain = sources.blend_terrain(sources.gugik_terrain(surface, cache), terrain)
            terrain_label, terrain_note = GUGIK_LABEL, GUGIK_NOTE
        except sources.SourceError as error:
            if terrain_source == "gugik":
                raise
            print(f"Uwaga: {error}\nUżywam Copernicus DEM.", flush=True)

    print("Budynki i ludność…", flush=True)
    archive = next(a for a in load_manifest(manifest_path)["archives"] if a["role"] == "derived")
    v11 = {
        name: sources.fetch_zip_member(
            archive["url"], archive["size_bytes"], f"/{name}_V11.gpkg", cache / f"{name}_V11.gpkg"
        )
        for name in ("building_population", "grid_residual_population")
    }
    buildings = pyogrio.read_dataframe(
        v11["building_population"], bbox=surface.bounds, columns=["area_m2", "pop_night"]
    )
    bx, by = buildings.geometry.x.to_numpy(), buildings.geometry.y.to_numpy()
    built = built_share(surface, bx, by, buildings.area_m2.to_numpy())
    residual = pyogrio.read_dataframe(
        v11["grid_residual_population"], bbox=grid.bounds, columns=["pop_night"]
    )
    population = add_points(grid, bx, by, buildings.pop_night.to_numpy())
    if not residual.empty:
        population += add_points(
            grid, residual.geometry.x.to_numpy(), residual.geometry.y.to_numpy(),
            residual.pop_night.to_numpy(),
        )
    population[gmina == 0] = 0

    v10 = sources.warp_to_grid(
        [data_root / "rasters/coverage-class-v10.cog.tif"], grid, Resampling.nearest
    )
    sirens = _sirens(data_root, powiat.buffer(BUFFER_M), powiat)
    dataset = Dataset(
        meta={
            "teryt": teryt,
            "nazwa": str(gminy.powiat.iloc[0]),
            "terrain": terrain_label,
            "created": datetime.now(UTC).date().isoformat(),
            "gminy": [
                {"teryt": r.teryt_gmi, "nazwa": r.gmina} for r in gminy.itertuples()
            ],
            "sources": [
                "Syreny: inwentaryzacja KG PSP, wydanie 2026.05 (V9)",
                terrain_note,
                "Las: ESA WorldCover 2021 v200, 10 m, tylko zwarte kompleksy",
                "Zabudowa: OpenStreetMap (ODbL), warstwa V11",
                "Ludność: GUS NSP 2021, rozdzielona na budynki w modelu V11",
                "Granice: PRG, GUGiK",
            ],
        },
        grid=grid, surface_grid=surface, terrain=terrain, forest=forest, built=built,
        gmina=gmina, population=population, v10_class=np.nan_to_num(v10).astype(np.uint8),
        sirens=sirens, proposals=_proposals(layers, teryt), boundary=_boundary(gminy, powiat),
    )
    save_dataset(dataset, output)
    return {
        "output": str(output),
        "powiat": dataset.meta["nazwa"],
        "sirens": len(sirens),
        "sirens_in_powiat": sum(s["in_powiat"] for s in sirens),
        "proposals": len(dataset.proposals),
        "population": round(float(population.sum())),
        "terrain": terrain_note,
        "terrain_range_m": [round(float(terrain.min())), round(float(terrain.max()))],
    }


def check_sources(root: Path, cache: Path) -> dict[str, Any]:
    """Próba GUGiK na wycinku 2 km w środku powiatu, bez zmiany danych."""
    dataset = load_dataset(root)
    grid = dataset.surface_grid
    rows, cols = np.nonzero(dataset.gmina)
    x = dataset.grid.x0 + float(np.median(cols)) * dataset.grid.cell
    y = dataset.grid.y0 - float(np.median(rows)) * dataset.grid.cell
    row, col = grid.index(x, y)
    n = round(2000 / grid.cell)
    probe = Grid(grid.x0 + col * grid.cell, grid.y0 - row * grid.cell, grid.cell, n, n)
    nmt = sources.gugik_terrain(probe, cache / "proba")
    # Po podmianie terenu różnica jest bliska zera.
    difference = nmt - dataset.terrain[row : row + n, col : col + n]
    if not np.isfinite(difference).any():
        raise sources.SourceError("NMT GUGiK nie zwrócił danych w środku powiatu")
    median = float(np.nanmedian(difference))
    return {
        "nmt": "ok" if abs(median) < 30 else "podejrzana wysokość",
        "pokrycie_procent": round(float(np.isfinite(nmt).mean()) * 100, 1),
        "wysokosc_m": [round(float(np.nanmin(nmt)), 1), round(float(np.nanmax(nmt)), 1)],
        "roznica_do_obecnego_terenu_m": round(median, 1),
        "obecny_teren": dataset.meta["terrain"],
        "bdot10k": sources.bdot10k_status(dataset.meta["teryt"]),
    }


def _powiat_on_surface(dataset: Dataset) -> np.ndarray:
    """Maska powiatu na siatce pokrycia terenu."""
    grid, surface = dataset.grid, dataset.surface_grid
    ys = surface.y0 - (np.arange(surface.rows) + 0.5) * surface.cell
    xs = surface.x0 + (np.arange(surface.cols) + 0.5) * surface.cell
    rows = ((grid.y0 - ys) // grid.cell).astype(np.int64)
    cols = ((xs - grid.x0) // grid.cell).astype(np.int64)
    r = np.flatnonzero((rows >= 0) & (rows < grid.rows))
    c = np.flatnonzero((cols >= 0) & (cols < grid.cols))
    mask = np.zeros(surface.shape, dtype=bool)
    mask[np.ix_(r, c)] = dataset.mask[np.ix_(rows[r], cols[c])]
    return mask


def replace_cover(root: Path, cache: Path) -> dict[str, Any]:
    """Podmienia las i zabudowę w powiecie na BDOT10k; bufor i reszta danych bez zmian."""
    dataset = load_dataset(root)
    surface = dataset.surface_grid
    trees, buildings = sources.bdot10k_layers(dataset.meta["teryt"], cache)
    if trees.empty or buildings.empty:
        raise sources.SourceError("BDOT10k: pusta warstwa lasu lub budynków; dane bez zmian")
    inside = _powiat_on_surface(dataset)
    forest = features.rasterize(
        ((geometry, 1) for geometry in trees.geometry), out_shape=surface.shape,
        transform=from_origin(surface.x0, surface.y0, surface.cell, surface.cell),
        fill=0, dtype="uint8",
    )
    centres = buildings.geometry.centroid
    built = built_share(
        surface, centres.x.to_numpy(), centres.y.to_numpy(), buildings.area.to_numpy()
    )
    before, after = (float(layer[inside].sum()) for layer in (dataset.built, built))
    # Paczka innego powiatu albo ucięta różni się od obecnej zabudowy wielokrotnie.
    if after == 0 or (before > 0 and not 0.5 <= after / before <= 2):
        raise sources.SourceError("BDOT10k: zabudowa nie pasuje do powiatu; dane bez zmian")

    def forest_km2() -> float:
        return round(float(dataset.forest[inside].sum()) * surface.cell**2 / 1e6, 1)

    forest_before = forest_km2()
    dataset.forest = np.where(inside, forest, dataset.forest).astype(np.uint8)
    dataset.built = np.where(inside, built, dataset.built).astype(np.uint8)
    dataset.meta["sources"] = [
        next((note for prefix, note in COVER_NOTES.items() if item.startswith(prefix)), item)
        for item in dataset.meta["sources"]
    ]
    dataset.meta["created"] = datetime.now(UTC).date().isoformat()
    save_dataset(dataset, root)
    return {
        "output": str(root),
        "las_km2": {"przed": forest_before, "po": forest_km2()},
        "budynki": len(buildings),
        "zabudowa_po_do_przed": round(after / before, 3) if before else None,
    }


# Budynki BDOT10k, na których syrena bywa montowana, od najbardziej typowych.
MOUNT_KINDS = (
    "straż pożarna", "urząd gminy", "urząd miasta", "urząd miasta i gminy",
    "starostwo powiatowe", "inny urząd administracji publicznej", "policja",
    "szkoła podstawowa", "szkoła ponadpodstawowa", "szkoła wyższa", "przedszkole", "żłobek",
    "dom kultury", "biblioteka", "hala sportowa", "sala gimnastyczna", "klub sportowy",
    "placówka ochrony zdrowia", "szpital", "dom opieki społecznej", "dworzec kolejowy",
    "dworzec autobusowy",
)
SITE_SPACING_M = 100.0


def _public_sites(buildings: gpd.GeoDataFrame) -> list[dict[str, Any]]:
    """Jedno miejsce na 100 m: z zespołu budynków zostaje najbardziej typowy i największy."""

    def rank(value: Any) -> int:
        # Budynek z kilkoma funkcjami ma w GML listę; liczy się najbardziej typowa z nich.
        names = [value] if isinstance(value, str) else [] if value is None else list(value)
        return min((MOUNT_KINDS.index(n) for n in names if n in MOUNT_KINDS), default=-1)

    ranks = buildings["funkcjaSzczegolowaBudynku"].map(rank)
    frame, ranks = buildings[ranks >= 0], ranks[ranks >= 0]
    centres = frame.geometry.representative_point()
    rows = sorted(
        (int(kind), -area, x, y)
        for kind, area, x, y in zip(ranks, frame.area, centres.x, centres.y, strict=True)
    )
    kept: list[dict[str, Any]] = []
    for kind, _, x, y in rows:
        if all(math.hypot(x - s["x"], y - s["y"]) >= SITE_SPACING_M for s in kept):
            kept.append({
                "id": f"B{x:.0f}-{y:.0f}", "x": round(x, 1), "y": round(y, 1),
                "kind": MOUNT_KINDS[kind], "source": "bdot10k",
            })
    return kept


def _v10_loss(dataset: Dataset, frames: dict[str, Any]) -> np.ndarray:
    """Kary V10 z BDOT10k na siatce powiatu, w 0,1 dB."""
    grid = national.national_grid(dataset.grid)
    fine = Grid(grid.x0, grid.y0, 10.0, grid.rows * 10, grid.cols * 10)
    transform = from_origin(fine.x0, fine.y0, fine.cell, fine.cell)
    values, shapes = [0.0], []
    for layer, kinds in national.COVER_LOSS_DB.items():
        frame = frames.get(layer)
        if frame is None:
            continue
        names = frame["rodzaj"] if "rodzaj" in frame else [None] * len(frame)
        for geometry, name in zip(frame.geometry, names, strict=True):
            loss = kinds.get(name, kinds.get("*"))
            if loss is None:
                raise sources.SourceError(f"BDOT10k {layer}: nieznany rodzaj {name}")
            if loss not in values[1:]:
                values.append(loss)
            shapes.append((geometry, values.index(loss, 1)))
    classes = features.rasterize(
        shapes, out_shape=fine.shape, transform=transform, fill=0, dtype="uint8"
    )
    loss_db = national.dominant_loss(classes, values, 10)
    touched = features.rasterize(
        ((geometry, 1) for geometry in sources.standing(frames["OT_BUBD_A"]).geometry),
        out_shape=grid.shape, all_touched=True, fill=0, dtype="uint8",
        transform=from_origin(grid.x0, grid.y0, grid.cell, grid.cell),
    )
    loss_db += touched * national.BUILDING_LOSS_DB
    return national.refine(dataset.grid, np.round(loss_db * 10).astype(np.uint8))


def add_national_models(root: Path, cache: Path, manifest_path: Path) -> dict[str, Any]:
    """Dodaje dane do V10 z BDOT10k, V13 i doboru miejsc; reszta zestawu bez zmian."""
    dataset = load_dataset(root)
    grid = dataset.grid
    layers = {name: ["rodzaj"] for name in national.COVER_LOSS_DB}
    layers["OT_BUBD_A"] = ["kategoriaIstnienia", "funkcjaSzczegolowaBudynku"]
    frames = sources.bdot10k_frames(dataset.meta["teryt"], cache, layers)
    if "OT_BUBD_A" not in frames or "OT_PTZB_A" not in frames:
        raise sources.SourceError("BDOT10k: brak budynków lub zabudowy; dane bez zmian")
    dataset.v10_loss = _v10_loss(dataset, frames)

    archive = next(a for a in load_manifest(manifest_path)["archives"] if a["role"] == "derived")

    def member(suffix: str) -> Path:
        return sources.fetch_zip_member(
            archive["url"], archive["size_bytes"], suffix, cache / suffix.split("/")[-1]
        )

    risk = sources.warp_to_grid(
        [member("/riskzone_class_V12_100m.tif")], grid, Resampling.nearest
    )
    dataset.risk = np.nan_to_num(risk).astype(np.uint8)
    mounts = pyogrio.read_dataframe(
        member("/candidate_mount_sites_PL_2180.gpkg"), bbox=grid.bounds, columns=["osm_id", "bldg"]
    )
    national_sites = [
        {"id": f"O{row.osm_id}", "x": round(row.geometry.x, 1), "y": round(row.geometry.y, 1),
         "kind": row.bldg, "source": "osm"}
        for row in mounts.itertuples()
    ]
    dataset.sites = [
        site for site in national_sites + _public_sites(sources.standing(frames["OT_BUBD_A"]))
        if (cell := grid.index(site["x"], site["y"])) and dataset.gmina[cell]
    ]
    kinds = ("V10 z BDOT10k:", "Strefy powodziowe:")
    dataset.meta["sources"] = [
        item for item in dataset.meta["sources"] if not item.startswith(kinds)
    ] + [
        "V10 z BDOT10k: metoda krajowa V10, kary według pokrycia i budynków BDOT10k (GUGiK)",
        "Strefy powodziowe: ISOK MZP/MRP, raster V12 z wydania 2026.05",
    ]
    save_dataset(dataset, root)
    count = {name: sum(s["source"] == name for s in dataset.sites) for name in ("osm", "bdot10k")}
    return {
        "output": str(root), "miejsca": count,
        "ludnosc_w_strefie": round(float(dataset.population[dataset.risk > 0].sum())),
    }


def replace_terrain(root: Path, cache: Path) -> dict[str, Any]:
    """Podmienia teren gotowego zestawu na NMT GUGiK; reszta danych bez zmian."""
    dataset = load_dataset(root)
    if dataset.meta["terrain"] == GUGIK_LABEL:
        return {"output": str(root), "terrain": GUGIK_LABEL, "zmiana": "brak, teren już podmieniony"}
    nmt = sources.gugik_terrain(dataset.surface_grid, cache)
    inside = np.isfinite(nmt)
    # Powiat musi być pokryty w całości; ubytki są dopuszczalne tylko w buforze za granicą.
    rows, cols = np.nonzero(dataset.gmina)
    grid, surface = dataset.grid, dataset.surface_grid
    r = ((surface.y0 - (grid.y0 - (rows + 0.5) * grid.cell)) // surface.cell).astype(int)
    c = ((grid.x0 + (cols + 0.5) * grid.cell - surface.x0) // surface.cell).astype(int)
    covered = float(inside[r, c].mean())
    if covered < 0.99:
        raise sources.SourceError(f"NMT GUGiK pokrywa tylko {covered:.1%} powiatu; dane bez zmian")
    before = dataset.terrain
    dataset.terrain = sources.blend_terrain(nmt, before)
    dataset.meta["terrain"] = GUGIK_LABEL
    dataset.meta["sources"] = [
        GUGIK_NOTE if item.startswith("Teren:") else item for item in dataset.meta["sources"]
    ]
    dataset.meta["created"] = datetime.now(UTC).date().isoformat()
    save_dataset(dataset, root)
    change = (dataset.terrain - before)[inside]
    return {
        "output": str(root),
        "terrain": GUGIK_LABEL,
        "pokrycie_powiatu": round(covered, 4),
        "zmiana_wysokosci_m": {
            f"p{q}": round(float(np.percentile(change, q)), 1) for q in (5, 50, 95)
        },
    }
