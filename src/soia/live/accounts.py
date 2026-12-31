"""Konta, sesje i przypisanie użytkowników do obszarów.

Hasło ustawia sam użytkownik, z jednorazowego kodu od administratora. W bazie są tylko
skróty haseł, kodów i identyfikatorów sesji.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sqlite3
import threading
import time
from collections.abc import Iterable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

LOGIN = re.compile(r"[a-z0-9][a-z0-9._@-]{1,63}")
MIN_PASSWORD, MAX_PASSWORD = 12, 200
CODE_DAYS = 7
SESSION_IDLE_S, SESSION_MAX_S = 12 * 3600, 7 * 24 * 3600
SESSION_TOUCH_S = 600
SCRYPT = {"n": 2**15, "r": 8, "p": 1, "maxmem": 64 * 1024 * 1024}
# Nieudane logowania w oknie: z jednego adresu na dane konto i łącznie na konto.
FAIL_WINDOW_S, FAILS_PER_ADDRESS, FAILS_PER_LOGIN = 900, 10, 50

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  login TEXT PRIMARY KEY, name TEXT NOT NULL, admin INTEGER NOT NULL DEFAULT 0,
  active INTEGER NOT NULL DEFAULT 1, password TEXT, code TEXT, code_expires REAL);
CREATE TABLE IF NOT EXISTS grants (
  login TEXT NOT NULL REFERENCES users(login) ON DELETE CASCADE, area TEXT NOT NULL,
  PRIMARY KEY (login, area));
CREATE TABLE IF NOT EXISTS sessions (
  token TEXT PRIMARY KEY, login TEXT NOT NULL REFERENCES users(login) ON DELETE CASCADE,
  created REAL NOT NULL, seen REAL NOT NULL);
"""


class AccountError(RuntimeError):
    """Operacja na koncie jest niedozwolona albo ma złe dane."""


class TooManyAttempts(AccountError):
    """Zbyt wiele nieudanych prób logowania."""


