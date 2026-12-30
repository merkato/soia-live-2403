"""Pobieranie danych wejściowych dla powiatu lub kilku powiatów.

Teren: NMT GUGiK (WCS, dane PZGiK) albo - gdy usługa jest niedostępna lub obszar
leży poza Polską - Copernicus DEM GLO-30. Las i zabudowa w powiatach: BDOT10k,
w buforze ESA WorldCover 10 m i OpenStreetMap. Zabudowa
i ludność: warstwy V11 z wydania krajowego.
"""

from __future__ import annotations

import io
import math
import os
import shutil
import tempfile
import time
import zipfile
import zlib
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyogrio
import rasterio
import requests
from rasterio.enums import Resampling
from rasterio.transform import from_origin
from rasterio.warp import reproject, transform_bounds
from scipy.ndimage import uniform_filter

from .dataset import Grid

GUGIK_NMT_WCS = (
    "https://mapy.geoportal.gov.pl/wss/service/PZGIK/NMT/GRID1/WCS/DigitalTerrainModelFormatTIFF"
)
GUGIK_COVERAGE = "DTM_PL-KRON86-NH_TIFF"
BDOT10K = "https://opendata.geoportal.gov.pl/bdot10k/schemat2021/{woj}/{pow}_GML.zip"
COPERNICUS = "https://copernicus-dem-30m.s3.amazonaws.com/{name}/{name}.tif"
BDOT10K_FOREST = ("las", "zagajnik")  # zadrzewienia nie tłumią jak zwarty las
BDOT10K_STANDING = ("eksploatowany", "nieczynny")
WORLDCOVER = (
    "https://esa-worldcover.s3.eu-central-1.amazonaws.com/v200/2021/map/"
    "ESA_WorldCover_10m_2021_v200_{name}_Map.tif"
)
WORLDCOVER_TREES = 10
WORLDCOVER_NODATA = 0
CHUNK = 32 * 1024 * 1024
# Przy 10 km usługa zwraca zera w części obszaru; przy 4-5 km sprawdzony obszar był pełny.
GUGIK_TILE_M = 4000.0
GUGIK_PAUSES = (5, 15, 30, 60)  # sekundy przed kolejnymi próbami


class SourceError(RuntimeError):
    """Źródło danych jest niedostępne albo zwróciło niepoprawną odpowiedź."""


def _download(url: str, target: Path) -> Path:
    if target.exists():
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(f"{target.suffix}.{os.getpid()}.part")
    with requests.get(url, stream=True, timeout=60) as response:
        response.raise_for_status()
        with partial.open("wb") as handle:
            shutil.copyfileobj(response.raw, handle, 1 << 20)
        expected = int(response.headers.get("content-length", 0))
    if expected and partial.stat().st_size != expected:
        raise SourceError(f"Niepełne pobranie: {url}")
    partial.rename(target)
    return target


# -- wybrane pliki z archiwum ZIP na Zenodo ---------------------------------------------


class _RemoteFile(io.RawIOBase):
    def __init__(self, url: str, size: int):
        self.url, self.size, self.position = url, size, 0
        self.session = requests.Session()

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.position

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        self.position = offset + {0: 0, 1: self.position, 2: self.size}[whence]
        return self.position

    def readinto(self, buffer) -> int:
        end = min(self.position + len(buffer), self.size)
        if end <= self.position:
            return 0
        content = _fetch_range(self.session, self.url, self.position, end)
        buffer[: len(content)] = content
        self.position = end
        return len(content)


def _fetch_range(session: requests.Session, url: str, start: int, end: int) -> bytes:
    for attempt in range(4):
        try:
            response = session.get(url, headers={"Range": f"bytes={start}-{end - 1}"}, timeout=120)
            if response.status_code == 206 and len(response.content) == end - start:
                return response.content
        except requests.RequestException:
            if attempt == 3:
                raise
    raise SourceError(f"Serwer nie zwrócił zakresu {start}-{end}: {url}")


