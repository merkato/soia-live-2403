"""Zestaw danych jednego powiatu używany przez silnik interaktywny."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

SCHEMA_VERSION = 2


@dataclass(frozen=True)
class Grid:
    """Siatka EPSG:2180; (x0, y0) to lewy górny narożnik."""

    x0: float
    y0: float
    cell: float
    rows: int
    cols: int

    @property
    def shape(self) -> tuple[int, int]:
        return self.rows, self.cols

    @property
    def origin(self) -> tuple[float, float]:
        return self.x0, self.y0

    @property
    def bounds(self) -> tuple[float, float, float, float]:
        return (
            self.x0, self.y0 - self.rows * self.cell,
            self.x0 + self.cols * self.cell, self.y0,
        )

    def index(self, x: float, y: float) -> tuple[int, int] | None:
        row, col = int((self.y0 - y) // self.cell), int((x - self.x0) // self.cell)
        if 0 <= row < self.rows and 0 <= col < self.cols:
            return row, col
        return None

    def as_dict(self) -> dict[str, float | int]:
        return dict(x0=self.x0, y0=self.y0, cell=self.cell, rows=self.rows, cols=self.cols)


@dataclass
class Dataset:
    meta: dict[str, Any]
    grid: Grid                 # siatka odbiorników, wyników i ludności
    surface_grid: Grid         # dokładniejsza siatka terenu i pokrycia (z buforem)
    terrain: np.ndarray        # float32, m n.p.m.
    forest: np.ndarray         # uint8, 1 = las
    built: np.ndarray          # uint8, % powierzchni pod budynkami
    gmina: np.ndarray          # uint8, 0 = poza powiatem, i = meta["gminy"][i-1]
    population: np.ndarray     # float32, mieszkańcy w komórce
    v10_class: np.ndarray      # uint8, opublikowana klasa pokrycia V10
    sirens: list[dict[str, Any]]
    proposals: list[dict[str, Any]]
    boundary: dict[str, Any]   # GeoJSON, EPSG:4326

    @property
    def mask(self) -> np.ndarray:
        return self.gmina > 0


_ARRAYS = ("forest", "built", "gmina", "population", "v10_class")


def _pack_terrain(terrain: np.ndarray) -> np.ndarray:
    """Decymetry jako różnice między sąsiadami: plik jest kilka razy mniejszy."""
    decimetres = np.round(terrain * 10).astype(np.int16)
    return np.diff(decimetres, axis=1, prepend=np.int16(0))


def _unpack_terrain(packed: np.ndarray) -> np.ndarray:
    return np.cumsum(packed, axis=1, dtype=np.int16).astype(np.float32) / 10


def save_dataset(dataset: Dataset, root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    meta = {
        **dataset.meta,
        "schema_version": SCHEMA_VERSION,
        "grid": dataset.grid.as_dict(),
        "surface_grid": dataset.surface_grid.as_dict(),
    }
    np.savez_compressed(
        root / "rasters.npz",
        terrain=_pack_terrain(dataset.terrain),
        **{name: getattr(dataset, name) for name in _ARRAYS},
    )
    for name, payload in (
        ("sirens", dataset.sirens),
        ("proposals", dataset.proposals),
        ("boundary", dataset.boundary),
        ("meta", meta),
    ):
        (root / f"{name}.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8"
        )


def load_dataset(root: Path) -> Dataset:
    if not (root / "meta.json").exists():
        raise FileNotFoundError(
            f"Brak danych powiatu w {root}. Uruchom najpierw: soia live prepare"
        )

    def read(name: str) -> Any:
        return json.loads((root / f"{name}.json").read_text(encoding="utf-8"))

    meta = read("meta")
    if meta["schema_version"] != SCHEMA_VERSION:
        raise ValueError(f"Nieobsługiwana wersja danych powiatu: {meta['schema_version']}")
    with np.load(root / "rasters.npz") as archive:
        arrays = {name: archive[name] for name in _ARRAYS}
        arrays["terrain"] = _unpack_terrain(archive["terrain"])
    return Dataset(
        meta=meta,
        grid=Grid(**meta["grid"]),
        surface_grid=Grid(**meta["surface_grid"]),
        sirens=read("sirens"),
        proposals=read("proposals"),
        boundary=read("boundary"),
        **arrays,
    )
