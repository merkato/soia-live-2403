"""Kilka obszarów w jednej aplikacji: paczki, logowanie i rozdzielenie danych."""

import json
import sqlite3
import threading
import time
import zipfile

import numpy as np
import pytest

pytest.importorskip("numba")
pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402
from pyproj import Transformer  # noqa: E402

from soia.cli import main  # noqa: E402
from soia.live import accounts as acc  # noqa: E402
from soia.live import areas as ar  # noqa: E402
from soia.live.app import ScenarioStore, create_app  # noqa: E402
from soia.live.dataset import Dataset, Grid, save_dataset  # noqa: E402

TO_WGS = Transformer.from_crs(2180, 4326, always_xy=True)
X0, Y0 = 480000.0, 220000.0
A, B = "0206-0261", "2403"
PASSWORD = "dobre haslo testowe"


def dataset(code, siren="S"):
    grid, surface = Grid(X0, Y0, 50.0, 40, 40), Grid(X0 - 500, Y0 + 500, 20.0, 150, 150)
    lon, lat = TO_WGS.transform(X0 + 1000, Y0 - 1000)
    return Dataset(
        meta={"teryt": code, "nazwa": f"n{code}", "obszar": f"Obszar {code}", "created": "2026-01-01",
              "sources": [], "terrain": "płaski", "gminy": [{"teryt": f"{code[:4]}011", "nazwa": "G"}],
              "powiaty": [{"teryt": c, "nazwa": c} for c in code.split("-")]},
        grid=grid, surface_grid=surface, terrain=np.full(surface.shape, 300, np.float32),
        forest=np.zeros(surface.shape, np.uint8), built=np.zeros(surface.shape, np.uint8),
        gmina=np.ones(grid.shape, np.uint8), population=np.ones(grid.shape, np.float32),
        v10_class=np.zeros(grid.shape, np.uint8), proposals=[],
        sirens=[{"nr_ref": siren, "lat": lat, "lon": lon, "moc_w": 600.0, "wysokosc_nad_terenem_m": 10.0,
                 "rodzaj_syreny": "cyfrowa", "gmina": "G", "in_powiat": True}],
        boundary={"type": "FeatureCollection", "features": []},
    )


def package(tmp, code, siren="S", **options):
    save_dataset(dataset(code, siren), tmp / f"zrodlo-{code}-{siren}")
    return ar.pack(tmp / f"zrodlo-{code}-{siren}", tmp / "dist", **options)


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    root = tmp_path_factory.mktemp("serwer")
    for code in (A, B):
        ar.install(package(root, code, f"S-{code}")["package"], root / "obszary")
    with TestClient(create_app(state_dir=root / "state", areas_dir=root / "obszary"),
                    base_url="https://soia.example.com") as client:
        store = client.app.state.accounts
        for login, areas, admin in (("ania", [A], False), ("olek", [A], False),
                                    ("basia", [B], False), ("szef", [], True)):
            store.set_password(store.add(login, login.title(), areas, admin), PASSWORD)
        yield client


@pytest.fixture
def login(server):
    def start(name=None):
        client = TestClient(server.app, base_url="https://soia.example.com")
        if name:
            assert client.post("/api/login", json={"login": name, "password": PASSWORD}).status_code == 200
        return client
    return start


# -- dostęp ----------------------------------------------------------------------------


def area_routes(app):
    return [(method, route.path) for route in app.routes if route.path.startswith("/api/areas/")
            for method in route.methods]


def test_every_area_route_needs_login_and_right_area(server, login):
    routes = area_routes(server.app)
    assert len(routes) >= 13
    guest, ania = login(), login("ania")
    for method, path in routes:
        for client, code, status in ((guest, A, 401), (guest, "9999", 401), (ania, B, 404), (ania, "9999", 404)):
            url = path.replace("{area}", code).format(key="k", layer="coverage", identifier="x")
            response = client.request(method, url, json={})
            assert response.status_code == status, (method, path, code)
    # Cudzy i nieistniejący obszar są nie do odróżnienia.
    assert ania.get(f"/api/areas/{B}/config").json() == ania.get("/api/areas/9999/config").json()