@dataclass(frozen=True)
class User:
    login: str
    name: str
    admin: bool
    areas: frozenset[str]

    def may_open(self, area: str) -> bool:
        return self.admin or area in self.areas


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Accounts:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._hashing = threading.Lock()    # jedno liczenie zajmuje 32 MB
        self._fails: dict[tuple[str, str], list[float]] = {}
        self._fails_lock = threading.Lock()
        with closing(self._connect()) as db:
            db.executescript(SCHEMA)
        self._dummy = self._hash_password(secrets.token_urlsafe())

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=10)
        db.execute("PRAGMA foreign_keys=ON")
        return db

    # -- hasła --------------------------------------------------------------------------

    def _hash_password(self, password: str, salt: bytes | None = None) -> str:
        salt = salt or secrets.token_bytes(16)
        with self._hashing:
            key = hashlib.scrypt(password.encode(), salt=salt, dklen=32, **SCRYPT)
        return f"scrypt${salt.hex()}${key.hex()}"

    def _matches(self, password: str, stored: str) -> bool:
        salt = bytes.fromhex(stored.split("$")[1])
        return hmac.compare_digest(self._hash_password(password, salt), stored)

    @staticmethod
    def _check_new(password: str, login: str) -> None:
        if not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
            raise AccountError(f"Hasło musi mieć od {MIN_PASSWORD} do {MAX_PASSWORD} znaków")
        if login in password.lower() or len(set(password)) < 5:
            raise AccountError("Hasło jest zbyt łatwe do odgadnięcia")

    # -- administracja ------------------------------------------------------------------

    @staticmethod
    def _login(login: str) -> str:
        login = login.strip().lower()
        if not LOGIN.fullmatch(login):
            raise AccountError("Login: 2–64 znaki, małe litery bez polskich znaków, cyfry i . _ @ -")
        return login

    def _new_code(self, db: sqlite3.Connection, login: str) -> str:
        code = secrets.token_urlsafe(24)
        db.execute("UPDATE users SET code=?, code_expires=? WHERE login=?",
                   (_digest(code), time.time() + CODE_DAYS * 86400, login))
        return code

    def add(self, login: str, name: str = "", areas: Iterable[str] = (), admin: bool = False) -> str:
        """Nowe konto bez hasła; zwraca jednorazowy kod do jego ustawienia."""
        login = self._login(login)
        with closing(self._connect()) as db, db:
            try:
                db.execute("INSERT INTO users(login,name,admin) VALUES (?,?,?)",
                           (login, name.strip() or login, int(admin)))
            except sqlite3.IntegrityError as error:
                raise AccountError(f"Konto {login} już istnieje") from error
            db.executemany("INSERT OR IGNORE INTO grants VALUES (?,?)", [(login, a) for a in areas])
            return self._new_code(db, login)

    def _existing(self, db: sqlite3.Connection, login: str) -> str:
        login = self._login(login)
        if db.execute("SELECT 1 FROM users WHERE login=?", (login,)).fetchone() is None:
            raise AccountError(f"Nie ma konta {login}")
        return login

    def reset(self, login: str) -> str:
        """Unieważnia hasło i sesje; zwraca nowy kod."""
        with closing(self._connect()) as db, db:
            login = self._existing(db, login)
            db.execute("UPDATE users SET password=NULL WHERE login=?", (login,))
            db.execute("DELETE FROM sessions WHERE login=?", (login,))
            return self._new_code(db, login)

    def grant(self, login: str, areas: Iterable[str]) -> None:
        with closing(self._connect()) as db, db:
            login = self._existing(db, login)
            db.executemany("INSERT OR IGNORE INTO grants VALUES (?,?)", [(login, a) for a in areas])

    def revoke(self, login: str, areas: Iterable[str]) -> None:
        with closing(self._connect()) as db, db:
            login = self._existing(db, login)
            db.executemany("DELETE FROM grants WHERE login=? AND area=?", [(login, a) for a in areas])

    def set_active(self, login: str, active: bool) -> None:
        with closing(self._connect()) as db, db:
            login = self._existing(db, login)
            db.execute("UPDATE users SET active=? WHERE login=?", (int(active), login))
            if not active:
                db.execute("DELETE FROM sessions WHERE login=?", (login,))

    def update(self, login: str, *, name: str | None = None, admin: bool | None = None,
               active: bool | None = None, areas: Iterable[str] | None = None) -> None:
        """Zmienia podane pola naraz; `areas` zastępuje całe przypisanie."""
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            login = self._existing(db, login)
            if name is not None:
                db.execute("UPDATE users SET name=? WHERE login=?", (name.strip() or login, login))
            if admin is not None:
                db.execute("UPDATE users SET admin=? WHERE login=?", (int(admin), login))
            if active is not None:
                db.execute("UPDATE users SET active=? WHERE login=?", (int(active), login))
                if not active:
                    db.execute("DELETE FROM sessions WHERE login=?", (login,))
            if areas is not None:
                db.execute("DELETE FROM grants WHERE login=?", (login,))
                db.executemany("INSERT OR IGNORE INTO grants VALUES (?,?)", [(login, a) for a in areas])
            # Bez administratora nikt nie mógłby już zarządzać kontami w aplikacji.
            if (admin is False or active is False) and db.execute(
                "SELECT 1 FROM users WHERE admin=1 AND active=1"
            ).fetchone() is None:
                raise AccountError("Musi zostać co najmniej jeden aktywny administrator")

    def list(self) -> list[dict[str, Any]]:
        with closing(self._connect()) as db:
            grants: dict[str, list[str]] = {}
            for login, area in db.execute("SELECT login,area FROM grants ORDER BY area"):
                grants.setdefault(login, []).append(area)
            return [
                {"login": r[0], "name": r[1], "admin": bool(r[2]), "active": bool(r[3]),
                 "password_set": r[4] is not None, "link_active": (r[5] or 0) > time.time(),
                 "areas": grants.get(r[0], [])}
                for r in db.execute(
                    "SELECT login,name,admin,active,password,code_expires FROM users ORDER BY login")
            ]

    # -- logowanie -----------------------------------------------------------------------

    def _failures(self, key: tuple[str, str], now: float) -> int:
        recent = [t for t in self._fails.get(key, ()) if t > now - FAIL_WINDOW_S]
        if recent:
            self._fails[key] = recent
        else:
            self._fails.pop(key, None)
        return len(recent)

    def _reserve(self, login: str, address: str) -> None:
        """Liczy próbę przed sprawdzeniem hasła, żeby równoczesne próby nie ominęły limitu."""
        now = time.time()
        with self._fails_lock:
            if len(self._fails) > 10_000:
                for key in list(self._fails):
                    self._failures(key, now)
            if (self._failures((login, address), now) >= FAILS_PER_ADDRESS
                    or self._failures((login, ""), now) >= FAILS_PER_LOGIN):
                raise TooManyAttempts("Zbyt wiele nieudanych prób. Spróbuj ponownie za 15 minut.")
            for key in ((login, address), (login, "")):
                self._fails.setdefault(key, []).append(now)

    def _succeeded(self, login: str, address: str) -> None:
        with self._fails_lock:
            self._fails.pop((login, address), None)
            if total := self._fails.get((login, "")):
                total.pop()

    def _start(self, db: sqlite3.Connection, login: str) -> str:
        token, now = secrets.token_urlsafe(32), time.time()
        db.execute("DELETE FROM sessions WHERE seen<? OR created<?",
                   (now - SESSION_IDLE_S, now - SESSION_MAX_S))
        db.execute("INSERT INTO sessions VALUES (?,?,?,?)", (_digest(token), login, now, now))
        return token

    def log_in(self, login: str, password: str, address: str = "") -> str | None:
        """Identyfikator nowej sesji albo None; czas odpowiedzi nie zdradza, czy konto istnieje."""
        login = login.strip().lower()[:64]
        self._reserve(login, address)
        with closing(self._connect()) as db:
            row = db.execute("SELECT password FROM users WHERE login=? AND active=1", (login,)).fetchone()
        stored = row[0] if row and row[0] else None
        if not self._matches(password[:MAX_PASSWORD + 1], stored or self._dummy) or stored is None:
            return None
        with closing(self._connect()) as db, db:
            # Konto mogło zostać zablokowane albo zresetowane w czasie sprawdzania hasła.
            same = db.execute("SELECT 1 FROM users WHERE login=? AND active=1 AND password=?",
                              (login, stored)).fetchone()
            if same is None:
                return None
            token = self._start(db, login)
        self._succeeded(login, address)
        return token

    def set_password(self, code: str, password: str) -> str:
        """Ustawia hasło jednorazowym kodem; zwraca identyfikator nowej sesji."""
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT login FROM users WHERE code=? AND code_expires>? AND active=1",
                (_digest(code), time.time()),
            ).fetchone()
        if row is None:
            raise AccountError("Kod jest nieważny albo został już użyty. Poproś administratora o nowy.")
        self._check_new(password, row[0])
        hashed = self._hash_password(password)
        with closing(self._connect()) as db, db:
            changed = db.execute(
                "UPDATE users SET password=?, code=NULL, code_expires=NULL WHERE login=? AND code=? AND active=1",
                (hashed, row[0], _digest(code)),
            ).rowcount
            if not changed:
                raise AccountError("Kod został już użyty. Poproś administratora o nowy.")
            db.execute("DELETE FROM sessions WHERE login=?", (row[0],))
            return self._start(db, row[0])

    def user(self, token: str | None) -> User | None:
        """Użytkownik sesji; uprawnienia są czytane za każdym razem, więc odebranie działa od razu."""
        if not token:
            return None
        key, now = _digest(token), time.time()
        with closing(self._connect()) as db, db:
            row = db.execute(
                "SELECT u.login,u.name,u.admin,s.seen FROM sessions s JOIN users u USING(login) "
                "WHERE s.token=? AND s.seen>? AND s.created>? AND u.active=1",
                (key, now - SESSION_IDLE_S, now - SESSION_MAX_S),
            ).fetchone()
            if row is None:
                return None
            if row[3] < now - SESSION_TOUCH_S:
                db.execute("UPDATE sessions SET seen=? WHERE token=?", (now, key))
            areas = frozenset(a for (a,) in db.execute("SELECT area FROM grants WHERE login=?", (row[0],)))
        return User(row[0], row[1], bool(row[2]), areas)

    def log_out(self, token: str | None) -> None:
        if token:
            with closing(self._connect()) as db, db:
                db.execute("DELETE FROM sessions WHERE token=?", (_digest(token),))
