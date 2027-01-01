# Kilka powiatów w jednej aplikacji

Jedna aplikacja może obsługiwać wiele obszarów (powiat albo kilka sąsiednich powiatów).
Użytkownik loguje się i otwiera tylko obszary, które przypisał mu administrator. Dane
buduje się na własnym komputerze i przenosi jako jedną paczkę na obszar.

Konfiguracja `deploy/wiele.yml` działa lokalnie, pod adresem `http://localhost:8002`.
Serwer z HTTPS opisuje [wdrożenie na OVH](wdrozenie-syreny.md).

Adres obszaru to jego kod TERYT, np. `/2403/`. Kilka powiatów w jednym zestawie ma kody
połączone kreską, np. `/0206-0261/`.

## Paczka

Przygotuj zestaw danych tak jak w [instrukcji modelu](model-interaktywny-powiatu.md)
(`prepare`, `terrain`, `cover`, `models`, `noise`), a potem zbuduj obraz:

```bash
docker compose -f deploy/wiele.yml build
```

Trwałe poprawki ewidencji (nowe, zmodernizowane i usunięte syreny) są w `data/corrections/live`,
po jednym pliku CSV na jednostkę. `prepare` nakłada je sam, a na gotowy zestaw nakłada je `sirens`:

```bash
docker run --rm -u 0 -v ./data:/work/data -w /work soia-wiele:1 sirens --data data/live/0206-0261
```

Pliki mają kolumny `operation` (`add`, `update`, `disable`), `nr_ref`, `teryt_gmi`, `gmina`, `lat`, `lon`,
`rodzaj_syreny`, `moc_w`, `wysokosc_nad_terenem_m`, `wlasciciel`, `gsm_flag` i `reason`. Przy `update` puste pole
oznacza brak zmiany. Moc syren analogowych podawaj jako równoważny profil: silnik poniżej ok. 3 kW to 300 W,
od ok. 3 kW 900 W, od 4,5 kW 1200 W. Dane wydania z Zenodo pozostają bez zmian.

Spakuj zestaw (plik trafi do `dist`, ok. 30 MB):

```bash
docker run --rm -u 0 -v ./data/live/2403:/dane:ro -v ./dist:/dist soia-wiele:1 pack --data /dane --output /dist
```

Opcja `--siren-kinds analogowa=mechaniczna cyfrowa=elektroniczna` dodaje do paczki własne
nazwy rodzajów syren, pokazywane na mapie i w raporcie. Bez niej zostają nazwy z ewidencji.

Wgraj paczkę z katalogu `dist`:

```bash
docker compose -f deploy/wiele.yml run --rm app install /paczki/NAZWA.zip --areas /areas
```

Przed podmianą sprawdzane są lista plików, sumy kontrolne, rozmiary rastrów i kod obszaru.
Uszkodzona paczka niczego nie zmienia. Działająca aplikacja sama wczyta nową wersję przy
następnym pytaniu o obszar. Zostają dwie ostatnie wersje, więc można wrócić do poprzedniej:

```bash
docker compose -f deploy/wiele.yml run --rm app rollback 2403 --areas /areas
```

Sumy kontrolne wykrywają uszkodzenie, ale nie potwierdzają autora. Wgrywaj tylko własne paczki.

## Konta

```bash
docker compose -f deploy/wiele.yml up -d
```

Konto administratora ma dostęp do wszystkich obszarów:

```bash
docker compose -f deploy/wiele.yml run --rm app user add LOGIN --name "Imię Nazwisko" --admin --state /state --url http://localhost:8002
```

Pierwsze konto administratora trzeba założyć tym poleceniem. Kolejne wygodniej tworzyć w panelu.

### Panel administratora

Po zalogowaniu administrator ma obok swojej nazwy link „Konta” (adres `/administracja`). Może tam:

- utworzyć konto, wybrać jego obszary i skopiować jednorazowy link do ustawienia hasła;
- zmienić nazwę, przypisane obszary i rolę administratora;
- utworzyć nowy link do hasła (stare hasło i otwarte sesje przestają działać);
- zablokować i odblokować konto.

Zmiany obowiązują od razu. Link do hasła widać tylko raz, a panel go nie wysyła: trzeba go przekazać
samemu. Administrator nie może odebrać uprawnień ani zablokować własnego konta. Nowe obszary pojawiają
się w panelu po wgraniu paczki poleceniem `install`. Zmiany w kontach serwer zapisuje w dzienniku.

### Polecenia

To samo można zrobić na serwerze. Zwykłe konto ma tylko przypisane obszary:

```bash
docker compose -f deploy/wiele.yml run --rm app user add LOGIN --name "Imię Nazwisko" --area 2403 --state /state --url http://localhost:8002
```

Polecenie pokazuje jednorazowy link, ważny 7 dni. Użytkownik sam ustawia w nim hasło (co
najmniej 12 znaków), więc administrator go nie zna. Link przekaż bezpiecznym kanałem: kto go
otworzy pierwszy, ten ustawi hasło.

| Polecenie `user …` | Skutek |
|---|---|
| `grant LOGIN --area 0206-0261` | przypisuje obszar |
| `revoke LOGIN --area 0206-0261` | odbiera obszar, od razu |
| `reset LOGIN` | unieważnia hasło i sesje, pokazuje nowy link |
| `disable LOGIN`, `enable LOGIN` | blokuje i odblokowuje konto |
| `list` | pokazuje konta i ich obszary |

Każde z nich wymaga `--state /state`.

## Zasady dostępu

- Uprawnienia sprawdza serwer przy każdym pytaniu. Cudzy obszar wygląda jak nieistniejący.
- Zapisane analizy widzą wszyscy z danego obszaru. Zmienić i usunąć może je autor lub
  administrator, a pozostali mogą zapisać własną kopię.
- Sesja wygasa po 12 godzinach bez użycia i najpóźniej po 7 dniach. Niezapisane zmiany
  zostają w przeglądarce, osobno dla każdego użytkownika i obszaru.
- Po 10 nieudanych logowaniach na konto z jednego adresu trzeba odczekać 15 minut.
- W bazie są tylko skróty haseł, kodów i sesji.

## Pamięć

Aplikacja z biblioteką zajmuje ok. 0,2 GB, a każdy wczytany obszar kolejne ok. 0,3 GB i więcej
po raportach oraz doborze miejsc. Dwa obszary pod obciążeniem zajęły 1,3 GB,
a siedem (w tym powiat kielecki z Kielcami, ok. 0,7 GB) ok. 2,9 GB w szczycie. W pamięci zostają
cztery ostatnio używane (`serve --max-loaded`), a pierwsze wczytanie obszaru trwa
od kilkunastu sekund do minuty. Po starcie serwer wczytuje obszary sam, w tle.

## Kopia zapasowa

Konta i analizy są w wolumenie `state`, w plikach `accounts.sqlite` i `scenarios.sqlite`.
Usuwa je `docker compose down -v`. Paczki w `dist` nie zawierają ani kont, ani analiz.