def test_nothing_else_is_public(server, login):
    public = {"/api/health", "/api/login", "/api/logout", "/api/password", "/", "/{area}/", "/{area}", "/logowanie", "/administracja", "/static"}
    others = {r.path for r in server.app.routes if not r.path.startswith("/api/areas/")} - public
    assert {r for r in others if not r.startswith("/api/admin/")} == {"/api/session"}
    guest = login()
    assert guest.get("/api/session").status_code == 401
    assert guest.get("/api/health").json() == {"status": "ok"}
    assert guest.get("/openapi.json").status_code == guest.get("/api/docs").status_code == 404
    for code in (A, B, "9999"):         # strona nie zdradza, które obszary istnieją
        assert guest.get(f"/{code}/").status_code == 200
        assert guest.get(f"/{code}", follow_redirects=False).headers["location"] == f"/{code}/"
    for wrong in ("/o/2403", "/240", "/abc/", "/favicon.ico", "/2403/x"):
        assert guest.get(wrong).status_code == 404
    page = guest.get(f"/{A}/")
    assert A not in page.text and "frame-ancestors 'none'" in page.headers["content-security-policy"]


def test_session_lists_only_assigned_areas(login):
    def codes(name):
        return [a["code"] for a in login(name).get("/api/session").json()["areas"]]
    assert codes("ania") == [A] and codes("basia") == [B] and codes("szef") == [A, B]
    config = login("ania").get(f"/api/areas/{A}/config")
    assert config.json()["sirens"][0]["nr_ref"] == f"S-{A}"
    assert config.headers["cache-control"] == "no-store"


def test_result_of_one_area_is_not_served_in_another(login):
    boss = login("szef")
    keys = [boss.post(f"/api/areas/{c}/scenario", json={}).json()["key"] for c in (A, B)]
    images = [boss.get(f"/api/areas/{c}/render/{k}/coverage.png") for c, k in zip((A, B), keys)]
    assert [i.status_code for i in images] == [200, 200]
    assert login("basia").get(f"/api/areas/{A}/render/{keys[0]}/coverage.png").status_code == 404


def test_saved_analyses_belong_to_area_and_author(login):
    ania, olek, basia, boss = (login(n) for n in ("ania", "olek", "basia", "szef"))
    url = f"/api/areas/{A}/scenarios"
    body = {"name": "W", "operations": [{"operation": "disable", "nr_ref": f"S-{A}"}]}
    one = ania.post(url, json=body).json()["id"]
    assert [(s["author"], s["editable"]) for s in ania.get(url).json()["scenarios"]] == [("Ania", True)]
    assert [(s["author"], s["editable"]) for s in olek.get(url).json()["scenarios"]] == [("Ania", False)]
    assert olek.get(f"{url}/{one}").json()["editable"] is False
    assert olek.put(f"{url}/{one}", json=body).status_code == olek.delete(f"{url}/{one}").status_code == 403
    # Znajomość identyfikatora nie pomaga w innym obszarze, nawet administratorowi.
    other = f"/api/areas/{B}/scenarios"
    assert basia.get(other).json()["scenarios"] == []
    for client in (basia, boss):
        assert client.get(f"{other}/{one}").status_code == client.delete(f"{other}/{one}").status_code == 404
    assert boss.put(f"{url}/{one}", json={**body, "name": "W2"}).status_code == 200
    assert ania.get(url).json()["scenarios"][0]["author"] == "Ania"
    assert ania.delete(f"{url}/{one}").status_code == 204


def test_rights_change_at_once(server, login):
    store, ania = server.app.state.accounts, login("ania")
    config = f"/api/areas/{B}/config"
    assert ania.get(config).status_code == 404
    store.grant("ania", [B])
    assert ania.get(config).status_code == 200
    store.revoke("ania", [B])
    assert ania.get(config).status_code == 404
    store.set_active("ania", False)
    assert ania.get("/api/session").status_code == 401
    assert ania.post("/api/login", json={"login": "ania", "password": PASSWORD}).status_code == 401
    store.set_active("ania", True)
    assert ania.get("/api/session").status_code == 401      # stara sesja nie wraca