def fetch_zip_member(url: str, size: int, suffix: str, target: Path) -> Path:
    """Pobiera jeden plik z dużego archiwum ZIP, bez ściągania całej paczki."""
    if target.exists():
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BufferedReader(_RemoteFile(url, size), 1 << 20)) as archive:
        info = next((item for item in archive.infolist() if item.filename.endswith(suffix)), None)
    if info is None:
        raise SourceError(f"Archiwum nie zawiera {suffix}")
    if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        raise SourceError(f"Nieobsługiwana kompresja pliku {suffix}")
    session = requests.Session()
    header = _fetch_range(session, url, info.header_offset, info.header_offset + 30)
    start = info.header_offset + 30 + int.from_bytes(header[26:28], "little") + int.from_bytes(
        header[28:30], "little"
    )
    end = start + info.compress_size
    inflate = zlib.decompressobj(-15) if info.compress_type == zipfile.ZIP_DEFLATED else None
    checksum = 0
    partial = target.with_suffix(f"{target.suffix}.{os.getpid()}.part")
    offsets = range(start, end, CHUNK)
    with ThreadPoolExecutor(4) as pool, partial.open("wb") as handle:
        # Okno czterech fragmentów ogranicza zużycie pamięci.
        for i in range(0, len(offsets), 4):
            jobs = [
                pool.submit(_fetch_range, session, url, o, min(o + CHUNK, end))
                for o in offsets[i : i + 4]
            ]
            for job in jobs:
                data = inflate.decompress(job.result()) if inflate else job.result()
                checksum = zlib.crc32(data, checksum)
                handle.write(data)
        if inflate:
            tail = inflate.flush()
            checksum = zlib.crc32(tail, checksum)
            handle.write(tail)
    if checksum != info.CRC or partial.stat().st_size != info.file_size:
        partial.unlink()
        raise SourceError(f"Niezgodna suma kontrolna {suffix}")
    partial.rename(target)
    return target


# -- rastry --------------------------------------------------------------------------------


def _transform(grid: Grid):
    return from_origin(grid.x0, grid.y0, grid.cell, grid.cell)


def warp_to_grid(
    paths: list[Path], grid: Grid, resampling: Resampling, *, binary_value: int | None = None
) -> np.ndarray:
    """Mozaika rastrów na siatce EPSG:2180; brak danych jako NaN."""
    out = np.full(grid.shape, np.nan, dtype=np.float32)
    for path in paths:
        with rasterio.open(path) as src:
            west, south, east, north = transform_bounds(2180, src.crs, *grid.bounds, densify_pts=41)
            margin = 5 * abs(src.transform.a)
            window = src.window(west - margin, south - margin, east + margin, north + margin)
            window = window.round_offsets(op="floor").round_lengths(op="ceil")
            try:
                window = window.intersection(rasterio.windows.Window(0, 0, src.width, src.height))
            except rasterio.errors.WindowError:
                continue
            data = src.read(1, window=window).astype(np.float32)
            nodata = src.nodata if binary_value is None else WORLDCOVER_NODATA
            if nodata is not None:
                data[data == nodata] = np.nan
            if binary_value is not None:
                data = np.where(np.isnan(data), np.nan, (data == binary_value).astype(np.float32))
            part = np.full(grid.shape, np.nan, dtype=np.float32)
            reproject(
                data, part, src_transform=src.window_transform(window), src_crs=src.crs,
                dst_transform=_transform(grid), dst_crs=2180, src_nodata=np.nan,
                dst_nodata=np.nan, resampling=resampling,
            )
        out = np.where(np.isnan(out), part, out)
    return out


def _tiles(grid: Grid, step: int) -> list[tuple[int, int]]:
    west, south, east, north = transform_bounds(2180, 4326, *grid.bounds, densify_pts=41)
    pad = 0.01  # interpolacja na styku kafli potrzebuje sąsiedniego kafla
    return [
        (lat, lon)
        for lat in range(math.floor((south - pad) / step) * step, math.ceil(north + pad), step)
        for lon in range(math.floor((west - pad) / step) * step, math.ceil(east + pad), step)
    ]


def worldcover_forest(grid: Grid, cache: Path) -> np.ndarray:
    paths = []
    for lat, lon in _tiles(grid, 3):
        name = f"N{lat:02d}E{lon:03d}"
        paths.append(_download(WORLDCOVER.format(name=name), cache / f"worldcover_{name}.tif"))
    trees = np.nan_to_num(
        warp_to_grid(paths, grid, Resampling.nearest, binary_value=WORLDCOVER_TREES)
    )
    return dense_forest(trees, grid.cell)


