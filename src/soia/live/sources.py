"""Pobieranie danych wejściowych dla jednego powiatu.

Teren: NMT GUGiK (WCS, dane PZGiK) albo - gdy usługa jest niedostępna lub obszar
leży poza Polską - Copernicus DEM GLO-30. Las: ESA WorldCover 10 m. Zabudowa
i ludność: warstwy V11 z wydania krajowego.
"""

from __future__ import annotations

import io
import math
import os
import shutil
import time
import zipfile
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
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
# Arkusze nowszych nalotów bywają tylko w układzie wysokości EVRF2007.
GUGIK_KRON, GUGIK_EVRF = "DTM_PL-KRON86-NH_TIFF", "DTM_PL-EVRF2007-NH_TIFF"
BDOT10K = "https://opendata.geoportal.gov.pl/bdot10k/schemat2021/{woj}/{pow}_GML.zip"
COPERNICUS = "https://copernicus-dem-30m.s3.amazonaws.com/{name}/{name}.tif"
WORLDCOVER = (
    "https://esa-worldcover.s3.eu-central-1.amazonaws.com/v200/2021/map/"
    "ESA_WorldCover_10m_2021_v200_{name}_Map.tif"
)
WORLDCOVER_TREES = 10
WORLDCOVER_NODATA = 0
CHUNK = 32 * 1024 * 1024
GUGIK_PAUSES = (5, 15, 30, 60)  # sekundy przed kolejnymi próbami


class SourceError(RuntimeError):
    """Źródło danych jest niedostępne albo zwróciło niepoprawną odpowiedź."""


class RejectedError(SourceError):
    """Serwer odrzucił zapytanie (np. HTTP 403 lub 404); ponawianie nic nie da."""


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


