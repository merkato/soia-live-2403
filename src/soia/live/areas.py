"""Obszary (powiaty) obsługiwane przez jedną aplikację oraz paczki z ich danymi.

Katalog obszarów ma podkatalog na każdy kod, np. `2403` albo `0206-0261`. Paczka trafia do
`KOD/WERSJA`, a plik `KOD/aktualna` wskazuje używaną wersję, więc podmiana jest niepodzielna.
Podkatalog może też być zwykłym zestawem danych, bez wersji.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
import threading
import time
import zipfile
from collections import OrderedDict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .dataset import Dataset, load_dataset, powiat_codes
from .engine import Engine
from .noise import CLASSES as NOISE_CLASSES

CODE = re.compile(r"\d{4}(-\d{4})*")
VERSION = re.compile(r"\d{8}T\d{6}Z-[0-9a-f]{8}")
CURRENT = "aktualna"
MANIFEST = "paczka.json"
PACKAGE_FORMAT = 1
REQUIRED = {"meta.json", "rasters.npz", "sirens.json", "proposals.json", "boundary.json"}
FILES = REQUIRED | {"sites.json"}
MAX_PACKAGE = 1024**3       # suma rozmiarów po rozpakowaniu
KEEP_VERSIONS = 2


class PackageError(RuntimeError):
    """Paczka jest uszkodzona, niepełna albo opisuje inny obszar."""


def area_label(meta: dict[str, Any]) -> str:
    return meta.get("obszar") or f"powiat {meta['nazwa']}"


def _hash(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _write_atomic(path: Path, text: str) -> None:
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".nowa-")
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(text)
    Path(name).chmod(0o644)
    os.replace(name, path)


def _check_dataset(root: Path) -> Dataset:
    try:
        data = load_dataset(root)
    except Exception as error:
        raise PackageError(f"Nie można wczytać danych: {error}") from error
    surface = {"terrain", "forest", "built"}
    for name in ("terrain", "forest", "built", "gmina", "population", "v10_class", "v10_loss", "risk",
                 "noise"):
        array, grid = getattr(data, name), data.surface_grid if name in surface else data.grid
        if array is not None and array.shape != grid.shape:
            raise PackageError(f"Rozmiar rastra {name} nie zgadza się z siatką")
    if data.noise is not None:
        kinds = data.noise[data.mask]
        if kinds.size and not 1 <= kinds.min() <= kinds.max() <= len(NOISE_CLASSES):
            raise PackageError("Raster hałasu tła ma nieznany rodzaj terenu")
    return data


# -- paczki --------------------------------------------------------------------------


def pack(root: Path, output: Path, siren_kinds: dict[str, str] | None = None) -> dict[str, Any]:
    """Zestaw danych jako jeden plik ZIP z sumami kontrolnymi."""
    data = _check_dataset(root)
    area = data.meta["teryt"]
    if not CODE.fullmatch(area):
        raise PackageError(f"Niepoprawny kod obszaru: {area}")
    with tempfile.TemporaryDirectory() as tmp:
        meta = json.loads((root / "meta.json").read_text(encoding="utf-8"))
        if siren_kinds:
            meta["siren_kinds"] = siren_kinds
        meta_path = Path(tmp) / "meta.json"
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
        paths = {name: root / name for name in sorted(FILES) if (root / name).exists()}
        paths["meta.json"] = meta_path
        files = {name: {"sha256": _hash(p), "size": p.stat().st_size} for name, p in paths.items()}
        digest = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
        version = f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{digest[:8]}"
        manifest = {
            "format": PACKAGE_FORMAT, "area": area, "name": area_label(meta), "version": version,
            "created": meta["created"], "files": files,
        }
        output.mkdir(parents=True, exist_ok=True)
        target = output / f"soia-{area}-{version}.zip"
        partial = target.with_suffix(".tmp")
        with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(MANIFEST, json.dumps(manifest, ensure_ascii=False, indent=1))
            for name, path in paths.items():
                # Rastry są już skompresowane.
                kind = zipfile.ZIP_STORED if name.endswith(".npz") else zipfile.ZIP_DEFLATED
                archive.write(path, name, compress_type=kind)
        os.replace(partial, target)
    return {"package": str(target), "size": target.stat().st_size,
            **{k: manifest[k] for k in ("area", "name", "version")}}


def _read_manifest(archive: zipfile.ZipFile) -> dict[str, Any]:
    names = [item.filename for item in archive.infolist()]
    if len(names) != len(set(names)) or MANIFEST not in names:
        raise PackageError(f"To nie jest paczka powiatu: brak pliku {MANIFEST}")
    if archive.getinfo(MANIFEST).file_size > 100_000:
        raise PackageError("Zbyt duży opis paczki")
    try:
        manifest = json.loads(archive.read(MANIFEST))
        files = manifest["files"]
        valid = (
            manifest["format"] == PACKAGE_FORMAT
            and CODE.fullmatch(manifest["area"]) and VERSION.fullmatch(manifest["version"])
            and REQUIRED <= set(files) <= FILES and set(names) == {MANIFEST, *files}
            and all(archive.getinfo(n).file_size == f["size"] for n, f in files.items())
        )
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise PackageError(f"Niepoprawny opis paczki: {error}") from error
    if not valid:
        raise PackageError("Opis paczki nie zgadza się z jej zawartością")
    if sum(f["size"] for f in files.values()) > MAX_PACKAGE:
        raise PackageError("Paczka jest zbyt duża")
    return manifest


def install(package: Path, areas: Path) -> dict[str, Any]:
    """Sprawdza paczkę w całości i dopiero wtedy przełącza obszar na nową wersję."""
    areas.mkdir(parents=True, exist_ok=True)
    try:
        archive = zipfile.ZipFile(package)
    except (zipfile.BadZipFile, OSError) as error:
        raise PackageError(f"Nie można otworzyć paczki: {error}") from error
    staging = Path(tempfile.mkdtemp(dir=areas, prefix=".wgrywanie-"))
    try:
        with archive:
            manifest = _read_manifest(archive)
            for name, expected in manifest["files"].items():
                # Nazwa pochodzi z zamkniętej listy, więc plik nie wyjdzie poza katalog.
                try:
                    with archive.open(name) as source, (staging / name).open("wb") as target:
                        shutil.copyfileobj(source, target)
                except (zipfile.BadZipFile, EOFError) as error:
                    raise PackageError(f"Uszkodzony plik: {name}") from error
                if _hash(staging / name) != expected["sha256"]:
                    raise PackageError(f"Zła suma kontrolna: {name}")
        data = _check_dataset(staging)
        area, version = manifest["area"], manifest["version"]
        if data.meta["teryt"] != area or sorted(powiat_codes(data.meta)) != sorted(area.split("-")):
            raise PackageError("Kod obszaru w paczce nie zgadza się z danymi")
        home = areas / area
        if (home / "meta.json").exists():
            raise PackageError(f"{home} to zwykły zestaw danych, bez wersji; paczka go nie zastąpi")
        home.mkdir(exist_ok=True)
        if (home / version).exists():
            shutil.rmtree(staging)
        else:
            staging.chmod(0o755)
            os.replace(staging, home / version)
        previous = _current(home)
        _write_atomic(home / CURRENT, version)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    keep = {version, previous}
    others = sorted((p.name for p in home.iterdir() if VERSION.fullmatch(p.name) and p.name not in keep),
                    reverse=True)
    for name in others[max(0, KEEP_VERSIONS - len(keep - {None})):]:
        shutil.rmtree(home / name, ignore_errors=True)
    return {"area": area, "name": manifest["name"], "version": version, "previous": previous}


def _current(home: Path) -> str | None:
    try:
        version = (home / CURRENT).read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None
    return version if VERSION.fullmatch(version) and (home / version).is_dir() else None


def versions(areas: Path, area: str) -> list[str]:
    home = areas / area
    if not CODE.fullmatch(area) or not home.is_dir():
        return []
    return sorted(p.name for p in home.iterdir() if VERSION.fullmatch(p.name))


def rollback(areas: Path, area: str) -> dict[str, Any]:
    """Przełącza obszar na drugą zachowaną wersję."""
    now = _current(areas / area) if CODE.fullmatch(area) else None
    others = [v for v in versions(areas, area) if v != now]
    if not others:
        raise PackageError(f"Obszar {area} nie ma innej zachowanej wersji")
    _write_atomic(areas / area / CURRENT, others[-1])
    return {"area": area, "version": others[-1], "previous": now}


# -- wczytane obszary -------------------------------------------------------------------


class Areas:
    """Silniki obszarów wczytywane na żądanie; w pamięci zostają ostatnio używane."""

    def __init__(self, root: Path, max_loaded: int = 4):
        self.root, self.max_loaded = root, max(1, max_loaded)
        self.single = (root / "meta.json").exists()
        self._engines: OrderedDict[str, tuple[tuple, Engine]] = OrderedDict()
        self._meta: dict[str, tuple[tuple, dict[str, Any]]] = {}
        self._lock = threading.Lock()
        self._loading: dict[str, threading.Lock] = {}

    def _path(self, code: str) -> Path | None:
        if self.single:
            return self.root if code == self._read_meta("", self.root)["teryt"] else None
        if not CODE.fullmatch(code):
            return None
        home = self.root / code
        version = _current(home)
        path = home / version if version else home
        return path if (path / "meta.json").exists() else None

    @staticmethod
    def _stamp(path: Path) -> tuple[str, int, int]:
        return str(path), *((path / n).stat().st_mtime_ns for n in ("meta.json", "rasters.npz"))

    def _read_meta(self, code: str, path: Path) -> dict[str, Any]:
        stamp = self._stamp(path)
        known = self._meta.get(code)
        if known is None or known[0] != stamp:
            known = (stamp, json.loads((path / "meta.json").read_text(encoding="utf-8")))
            self._meta[code] = known
        return known[1]

    def codes(self) -> list[str]:
        if self.single:
            return [self._read_meta("", self.root)["teryt"]]
        if not self.root.is_dir():
            return []
        return sorted(p.name for p in self.root.iterdir() if self._path(p.name))

    def describe(self, code: str) -> dict[str, Any] | None:
        path = self._path(code)
        if path is None:
            return None
        meta = self._read_meta("" if self.single else code, path)
        return {"code": code, "name": area_label(meta), "created": meta["created"]}

    def get(self, code: str) -> Engine | None:
        path = self._path(code)
        if path is None:
            return None
        with self._lock:
            loading = self._loading.setdefault(code, threading.Lock())
        # Równoczesne pytania o ten sam obszar czekają na jedno wczytanie.
        with loading:
            stamp = self._stamp(path)
            with self._lock:
                known = self._engines.get(code)
                if known and known[0] == stamp:
                    self._engines.move_to_end(code)
                    return known[1]
                # Stara wersja i nadmiar znikają przed wczytaniem, żeby nie zajmować pamięci dwa razy.
                self._engines.pop(code, None)
                while len(self._engines) >= self.max_loaded:
                    self._engines.popitem(last=False)
            engine = Engine(load_dataset(path))
            with self._lock:
                self._engines[code] = (stamp, engine)
                self._engines.move_to_end(code)
                while len(self._engines) > self.max_loaded:
                    self._engines.popitem(last=False)
            return engine

    def preload(self, stop: threading.Event) -> None:
        """Wczytuje obszary zaraz po starcie, żeby pierwszy użytkownik nie czekał."""
        log = logging.getLogger("uvicorn.error")
        for code in self.codes()[:self.max_loaded]:
            if stop.is_set():
                return
            began = time.monotonic()
            try:
                engine = self.get(code)
                if engine is not None:
                    engine.evaluate([])
            except Exception:                 # uszkodzony obszar nie może zatrzymać pozostałych
                log.exception("Nie udało się wczytać obszaru %s", code)
            else:
                log.info("Obszar %s gotowy po %.0f s", code, time.monotonic() - began)

    def loaded(self) -> list[str]:
        with self._lock:
            return list(self._engines)