def test_cookie_logout_and_foreign_origin(login):
    guest = login()
    response = guest.post("/api/login", json={"login": " ANIA ", "password": PASSWORD})
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "secure" in cookie and "samesite=lax" in cookie
    url = f"/api/areas/{A}/scenario"
    assert guest.post(url, json={}, headers={"origin": "https://zla.example"}).status_code == 403
    assert guest.post(url, json={}, headers={"origin": "null"}).status_code == 403
    assert guest.post(url, json={}, headers={"origin": "https://soia.example.com"}).status_code == 200
    token = guest.cookies["soia_sesja"]
    assert guest.post("/api/logout").status_code == 200
    replay = login()
    replay.cookies.set("soia_sesja", token)
    assert replay.get("/api/session").status_code == 401
    assert guest.post("/api/login", content=iter([b"{}"])).status_code == 411


# -- panel administratora ----------------------------------------------------------------


def test_every_admin_route_needs_administrator(server, login):
    routes = [(m, r.path) for r in server.app.routes if r.path.startswith("/api/admin/") for m in r.methods]
    assert len(routes) == 4
    guest, ania = login(), login("ania")
    before = server.app.state.accounts.list()
    for method, path in routes:
        for client, status in ((guest, 401), (ania, 403)):
            response = client.request(method, path.replace("{login}", "ania"), json={"login": "zly", "admin": True})
            assert response.status_code == status, (method, path)
    assert server.app.state.accounts.list() == before
    page = guest.get("/administracja")
    assert page.status_code == 200 and "ania" not in page.text
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]


def test_admin_creates_account_and_assigns_areas(login):
    boss, users = login("szef"), "/api/admin/users"
    made = boss.post(users, json={"login": " J.Nowy ", "name": "Jan Nowy", "areas": [A]})
    assert made.status_code == 201 and made.headers["cache-control"] == "no-store"
    def row():
        listing = boss.get(users)
        assert made.json()["code"] not in listing.text and "scrypt" not in listing.text
        return next(u for u in listing.json()["users"] if u["login"] == "j.nowy")
    assert (row()["password_set"], row()["link_active"], row()["areas"]) == (False, True, [A])
    new = login()
    assert new.post("/api/password", json={"code": made.json()["code"], "password": PASSWORD}).status_code == 200
    def codes():
        return [a["code"] for a in new.get("/api/session").json()["areas"]]
    assert codes() == [A] and row()["password_set"] and not row()["link_active"]
    assert boss.put(f"{users}/j.nowy", json={"areas": [B], "name": "J. Nowy"}).status_code == 200
    assert codes() == [B] and row()["name"] == "J. Nowy" and not row()["admin"]
    # Sama zmiana nazwy nie rusza obszarów.
    assert boss.put(f"{users}/j.nowy", json={"name": "Jan"}).status_code == 200 and codes() == [B]
    assert new.get(users).status_code == 403
    boss.put(f"{users}/j.nowy", json={"admin": True})
    assert new.get(users).status_code == 200 and codes() == [A, B]
    boss.put(f"{users}/j.nowy", json={"admin": False})
    assert new.get(users).status_code == 403
    again = boss.post(f"{users}/j.nowy/reset").json()["code"]
    assert new.get("/api/session").status_code == 401
    assert new.post("/api/password", json={"code": again, "password": PASSWORD}).status_code == 200
    boss.put(f"{users}/j.nowy", json={"active": False})
    assert new.get("/api/session").status_code == 401


