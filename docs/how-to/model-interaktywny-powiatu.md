# Interaktywny model powiatu (SOIA live)

Aplikacja WWW dla jednego powiatu, domyślnie cieszyńskiego (`2403`). Pozwala
wyłączać i zmieniać istniejące syreny, dodawać nowe oraz włączać propozycje
z analizy V13. Po każdej zmianie mapa i liczba mieszkańców przeliczają się od razu.

Gotowe dane powiatu są w repozytorium, w `data/live/2403` (ok. 31 MB).

## Uruchomienie na własnym komputerze

Wymagany jest Docker z Compose i ok. 8 GB wolnego dysku (obraz, warstwy
budowania i pobrany model terenu). Docker Desktop domyślnie trzyma obrazy na dysku C;
miejsce zmienia się w Settings, Resources, Disk image location.

W Windows jeden skrypt buduje obraz, próbuje podmienić teren na NMT GUGiK
i otwiera aplikację w przeglądarce:

```powershell
powershell -ExecutionPolicy Bypass -File .\uruchom.ps1
```

To samo krok po kroku, w katalogu repozytorium:

```bash
docker compose -f deploy/local.yml build
```

```bash
docker compose -f deploy/local.yml up
```

Interfejs działa pod adresem `http://localhost:8000` i nie jest widoczny z sieci.

## Podmiana terenu na NMT GUGiK

Początkowy zestaw używa Copernicus DEM GLO-30, który opisuje powierzchnię razem
z częścią koron drzew i budynków. Do decyzji lokalizacyjnych należy użyć NMT.
Źródło jest zawsze widoczne pod tytułem aplikacji.

Najpierw próba na wycinku 2 km. Niczego nie zmienia w danych:

```bash
docker compose -f deploy/local.yml run --rm app check
```

Prawidłowy wynik ma `"nmt": "ok"`, pokrycie bliskie 100% i różnicę wysokości
rzędu kilku metrów. Wtedy pełna podmiana (ok. 150 MB pobierania):

```bash
docker compose -f deploy/local.yml run --rm app terrain
```

Przy niepełnym pokryciu powiatu lub błędzie usługi dane pozostają bez zmian.
Przerwane pobieranie wznawia się od brakujących kafli. Wynik zatwierdź w Git:

```bash
git add data/live/2403 && git commit -m "Teren 2403: NMT GUGiK"
```

## Wdrożenie na serwerze (np. OVH)

Wymagania: Docker z Compose, 2 GB RAM, 10 GB wolnego dysku, rekord DNS `A`
subdomeny wskazujący serwer oraz otwarte porty 80 i 443. Certyfikat HTTPS
uzyskuje i odnawia Caddy. Dane powiatu są wbudowane w obraz.

```bash
cd deploy && cp .env.example .env
```

```bash
docker run --rm -it caddy:2.10-alpine caddy hash-password
```

Wpisz domenę, użytkownika i hash (w apostrofach) do `deploy/.env`, a potem:

```bash
docker compose up -d --build
```

Cała aplikacja jest za hasłem. Zapisane scenariusze są w wolumenie `state`;
kto ma hasło i link, może otworzyć scenariusz. Działa jeden proces aplikacji,
bo wyniki scenariuszy są trzymane w jego pamięci.

## Inny powiat albo nowe wydanie danych

`soia live prepare --teryt KOD` buduje zestaw od zera. Pobiera ok. 2 GB
i potrzebuje ok. 5 GB w `data/cache/live`. Wymaga instalacji
`uv sync --extra live`.

## Wymiana z raportem JST

Eksport CSV ma format z `docs/reference/inventory-updates.schema.json`, więc plik
można podać do `soia analyze --inventory-updates`. Import przyjmuje ten sam format.

Metodę obliczeń opisuje [model terenowy powiatu](../explanation/model-terenowy-powiatu.md).
