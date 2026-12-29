# Interaktywny model powiatu (SOIA live)

Aplikacja WWW dla jednego powiatu, domyślnie cieszyńskiego (`2403`). Pozwala
wyłączać i zmieniać istniejące syreny, dodawać nowe oraz włączać propozycje
z analizy V13. Po każdej zmianie mapa i liczba mieszkańców przeliczają się od razu.

## Uruchomienie lokalne

```bash
uv sync --extra live
```

```bash
uv run soia live prepare --teryt 2403
```

```bash
uv run soia live serve
```

Interfejs działa pod adresem `http://127.0.0.1:8000`. Pierwsze `prepare` pobiera
ok. 2 GB i zajmuje ok. 5 GB w `data/cache/live`; po zakończeniu ten katalog można usunąć.

## Źródło wysokości terenu

`--terrain auto` próbuje pobrać NMT GUGiK, a gdy usługa nie odpowiada, używa
Copernicus DEM GLO-30. Użyte źródło jest widoczne w wyniku polecenia i pod
tytułem aplikacji. `--terrain gugik` kończy pracę błędem zamiast użyć zamiennika.

Copernicus DEM opisuje powierzchnię razem z częścią koron drzew i budynków,
więc może zawyżać przeszkody. Do decyzji lokalizacyjnych należy używać NMT.

## Wdrożenie na serwerze (np. OVH)

Wymagania: Docker z Compose, ok. 4 GB RAM, 15 GB wolnego dysku na czas
przygotowania danych, rekord DNS `A` subdomeny wskazujący serwer oraz otwarte
porty 80 i 443. Certyfikat HTTPS uzyskuje i odnawia Caddy.

```bash
cd deploy && cp .env.example .env
```

```bash
docker run --rm -it caddy:2.10-alpine caddy hash-password
```

Wpisz domenę, użytkownika i hash (w apostrofach) do `deploy/.env`, a potem:

```bash
docker compose build app
```

```bash
docker compose run --rm prepare
```

```bash
docker compose up -d
```

Cała aplikacja jest za hasłem. Zapisane scenariusze są w wolumenie `state`;
kto ma hasło i link, może otworzyć scenariusz. Działa jeden proces aplikacji,
bo wyniki scenariuszy są trzymane w jego pamięci.

## Wymiana z raportem JST

Eksport CSV ma format z `docs/reference/inventory-updates.schema.json`, więc plik
można podać do `soia analyze --inventory-updates`. Import przyjmuje ten sam format.

Metodę obliczeń opisuje [model terenowy powiatu](../explanation/model-terenowy-powiatu.md).