def test_admin_mistakes_are_refused(server, login):
    boss, users = login("szef"), "/api/admin/users"
    before = server.app.state.accounts.list()
    for body in ({"login": "ania"}, {"login": "zażółć"}, {"login": "x.y", "areas": ["9999"]}, {}):
        assert boss.post(users, json=body).status_code == 422, body
    for name, body in (("ania", {"areas": [A, "9999"]}), ("nikt", {"name": "x"}), ("szef", {"admin": False}),
                       ("SZEF", {"active": False}), ("ania", {"name": "x" * 81})):
        assert boss.put(f"{users}/{name}", json=body).status_code == 422, name
    assert boss.post(f"{users}/szef/reset").status_code == 422
    assert boss.post(users, json={"login": "obcy"}, headers={"origin": "https://zla.example"}).status_code == 403
    assert server.app.state.accounts.list() == before
    # Przypisanie do obszaru bez danych nie przeszkadza w zmianie pozostałych.
    server.app.state.accounts.grant("ania", ["0101"])
    assert boss.put(f"{users}/ania", json={"areas": [A, "0101"]}).status_code == 200
    server.app.state.accounts.revoke("ania", ["0101"])


# -- konta -------------------------------------------------------------------------------


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setitem(acc.SCRYPT, "n", 2)     # szybciej; siła skrótu nie jest tu badana
    return acc.Accounts(tmp_path / "accounts.sqlite")


def test_password_code_works_once_and_expires(store, monkeypatch):
    code = store.add("ania")
    assert store.log_in("ania", "") is None
    for bad in ("krotkie", "x" * 201, "aaaaaaaaaaaaaaa", "ania ania ania"):
        with pytest.raises(acc.AccountError):
            store.set_password(code, bad)
    assert store.user(store.set_password(code, PASSWORD)).login == "ania"
    with pytest.raises(acc.AccountError, match="nieważny"):
        store.set_password(code, PASSWORD)
    session = store.log_in("ania", PASSWORD)
    code = store.reset("ania")
    assert store.user(session) is None and store.log_in("ania", PASSWORD) is None
    now = acc.time.time()
    monkeypatch.setattr(acc.time, "time", lambda: now + acc.CODE_DAYS * 86400 + 1)
    with pytest.raises(acc.AccountError, match="nieważny"):
        store.set_password(code, PASSWORD)


def test_last_administrator_stays(store):
    store.add("szef", admin=True)
    store.add("drugi", admin=True)
    store.update("drugi", admin=False, areas=[A])
    for change in ({"admin": False}, {"active": False}):
        with pytest.raises(acc.AccountError, match="administrator"):
            store.update("szef", areas=[B], **change)
    rows = {u["login"]: u for u in store.list()}
    assert rows["szef"]["admin"] and rows["szef"]["active"] and rows["szef"]["areas"] == []
    assert rows["drugi"]["areas"] == [A]


def test_nothing_secret_is_stored(store):
    code = store.add("ania")
    token = store.set_password(code, PASSWORD)
    dump = "\n".join(sqlite3.connect(store.path).iterdump())
    assert all(secret not in dump for secret in (code, token, PASSWORD))


def test_sessions_expire(store, monkeypatch):
    token, now = store.set_password(store.add("ania"), PASSWORD), acc.time.time()
    clock = [now]
    monkeypatch.setattr(acc.time, "time", lambda: clock[0])
    for _ in range(13):                 # używana co 11 godzin trwa, ale najwyżej 7 dni
        clock[0] += 11 * 3600
        assert store.user(token)
    clock[0] = now + acc.SESSION_MAX_S + 1
    assert store.user(token) is None
    token = store.log_in("ania", PASSWORD)
    clock[0] += acc.SESSION_IDLE_S + 1
    assert store.user(token) is None


def test_login_attempts_are_limited(store, monkeypatch):
    store.set_password(store.add("ania"), PASSWORD)
    for _ in range(acc.FAILS_PER_ADDRESS):
        assert store.log_in("ania", "zle", "1.1.1.1") is None
    with pytest.raises(acc.TooManyAttempts):
        store.log_in("ania", PASSWORD, "1.1.1.1")
    assert store.log_in("ania", PASSWORD, "2.2.2.2")
    now = acc.time.time()
    monkeypatch.setattr(acc.time, "time", lambda: now + acc.FAIL_WINDOW_S + 1)
    for _ in range(acc.FAILS_PER_ADDRESS + 5):      # poprawne logowania nie zużywają limitu
        assert store.log_in("ania", PASSWORD, "1.1.1.1")