def _gugik_tile(session: requests.Session, grid: Grid, box: tuple[int, int, int, int],
                cache: Path, coverage: str, *, refresh: bool = False) -> np.ndarray:
    """Jeden fragment NMT; `box` to wiersz, kolumna, liczba wierszy i kolumn siatki."""
    r0, c0, rows, cols = box
    west, north = grid.x0 + c0 * grid.cell, grid.y0 - r0 * grid.cell
    bounds = (west, north - rows * grid.cell, west + cols * grid.cell, north)
    prefix = "nmt" if coverage == GUGIK_KRON else "nmt_evrf"
    path = cache / f"{prefix}_{grid.cell:g}_{west:.0f}_{north:.0f}_{cols}x{rows}.tif"
    if refresh or not path.exists():
        try:
            response = session.get(GUGIK_NMT_WCS, timeout=90, params={
                "SERVICE": "WCS", "VERSION": "1.0.0", "REQUEST": "GetCoverage",
                "COVERAGE": coverage, "FORMAT": "image/tiff",
                "CRS": "EPSG:2180", "RESPONSE_CRS": "EPSG:2180",
                "BBOX": ",".join(f"{value:.2f}" for value in bounds),
                "WIDTH": cols, "HEIGHT": rows,
            })
            response.raise_for_status()
        except requests.RequestException as error:
            status = getattr(error.response, "status_code", None)
            permanent = status is not None and status < 500 and status not in (408, 429)
            kind = RejectedError if permanent else SourceError
            raise kind(f"NMT GUGiK niedostępny: {error}") from error
        if response.content[:4] not in (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+"):
            raise SourceError(f"NMT GUGiK: odpowiedź nie jest GeoTIFF: {response.text[:200]}")
        partial = path.with_suffix(f".{os.getpid()}.part")
        partial.write_bytes(response.content)
        partial.replace(path)
    try:
        with rasterio.open(path) as src:
            data, nodata = src.read(1).astype(np.float32), src.nodata
    except rasterio.errors.RasterioError as error:
        path.unlink()
        raise SourceError(f"NMT GUGiK: uszkodzony plik: {error}") from error
    if data.shape != (rows, cols):
        path.unlink()
        raise SourceError(f"NMT GUGiK: nieoczekiwany rozmiar {data.shape}")
    if nodata is not None:
        data[data == nodata] = np.nan
    # Poza zasięgiem danych usługa zwraca zero albo duże wartości ujemne.
    data[(data == 0) | (data < -10)] = np.nan
    return data


def _gugik_layer(
    grid: Grid, cache: Path, coverage: str, wanted: np.ndarray, tile_cells: int, min_cells: int
) -> np.ndarray:
    """Fragmenty jednej warstwy NMT, które zawierają potrzebne komórki (`wanted`).

    Geoportal bywa przeciążony i zrywa połączenia bez odpowiedzi, dlatego nieudany
    fragment jest ponawiany po coraz dłuższych przerwach, a potem dzielony. Pobrane fragmenty zostają w `cache`, więc ponowne
    uruchomienie kontynuuje pracę.
    """
    out = np.full(grid.shape, np.nan, dtype=np.float32)
    session = requests.Session()
    session.headers["Connection"] = "close"  # serwer zamyka bezczynne połączenia
    cache.mkdir(parents=True, exist_ok=True)
    good: tuple[int, int, int, int] | None = None
    size, done, shown, gaps = tile_cells, 0, 0, 0

    def fetch(box: tuple[int, int, int, int]) -> None:
        nonlocal good, size, done, shown, gaps
        r0, c0, rows, cols = box
        side = max(rows, cols)
        pauses = GUGIK_PAUSES if side <= min_cells else GUGIK_PAUSES[:3]
        data = None
        if side <= size:
            for pause in (*pauses, None):
                try:
                    data = _gugik_tile(session, grid, box, cache, coverage)
                    break
                except RejectedError:
                    raise
                except SourceError as failure:
                    error = failure
                    if pause is not None:
                        print(f"NMT GUGiK nie odpowiada, kolejna próba za {pause} s", flush=True)
                        time.sleep(pause)
        if data is None and side > min_cells:
            half = math.ceil(side / 2)
            before = good
            for r in range(r0, r0 + rows, half):
                for c in range(c0, c0 + cols, half):
                    fetch((r, c, min(half, r0 + rows - r), min(half, c0 + cols - c)))
            if good != before and half < size:
                size = half
                print(f"NMT GUGiK: mniejsze fragmenty, {half * grid.cell / 1000:g} km", flush=True)
            return
        if data is None:
            # Pojedyncza luka (np. za granicą) czy awaria całej usługi? Rozstrzyga
            # ponowne pobranie fragmentu, który wcześniej się udał.
            if good is None:
                raise error
            try:
                _gugik_tile(session, grid, good, cache, coverage, refresh=True)
            except SourceError:
                raise SourceError(
                    f"{error}\nPobrane fragmenty są zapisane; ponowne uruchomienie dokończy resztę."
                ) from error
            gaps += 1
        else:
            good = box
            out[r0 : r0 + rows, c0 : c0 + cols] = data
        done += rows * cols
        percent = 100 * done // total
        if percent >= shown + 5:
            shown = percent
            print(f"NMT GUGiK: {percent}%", flush=True)

    boxes = [
        (r, c, min(tile_cells, grid.rows - r), min(tile_cells, grid.cols - c))
        for r in range(0, grid.rows, tile_cells)
        for c in range(0, grid.cols, tile_cells)
        if wanted[r : r + tile_cells, c : c + tile_cells].any()
    ]
    total = sum(rows * cols for _, _, rows, cols in boxes)
    # Od środka: powiat na pewno leży w Polsce, a brzegi bufora mogą być za granicą.
    boxes.sort(key=lambda b: math.hypot(b[0] + b[2] / 2 - grid.rows / 2,
                                        b[1] + b[3] / 2 - grid.cols / 2))
    for box in boxes:
        fetch(box)
    if gaps:
        print(f"NMT GUGiK: {gaps} fragmentów bez odpowiedzi", flush=True)
    return out


def gugik_terrain(
    grid: Grid, cache: Path, required: np.ndarray | None = None,
    *, tile_cells: int = 1000, small_cells: int = 200, min_cells: int = 125,
) -> np.ndarray:
    """NMT GUGiK w rozdzielczości siatki, z obu warstw wysokościowych usługi.

    Braki warstwy KRON86 uzupełnia EVRF2007 po wyrównaniu poziomu. Jeśli w obszarze
    `required` (powiat) nadal czegoś brakuje, zapytania są ponawiane w fragmentach 2 km,
    bo przy większych usługa może bez błędu oddać puste miejsce.
    """
    required = np.zeros(grid.shape, bool) if required is None else required
    print("NMT GUGiK, warstwa KRON86", flush=True)
    kron = _gugik_layer(grid, cache, GUGIK_KRON, np.ones(grid.shape, bool), tile_cells, min_cells)
    evrf = np.full(grid.shape, np.nan, dtype=np.float32)

    def missing() -> np.ndarray:
        return np.isnan(kron) & np.isnan(evrf)

    def report() -> None:
        if required.any():
            print(f"Pokrycie powiatu: {1 - missing()[required].mean():.1%}", flush=True)

    report()
    for layer, coverage, cells, only_required in (
        (evrf, GUGIK_EVRF, tile_cells, False),
        (kron, GUGIK_KRON, small_cells, True),
        (evrf, GUGIK_EVRF, small_cells, True),
    ):
        wanted = missing() & required if only_required else missing()
        if not wanted.any() or cells > tile_cells:
            continue
        name = "KRON86" if coverage == GUGIK_KRON else "EVRF2007"
        print(f"NMT GUGiK, uzupełnianie z warstwy {name}", flush=True)
        try:
            extra = _gugik_layer(grid, cache, coverage, wanted, cells, min(cells, min_cells))
        except SourceError as error:
            print(f"Uwaga: warstwa {name}: {error}", flush=True)
            continue
        np.copyto(layer, extra, where=np.isnan(layer))
        report()
    both = np.isfinite(kron) & np.isfinite(evrf)
    offset = float(np.median(kron[both] - evrf[both])) if both.any() else 0.0
    return np.where(np.isnan(kron), evrf + offset, kron).astype(np.float32)


def bdot10k_status(teryt: str) -> str:
    """Sprawdza tylko dostępność paczki BDOT10k; model jeszcze z niej nie korzysta."""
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
