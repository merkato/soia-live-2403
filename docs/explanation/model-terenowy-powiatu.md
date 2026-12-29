# Model terenowy powiatu

Model krajowy V10 liczy pole swobodne i odejmuje karę zależną tylko od komórki,
w której stoi odbiorca. Model powiatowy śledzi całą drogę dźwięku nad terenem.

## Wzór

Struktura odpowiada ISO 9613-2 dla jednego pasma zastępczego 500 Hz:

```text
L = SPL30 - 20 log10(d / 30) - A_atm - max(A_gr, D_z) - min(A_fol + A_hous, 15 dB)
```

| Składnik | Znaczenie | Wartość |
|---|---|---|
| `SPL30` | profil mocy, jak w V10 | 103 / 109 / 112 / 115 dB(A) |
| `d` | odległość w przestrzeni, z różnicą wysokości | min. 30 m |
| `A_atm` | pochłanianie w powietrzu | 1,9 dB/km (10°C, 70%) |
| `A_gr` | wpływ gruntu, zależny od średniej wysokości toru | 0–4,8 dB |
| `D_z` | dyfrakcja na grzbietach (górna otoczka profilu) | do 20 dB, przy kilku krawędziach do 25 dB |
| `A_fol` | las przy syrenie i przy odbiorcy | 0,05 dB/m, do 10 dB |
| `A_hous` | zabudowa w ostatnich 500 m | do 10 dB |

Syrena jest na wysokości montażu, odbiorca 1,5 m nad ziemią. Profil próbkowany
jest co 10 m, wynik ma siatkę 25 m. O zasięgu w komórce decyduje najgłośniejsza
syrena po uwzględnieniu tłumienia; poziomów się nie sumuje. Uwzględniane są
syreny do 10 km poza granicą powiatu.

## Różnice wobec V10

- rzeźba terenu, wysokość montażu i powietrze wpływają na wynik;
- las tłumi tylko jako zwarty kompleks (co najmniej 75% drzew w oknie 90 m);
- nie ma stałej kary 10 dB za budynek w komórce, zastępuje ją gęstość zabudowy;
- syrena dominująca jest wybierana po tłumieniu, a nie przed nim.

Wyników obu modeli nie należy mieszać w jednym zestawieniu.

## Wrażliwość wyniku (powiat 2403, Copernicus DEM)

Udział ludności w zasięgu co najmniej 65 dB(A), po zmianie jednego założenia:

| Wariant | Udział |
|---|---:|
| pełny model | 76,9% |
| bez pochłaniania w powietrzu | 88,7% |
| bez lasu i zabudowy | 89,5% |
| teren płaski | 76,4% |
| model V10 na tych samych danych o ludności | 66,0% |

Na poziomie powiatu wpływ rzeźby się znosi: dolina tłumi, a tor biegnący wysoko
nad ziemią traci mniej na gruncie. Lokalnie różnica jest wyraźna, np. w Wiśle
59% z terenem i 64% bez niego. Wartość bezwzględna zależy najmocniej od
pochłaniania w powietrzu oraz tłumienia lasu i zabudowy, dlatego model wymaga
kalibracji pomiarami przy kilku syrenach. Do porównywania wariantów nadaje się lepiej
niż do deklarowania pokrycia.

## Ograniczenia

- brak wiatru, inwersji, odbić i charakterystyki kierunkowej syren;
- jedno pasmo zamiast widma konkretnej syreny;
- wysokość propozycji V13 przyjęto jako 12 m, bo źródło jej nie podaje;
- ISO 9613-2 podaje dokładność do 1 km; dalej wynik jest ekstrapolacją;
- model planistyczny nie zastępuje pomiaru w terenie.