def dense_forest(trees: np.ndarray, cell: float) -> np.ndarray:
    """Zostawia zwarty las; drzewa przy domach i zadrzewienia nie tłumią jak las (ISO 9613-2)."""
    size = max(1, round(90 / cell))
    share = uniform_filter(trees.astype(np.float32), size, mode="nearest")
    return ((trees > 0) & (share >= 0.75)).astype(np.uint8)


def copernicus_surface(grid: Grid, cache: Path) -> np.ndarray:
    paths = []
    for lat, lon in _tiles(grid, 1):
        name = f"Copernicus_DSM_COG_10_N{lat:02d}_00_E{lon:03d}_00_DEM"
        paths.append(_download(COPERNICUS.format(name=name), cache / f"{name}.tif"))
    surface = warp_to_grid(paths, grid, Resampling.cubic)
    if np.isnan(surface).any():
        raise SourceError("Copernicus DEM nie pokrywa całego obszaru")
    return surface


def _get_gugik(session: requests.Session, params: dict) -> requests.Response:
    """Ponawia zapytanie: Geoportal bywa przeciążony i zrywa połączenia bez odpowiedzi."""
    for pause in (*GUGIK_PAUSES, None):
        try:
            response = session.get(GUGIK_NMT_WCS, timeout=120, params=params)
            response.raise_for_status()
            return response
        except requests.RequestException as error:
            status = getattr(error.response, "status_code", None)
            permanent = status is not None and status < 500 and status != 429
            if pause is None or permanent:
                raise SourceError(f"NMT GUGiK niedostępny: {error}") from error
            print(f"NMT GUGiK nie odpowiada, kolejna próba za {pause} s", flush=True)
            time.sleep(pause)
    raise AssertionError("nieosiągalne")


