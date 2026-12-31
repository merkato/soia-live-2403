# Interaktywny model powiatu (SOIA live)

Aplikacja WWW dla powiatu lub kilku sąsiednich powiatów, domyślnie cieszyńskiego (`2403`). Pozwala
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

## Podmiana lasu i zabudowy na BDOT10k

Zestaw `2403` w repozytorium ma już las i budynki z BDOT10k. Po ponownym `soia live prepare`
podmień je jeszcze raz (ok. 100 MB pobierania, serwer bywa wolny):

```bash
docker compose -f deploy/local.yml run --rm app cover
```

Podmiana obejmuje tylko powiat, bo paczka GUGiK kończy się na jego granicy. W buforze
zostają WorldCover i OpenStreetMap. Paczka zostaje w `data/cache/live/bdot10k`; aby pobrać
nowszą, usuń ją i uruchom polecenie ponownie. Aplikacja wczytuje dane przy starcie.

## Panel boczny

Kliknij nagłówek grupy, np. „Nowa syrena”, aby ją zwinąć lub rozwinąć. „Zwiń wszystkie” zostawia
same nagłówki i główny wynik. Przeglądarka pamięta układ na danym komputerze.

## Propozycje nowych miejsc i V10 z BDOT10k

Zestaw `2403` ma już potrzebne dane. Po ponownym `soia live prepare` dodaj je poleceniem
(z wydania krajowego pobiera tylko raster stref powodziowych i listę budynków, do 25 MB):

```bash
docker compose -f deploy/local.yml run --rm app models
```

W sekcji „Propozycje miejsc” są cztery sposoby wyboru:

- **Analiza krajowa V13, opublikowana**: kandydaci z wydania 2026.05, bez zmian;
- **Metoda V13 na danych BDOT10k**: ta sama metoda dla bieżącego scenariusza. Szuka tylko
  w strefach powodziowych, a liczba osób to ludność luki, nie policzony zasięg;
- **Dla wszystkich mieszkańców**: miejsca, które w modelu terenowym obejmą najwięcej osób
  spoza zasięgu, dla wybranej mocy i liczby syren. Pierwsze liczenie dla danej mocy trwa
  do minuty, następne ułamek sekundy;
- **Rozmieść określoną liczbę syren**: wskaż gminę, powiat albo cały obszar i podaj, ile syren
  jakiej mocy jest do zamontowania. Zamiast liczby można wpisać budżet; program przeliczy go na
  syreny 600 W po 40 000 zł. Wynik podaje zasięg wskazanego terenu przed zmianą i po niej.

W dwóch ostatnich trybach można dołączyć hotele, pensjonaty, internaty i inne obiekty zamieszkania
zbiorowego (ZL V). Zwykle są prywatne, więc montaż wymaga zgody właściciela.

Dodaną lub proponowaną syrenę można na chwilę **wyłączyć** i włączyć ponownie: w okienku na mapie albo
na liście „Zmiany”. Zostaje w zapisanej analizie, ale nie wpływa na wyniki, raport ani koszty. Eksport CSV
pomija takie syreny.

Trzy przeliczane tryby uwzględniają zmiany w scenariuszu. Warstwa „V10 z BDOT10k” pokazuje
model krajowy z karami według BDOT10k i też reaguje na zmiany.

## Hałas tła i komunikaty głosowe

Pod głównym wynikiem są trzy dodatkowe: ilu mieszkańców słyszy sygnał ponad hałasem tła, ilu ma
w zasięgu głos z syren cyfrowych i ilu słyszy ten głos ponad tłem. Te same kryteria można wybrać
w polu „Ludność w zasięgu”, wtedy dotyczy ich też tabela gmin. Na mapie służą do tego warstwy
„Ponad tłem” i „Głos”.

Poziomy tła zmienia się w „Zakładany hałas tła” (całe dB, od 40 do 80). Własne poziomy zapisują
się razem z analizą i trafiają do raportu. Eksport CSV ich nie obejmuje.

Zestaw `2403` ma już potrzebne dane. Po ponownym `soia live prepare` dodaj je poleceniem:

```bash
docker compose -f deploy/local.yml run --rm app noise
```

## Pomiary w terenie

Sekcja „Pomiary” porównuje zmierzoną głośność syren z modelem. Punkt wskazuje się na mapie albo
przyciskiem **Użyj mojego położenia** (w telefonie działa tylko pod adresem z HTTPS).

Przy pomiarze:

- mikrofon ustaw 1,5 m nad ziemią i odczytaj poziom równoważny LAeq w dB(A) w czasie emisji, np. przez 30 s;
- hałas tła zmierz w tym samym miejscu tuż przed uruchomieniem syreny. Program odejmie go od
  wyniku, a gdy różnica jest mniejsza niż 3 dB, pominie pomiar w porównaniu;
- wskaż syrenę, która działała, albo „wszystkie naraz” przy próbie ogólnej;
- dla jednej syreny wybierz miejsca w odległości 25, 50, 75 i 100% jej zasięgu, w różnych kierunkach.
  Zapisz też wiatr, temperaturę i wilgotność (zalecenia CNBOP-PIB z 2026 r.).

**Pomiar − model** ze znakiem minus oznacza, że model zawyża. Liczba na znaczniku to różnica w dB:
czerwona, gdy model zawyża o ponad 3 dB, niebieska, gdy zaniża. Porównanie zawsze używa syren
z ewidencji, więc zmiany w scenariuszu go nie zmieniają. Pomiary nie korygują modelu samoczynnie.