def test_bad_logins_and_duplicates(store):
    for login in ("", "a", "zażółć", "a b", "../x"):
        with pytest.raises(acc.AccountError):
            store.add(login)
    store.add("Ania")
    with pytest.raises(acc.AccountError, match="już istnieje"):
        store.add("ania")
    with pytest.raises(acc.AccountError, match="Nie ma konta"):
        store.grant("nikt", [A])


# -- paczki --------------------------------------------------------------------------------


def rewrite(source, target, change):
    """Kopia paczki ze zmienionymi plikami; `change` dostaje słownik nazwa -> bajty."""
    with zipfile.ZipFile(source) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}
    change(files)
    with zipfile.ZipFile(target, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return target


def test_damaged_packages_change_nothing(tmp_path):
    good = package(tmp_path, B)
    areas = tmp_path / "obszary"
    ar.install(good["package"], areas)

    def swap(files):
        files["sirens.json"] = files["sirens.json"].replace(b"600.0", b"900.0")

    def other_area(files):
        manifest = json.loads(files["paczka.json"])
        files["paczka.json"] = json.dumps({**manifest, "area": "0261"}).encode()

    def escape(files):
        files["../../zle.json"] = b"{}"
    for change in (swap, other_area, escape, lambda f: f.pop("rasters.npz"), lambda f: f.pop("paczka.json"),
                   lambda f: f.update({"paczka.json": b"[]"})):
        with pytest.raises(ar.PackageError):
            ar.install(rewrite(good["package"], tmp_path / "zla.zip", change), areas)
    (tmp_path / "zla.zip").write_bytes(b"to nie zip")
    with pytest.raises(ar.PackageError):
        ar.install(tmp_path / "zla.zip", areas)
    assert ar.versions(areas, B) == [good["version"]]
    assert [p.name for p in areas.iterdir()] == [B] and not list(tmp_path.glob("**/zle.json"))


def test_new_version_is_loaded_without_restart(tmp_path, monkeypatch):
    root = tmp_path / "obszary"
    packs = []
    for i, siren in enumerate(("S1", "S2", "S3")):
        class Clock(ar.datetime):
            @classmethod
            def now(cls, tz=None, day=i + 1):
                return cls(2026, 1, day, tzinfo=tz)
        monkeypatch.setattr(ar, "datetime", Clock)
        packs.append(package(tmp_path, B, siren))
    areas = ar.Areas(root)
    assert areas.codes() == [] and areas.get(B) is None
    for pack, siren in zip(packs, ("S1", "S2", "S3")):
        ar.install(pack["package"], root)
        assert list(areas.get(B).by_ref) == [siren]
        assert areas.get(B) is areas.get(B)
    assert ar.versions(root, B) == [p["version"] for p in packs[1:]]
    ar.rollback(root, B)
    assert list(areas.get(B).by_ref) == ["S2"]


def test_only_recent_areas_stay_in_memory(tmp_path):
    for code in ("0101", "0102", "0103"):
        ar.install(package(tmp_path, code)["package"], tmp_path / "obszary")
    areas = ar.Areas(tmp_path / "obszary", max_loaded=2)
    for code in ("0101", "0102", "0101", "0103"):
        assert areas.get(code)
    assert areas.loaded() == ["0101", "0103"]
    for bad in ("..", "0101/..", "", "0104", "aktualna"):
        assert areas.get(bad) is None


def test_areas_load_at_start(tmp_path, monkeypatch):
    for code in ("0101", "0102", "0103", "0104"):
        ar.install(package(tmp_path, code)["package"], tmp_path / "obszary")
    load = ar.load_dataset

    def damaged(path):
        if path.parent.name == "0101":           # nazwa wersji ma datę, np. 20270101
            raise ValueError("uszkodzone dane")
        return load(path)

    monkeypatch.setattr(ar, "load_dataset", damaged)
    app = create_app(state_dir=tmp_path / "state", areas_dir=tmp_path / "obszary", max_loaded=3, preload=True)
    with TestClient(app) as client:
        assert client.get("/api/health").status_code == 200      # nie czeka na dane
        for _ in range(300):
            if len(app.state.areas.loaded()) == 2:
                break
            time.sleep(0.1)
        assert app.state.areas.loaded() == ["0102", "0103"]      # błąd i limit nie zatrzymują reszty
    stop = threading.Event()
    stop.set()
    idle = ar.Areas(tmp_path / "obszary")
    idle.preload(stop)
    assert idle.loaded() == []


def test_siren_kinds_travel_with_the_package(tmp_path):
    ar.install(package(tmp_path, B, siren_kinds={"cyfrowa": "elektroniczna"})["package"], tmp_path / "o")
    assert ar.Areas(tmp_path / "o").get(B).data.meta["siren_kinds"] == {"cyfrowa": "elektroniczna"}


# -- tryby i polecenia -----------------------------------------------------------------------


def test_old_analyses_move_to_the_single_area(tmp_path):
    save_dataset(dataset(B), tmp_path / "data")
    (tmp_path / "state").mkdir()
    with sqlite3.connect(tmp_path / "state/scenarios.sqlite") as db:
        db.execute("CREATE TABLE scenarios (id TEXT PRIMARY KEY, name TEXT, created TEXT, operations TEXT)")
        db.execute("INSERT INTO scenarios VALUES ('x','Stara','2026-01-01T00:00:00+00:00','[]')")
    db.close()
    with TestClient(create_app(tmp_path / "data", tmp_path / "state")) as client:
        assert client.get("/api/session").json()["user"] is None
        [saved] = client.get(f"/api/areas/{B}/scenarios").json()["scenarios"]
        assert (saved["name"], saved["author"], saved["editable"]) == ("Stara", "", True)
        assert client.post("/api/login", json={"login": "a", "password": "b"}).status_code in {404, 405}
    assert ScenarioStore(tmp_path / "state/scenarios.sqlite").list(A) == []


def test_catalogue_without_login_is_refused(tmp_path):
    ar.install(package(tmp_path, B)["package"], tmp_path / "obszary")
    with pytest.raises(FileNotFoundError), TestClient(create_app(tmp_path / "obszary", tmp_path / "state")):
        pass
    with pytest.raises(ValueError):
        create_app(tmp_path / "a", areas_dir=tmp_path / "b")


def test_commands(tmp_path, capsys):
    save_dataset(dataset(B), tmp_path / "data")
    areas, state = str(tmp_path / "obszary"), str(tmp_path / "state")
    assert main(["live", "pack", "--data", str(tmp_path / "data"), "--output", str(tmp_path / "dist"),
                 "--siren-kinds", "cyfrowa=elektroniczna"]) == 0
    packed = json.loads(capsys.readouterr().out)
    assert main(["live", "install", packed["package"], "--areas", areas]) == 0
    capsys.readouterr()
    assert main(["live", "areas", "--areas", areas]) == 0
    assert json.loads(capsys.readouterr().out)[0]["versions"] == [packed["version"]]
    user = ["live", "user"]
    assert main([*user, "add", "ania", "--area", B, "--state", state, "--url", "https://x.pl/"]) == 0
    assert "https://x.pl/logowanie#kod=" in capsys.readouterr().out
    assert main([*user, "grant", "ania", "--area", "zly", "--state", state]) == 2
    assert main([*user, "grant", "ania", "--area", A, "--state", state]) == 0
    capsys.readouterr()
    assert main([*user, "list", "--state", state]) == 0
    assert json.loads(capsys.readouterr().out)[0]["areas"] == [A, B]
    assert main(["live", "rollback", B, "--areas", areas]) == 2