def _gugik_tile(session: requests.Session, box: tuple, rows: int, cols: int, path: Path):
    if not path.exists():
        response = _get_gugik(session, {
            "SERVICE": "WCS", "VERSION": "1.0.0", "REQUEST": "GetCoverage",
            "COVERAGE": GUGIK_COVERAGE, "FORMAT": "image/tiff",
            "CRS": "EPSG:2180", "RESPONSE_CRS": "EPSG:2180",
            "BBOX": ",".join(f"{value:.2f}" for value in box),
            "WIDTH": cols, "HEIGHT": rows,
        })
        if response.content[:4] not in (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+"):
            raise SourceError(f"NMT GUGiK: odpowiedź nie jest GeoTIFF: {response.text[:200]}")
        partial = path.with_suffix(f".{os.getpid()}.part")
        partial.write_bytes(response.content)
        partial.replace(path)
    with rasterio.open(path) as src:
        data = src.read(1).astype(np.float32)
        if data.shape != (rows, cols):
            raise SourceError(f"NMT GUGiK: nieoczekiwany rozmiar {data.shape}")
        if src.nodata is not None:
            data[data == src.nodata] = np.nan
    # Poza zasięgiem danych usługa zwraca zero albo duże wartości ujemne.
    data[(data == 0) | (data < -10)] = np.nan
    return data


def gugik_terrain(grid: Grid, cache: Path, *, tile_m: float = GUGIK_TILE_M) -> np.ndarray:
    """NMT GUGiK przepróbkowany przez usługę WCS do rozdzielczości siatki."""
    out = np.full(grid.shape, np.nan, dtype=np.float32)
    session = requests.Session()
    cache.mkdir(parents=True, exist_ok=True)
    size = max(1, int(tile_m / grid.cell))
    with ThreadPoolExecutor(3) as pool:
        jobs = []
        for r0 in range(0, grid.rows, size):
            for c0 in range(0, grid.cols, size):
                rows, cols = min(size, grid.rows - r0), min(size, grid.cols - c0)
                west, north = grid.x0 + c0 * grid.cell, grid.y0 - r0 * grid.cell
                box = (west, north - rows * grid.cell, west + cols * grid.cell, north)
                path = cache / f"nmt_{grid.cell:g}_{box[0]:.0f}_{box[3]:.0f}_{cols}x{rows}.tif"
                job = pool.submit(_gugik_tile, session, box, rows, cols, path)
                jobs.append((np.s_[r0 : r0 + rows, c0 : c0 + cols], job))
        try:
            for done, (part, job) in enumerate(jobs, 1):
                out[part] = job.result()
                if done % 20 == 0:
                    print(f"NMT GUGiK: {done}/{len(jobs)} kafli", flush=True)
        except BaseException:
            pool.shutdown(wait=False, cancel_futures=True)
            raise
    return out


def _bdot10k_package(teryt: str, cache: Path, layers: dict[str, list[str]]) -> dict[str, Any]:
    """Wybrane warstwy z paczki BDOT10k powiatu (EPSG:2180); brak warstwy w paczce to błąd."""
    try:
        package = _download(
            BDOT10K.format(woj=teryt[:2], pow=teryt), cache / "bdot10k" / f"{teryt}_GML.zip"
        )
    except requests.RequestException as error:
        raise SourceError(f"BDOT10k niedostępny: {error}") from error
    frames = {}
    with zipfile.ZipFile(package) as archive, tempfile.TemporaryDirectory() as temporary:
        for layer, columns in layers.items():
            suffix = f"__{layer}.xml"
            name = next((n for n in archive.namelist() if n.endswith(suffix)), None)
            if name is None:
                raise SourceError(f"Paczka BDOT10k {teryt} nie zawiera warstwy {layer}")
            path = Path(temporary) / f"{layer}.gml"
            with archive.open(name) as source, path.open("wb") as target:
                shutil.copyfileobj(source, target, 1 << 20)
            if not pyogrio.list_layers(path).size:
                continue  # pusta warstwa nie ma nawet definicji obiektu
            frame = pyogrio.read_dataframe(path, columns=columns)
            if frame.crs is None or frame.crs.to_epsg() != 2180:
                raise SourceError(f"BDOT10k {layer}: nieoczekiwany układ {frame.crs}")
            frames[layer] = frame
    return frames


def bdot10k_frames(
    codes: Sequence[str], cache: Path, layers: dict[str, list[str]], required: Sequence[str] = (),
) -> dict[str, Any]:
    """Warstwy BDOT10k wszystkich powiatów zestawu; paczki sąsiadów nie powtarzają obiektów."""
    packages = []
    for code in codes:
        package = _bdot10k_package(code, cache, layers)
        missing = [layer for layer in required if layer not in package]
        if missing:
            raise SourceError(
                f"BDOT10k {code}: pusta warstwa {', '.join(missing)}; dane bez zmian"
            )
        packages.append(package)
    return {
        layer: pd.concat([p[layer] for p in packages if layer in p], ignore_index=True)
        for layer in layers if any(layer in p for p in packages)
    }


def bdot10k_layers(codes: Sequence[str], cache: Path) -> tuple[Any, Any]:
    """Las (z zagajnikami) i istniejące budynki powiatów z paczek BDOT10k."""
    layers = {"OT_PTLZ_A": ["rodzaj"], "OT_BUBD_A": ["kategoriaIstnienia"]}
    frames = bdot10k_frames(codes, cache, layers, required=tuple(layers))
    trees, buildings = frames["OT_PTLZ_A"], frames["OT_BUBD_A"]
    return trees[trees["rodzaj"].isin(BDOT10K_FOREST)], standing(buildings)


def standing(buildings: Any) -> Any:
    return buildings[buildings["kategoriaIstnienia"].isin(BDOT10K_STANDING)]


def bdot10k_status(teryt: str) -> str:
    """Sprawdza dostępność paczki BDOT10k bez pobierania."""
    url = BDOT10K.format(woj=teryt[:2], pow=teryt)
    try:
        with requests.get(url, stream=True, timeout=30) as response:
            size = int(response.headers.get("content-length", 0)) / 1e6
            return f"HTTP {response.status_code}, {size:.0f} MB, {url}"
    except requests.RequestException as error:
        return f"niedostępny: {type(error).__name__}"


def blend_terrain(preferred: np.ndarray, fallback: np.ndarray) -> np.ndarray:
    """Uzupełnia luki (np. za granicą państwa) z wyrównaniem poziomu odniesienia."""
    valid = np.isfinite(preferred)
    if not valid.any():
        raise SourceError("NMT GUGiK nie zawiera danych dla obszaru")
    offset = float(np.median(preferred[valid] - fallback[valid]))
    return np.where(valid, preferred, fallback + offset).astype(np.float32)
