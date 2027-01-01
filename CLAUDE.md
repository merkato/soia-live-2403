# Kontekst dla sesji Claude

Interaktywny model zasięgu syren dla powiatu cieszyńskiego (2403), w `src/soia/live`.
Reszta repozytorium to krajowa analiza KG PSP (`upstream`: KGPSP/soia-analiza-zasiegu).

- Uruchomienie na Windows: `powershell -ExecutionPolicy Bypass -File .\uruchom.ps1`
- Instrukcja: `docs/how-to/model-interaktywny-powiatu.md`
- Metoda i jej ograniczenia: `docs/explanation/model-terenowy-powiatu.md`
- Testy: `uv sync --extra dev --extra live`, potem `uv run pytest` i `uv run ruff check src tests tools`

## Stan i następne kroki

1. Teren w `data/live/2403` pochodzi z NMT GUGiK (podmiana 2026-12-29, powiat pokryty
   w 100%); poza Polską został Copernicus 30 m. Usługa WCS bywa niedostępna, a przy kaflach
   10 km po cichu zwraca zera w części obszaru, dlatego kafel ma 4 km.
   Wariant z uzupełnianiem braków z warstwy EVRF2007 jest w historii (`1216d0c`), nieużywany.
2. Las i zabudowa w powiecie pochodzą z BDOT10k (`soia live cover`, podmiana 2026-12-29);
   w 10-kilometrowym buforze zostały WorldCover i OSM. Pokrycie wzrosło przez to z 77,0%
   do 83,3%. Liczba kondygnacji z BDOT10k nie jest używana, dachy mają stałe 8 m.
3. Model wymaga kalibracji pomiarami przy kilku syrenach, najpierw wśród zieleni przydomowej.
   Pomiary wpisuje się w aplikacji (`measurements.py`); dopasowania parametrów do nich jeszcze nie ma.
4. Syrena `SOiA-20260416-83861` ma w ewidencji gminę Słomniki, a współrzędne w powiecie
   cieszyńskim. Do wyjaśnienia z właścicielem danych; nie usuwać samodzielnie.
5. `soia live models` dodaje V10 z BDOT10k, metodę V13 i dobór miejsc dla wszystkich
   mieszkańców (`national.py`, `placement.py`). Po `prepare` uruchom `terrain`, `cover`, `models`, `noise`.
   Trwałe poprawki ewidencji: `data/corrections/live/*.csv` (format nakładki krajowej), nakładane przez
   `prepare` i `soia live sirens`; plików wydania z Zenodo nie zmieniaj. Plik Jeleniej Góry powstał z
   inwentaryzacji KM PSP z 10.2026 i odpowiedzi KM PSP z 31.12.2026: moc silnika syren analogowych jest przeliczona na profil jak w V9.
   Hałas tła + 15 dB i głos z syren cyfrowych: `noise.py`; poziomy tła to założenia, nie pomiar.
6. Obszar KM PSP Jelenia Góra (0261 i 0206) ma od 2026-12-29 osobne repozytorium
   `merkato/soia-live-jelenia-gora`, z danymi i portem 8001. Kod w `src/soia/live` jest wspólny,
   więc poprawki przenoś do obu repozytoriów. Tamta wersja jest dla jednej osoby: ma inne domyślne
   ścieżki, skrócony `areas.py` i nie ma kont, logowania, panelu ani paczek (stan przeniesiony: `e1d8a51`).
   Kilka powiatów w jednym zestawie: `prepare --teryt 0261 0206 --name ...`.
7. Wdrożenie na OVH: `deploy/compose.yml` (Caddy, HTTPS, hasło).
8. Wiele obszarów w jednej aplikacji z logowaniem: `deploy/wiele.yml` (port 8002), `areas.py`
   (paczki, wczytywanie na żądanie), `accounts.py` (konta), instrukcja `docs/how-to/kilka-powiatow.md`.
   Nowe ścieżki z danymi dodawaj tylko do routera `api` w `app.py`, bo tam jest reguła dostępu.
   Nazwy rodzajów syren są w danych (`siren_kinds` w `meta.json`), nie w kodzie.
   Paczki z 2026-12-31: 0206-0261, 0207, 2403, 2469 i 2604-2661 (powiat kielecki z Kielcami), z 2027-01-01: 0201 i 0208; poza 2403 dane są tylko w paczkach.
   Serwer `syreny.giswgorach.pl`: `deploy/syreny.yml`, `deploy/syreny.caddy`, instrukcja
   `docs/how-to/wdrozenie-syreny.md`. Panel administratora: `/administracja`, ścieżki tylko w routerze `panel`
   (`/api/admin`), bo tam jest reguła roli.