Pomiary widzą wszyscy użytkownicy obszaru, a zmienić lub usunąć może je autor albo administrator.
Leżą w tej samej bazie co analizy. **Import CSV** czyta plik o takich kolumnach jak eksport; wymagane są
`siren` (`*` to wszystkie syreny), `measured_at` (`2027-01-15T12:00`), `lat`, `lon` i `level_db`.
Pomiary już zapisane są przy imporcie pomijane.

## Zapisywanie analiz

Sekcja „Zapisane analizy” przechowuje dodane, wyłączone i zmienione syreny pod własną nazwą.

- **Zapisz** nadpisuje otwartą analizę, a przy nowej pyta o nazwę. **Zapisz jako nową** tworzy
  osobny wariant, a **Nowa analiza** wraca do stanu z ewidencji.
- Kliknięcie nazwy na liście otwiera analizę. **Kopiuj link** daje jej stały adres.
- Zapis jest w wolumenie Dockera `state`. Przeżywa restart i przebudowę kontenera oraz
  aktualizację kodu. Usuwa go `docker compose down -v`, usunięcie wolumenu lub reset Docker Desktop,
  dlatego ważne analizy zachowaj też jako plik przyciskiem **Eksport CSV**.
- Niezapisana praca zostaje w przeglądarce, także po jej zamknięciu, ale tylko na tym komputerze
  i pod tym samym adresem.
- Zapis nie obejmuje wyników, tylko zmiany. Po aktualizacji danych lub modelu zasięg liczy się
  od nowa i może się różnić. Zmiany dotyczące syren, których nie ma już w ewidencji, są pomijane
  z komunikatem.
- Nie zapisują się: wybrana warstwa, próg, położenie mapy ani propozycje niewłączone do scenariusza.

## Raport PDF

Przycisk **Pobierz raport PDF** tworzy raport z bieżącego scenariusza, także niezapisanego:

- pokrycie według modelu terenowego, V10 krajowego i V10 z BDOT10k, dla obszaru i gmin;
- warianty rozbudowy: scenariusz z propozycjami V13 (opublikowanymi i policzonymi na BDOT10k)
  oraz z doborem dla wszystkich mieszkańców;
- słyszalność ponad hałasem tła i zasięg głosu z syren cyfrowych, z mapami i przyjętymi poziomami;
- pomiary w terenie, jeśli są: średnią różnicę, wykres, tabelę i mapę punktów;
- mapę pokrycia, mapę zmian, mapy V10 i mapę skutków każdej listy propozycji;
- liczbę syren i sposób montażu w gminach (na budynku lub poza nim, oszacowane z BDOT10k);
- szacunkowe koszty scenariusza i wariantów, także według gmin;
- krzywe Pareto: koszt narastająco i liczba mieszkańców. Dla nowych syren trzy listy (dobór i obie V13),
  z efektem według modelu terenowego i według V10; osobno osprzęt GSM;
- listę zmian, syren w obszarze, ograniczenia i źródła.

Koszty używają stawek z „Analizy kierunkowej SOiA” KG PSP: 40 000 zł za nową syrenę i 5 000 zł
za integrację syreny bez GSM (stałe `NEW_SIREN_PLN` i `GSM_PLN` w `report.py`). Wymiana na
większą moc jest liczona jak nowa syrena, co jest założeniem tego projektu.

Próg pochodzi z góry panelu, a liczba, moc, maszty i obiekty ZL z sekcji „Propozycje miejsc” (na początku
5 miejsc po 900 W). Pierwszy raport trwa do minuty, bo liczy dobór miejsc. Mapy mają jako tło
cieniowany teren z danych aplikacji, więc raport nie wymaga internetu.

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

Cała aplikacja jest za hasłem. Zapisane analizy są w wolumenie `state` i są wspólne:
kto ma hasło, widzi je wszystkie, może je nadpisać i usunąć. Działa jeden proces aplikacji,
bo wyniki scenariuszy są trzymane w jego pamięci.

## Inny powiat, kilka powiatów albo nowe wydanie danych

`soia live prepare --teryt KOD` buduje zestaw od zera. Pobiera ok. 2 GB
i potrzebuje ok. 5 GB w `data/cache/live`. Wymaga instalacji
`uv sync --extra live`.

Sąsiednie powiaty można połączyć w jeden zestaw, np. miasto i otaczający je powiat:

```bash
soia live prepare --teryt 0261 0206 --name "KM PSP Jelenia Góra"
```

Zestaw trafia do `data/live/0206-0261`. Pozostałe polecenia wskazują go opcją `--data`:

```bash
soia live terrain --data data/live/0206-0261
```

```bash
soia live cover --data data/live/0206-0261
```

```bash
soia live models --data data/live/0206-0261
soia live noise --data data/live/0206-0261
```

```bash
soia live serve --data data/live/0206-0261
```

Syreny, luki i propozycje są wtedy liczone wspólnie, bez podziału na granicy powiatów.
Tabela gmin pokazuje dodatkowo sumę każdego powiatu ziemskiego. Pokrycie terenu i zgodność
zabudowy z BDOT10k są sprawdzane osobno dla każdego powiatu. Powiaty oddalone od siebie
o więcej niż 20 km wymagają osobnych zestawów.

Kilka osobnych zestawów w jednej aplikacji, z kontami i przypisanymi obszarami, opisuje
[osobna instrukcja](kilka-powiatow.md).

## Wymiana z raportem JST

Eksport CSV ma format z `docs/reference/inventory-updates.schema.json`, więc plik
można podać do `soia analyze --inventory-updates`. Import przyjmuje ten sam format.

Metodę obliczeń opisuje [model terenowy powiatu](../explanation/model-terenowy-powiatu.md).
