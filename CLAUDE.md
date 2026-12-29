# Kontekst dla sesji Claude

Interaktywny model zasięgu syren dla powiatu cieszyńskiego (2403), w `src/soia/live`.
Reszta repozytorium to krajowa analiza KG PSP (`upstream`: KGPSP/soia-analiza-zasiegu).

- Uruchomienie na Windows: `powershell -ExecutionPolicy Bypass -File .\uruchom.ps1`
- Instrukcja: `docs/how-to/model-interaktywny-powiatu.md`
- Metoda i jej ograniczenia: `docs/explanation/model-terenowy-powiatu.md`
- Testy: `uv sync --extra dev --extra live`, potem `uv run pytest` i `uv run ruff check src tests tools`

## Stan i następne kroki

1. Teren w `data/live/2403` pochodzi z Copernicus 30 m. `soia live terrain` podmienia go
   na NMT GUGiK. Na komputerze użytkownika `soia live check` (wycinek 2 km) przeszło,
   a fragmenty 10 km przychodziły dopiero po ponawianiu (serwer bywa przeciążony). Warstwa
   KRON86 dała tylko 75,3% powiatu, dlatego braki uzupełnia warstwa EVRF2007.
   Ta poprawka nie była jeszcze sprawdzona na żywej usłudze.
   Po podmianie zatwierdź `data/live/2403`.
2. BDOT10k nie jest podłączony. `check` pokazuje tylko, czy paczka powiatu jest dostępna.
   Las i zabudowę należy z niej wziąć po obejrzeniu prawdziwego pliku.
3. Model wymaga kalibracji pomiarami przy kilku syrenach.
4. Syrena `SOiA-20260416-83861` ma w ewidencji gminę Słomniki, a współrzędne w powiecie
   cieszyńskim. Do wyjaśnienia z właścicielem danych; nie usuwać samodzielnie.
5. Wdrożenie na OVH: `deploy/compose.yml` (Caddy, HTTPS, hasło).
