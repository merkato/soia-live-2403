# Wdrożenie na OVH: syreny.giswgorach.pl

Serwer, Docker i Caddy są już przygotowane w projekcie Sophia. Aplikacja dołącza do jego
sieci `edge` i nie otwiera własnego portu. Obraz i paczki powstają na własnym komputerze
(patrz [Kilka powiatów](kilka-powiatow.md)). Polecenia uruchamiaj w Git Bash, w katalogu repozytorium.

DNS: rekord A `syreny` wskazuje adres serwera, bez rekordu AAAA.

## Pierwszy raz

Sprawdź miejsce (obraz zajmuje ok. 3 GB, a w czasie wczytywania więcej) i wolną pamięć (limit aplikacji to 2 GB):

```bash
ssh sophia 'free -h; df -h /; docker stats --no-stream; ls /opt'
```

Wyślij pliki i obraz (ok. 0,7 GB):

```bash
ssh sophia 'mkdir -p /opt/syreny/paczki'
scp deploy/syreny.yml sophia:/opt/syreny/docker-compose.yml
scp deploy/syreny.caddy sophia:/opt/syreny/
scp dist/*.zip sophia:/opt/syreny/paczki/
docker save soia-wiele:1 | gzip -1 | ssh sophia 'gunzip | docker load'
```

Wgraj paczki i uruchom aplikację (na serwerze, w `/opt/syreny`):

```bash
for p in paczki/*.zip; do docker compose run --rm syreny install /$p --areas /areas; done
docker compose up -d
docker compose ps                       # po chwili: healthy
```

Dodaj adres (na serwerze, w `/opt/sophia`):

```bash
cp /opt/syreny/syreny.caddy proxy/sites/
docker compose exec proxy caddy validate --config /etc/caddy/Caddyfile \
  && docker compose exec proxy caddy reload --config /etc/caddy/Caddyfile
```

`validate` jest ważne: błąd w tym pliku zatrzymałby przy restarcie także Sophię i Karolinę.
Gdy się nie powiedzie, usuń `proxy/sites/syreny.caddy`.

Konto administratora (na serwerze, w `/opt/syreny`); link przekaż bezpiecznym kanałem:

```bash
docker compose run --rm syreny user add LOGIN --name "Imię Nazwisko" --admin --state /state --url https://syreny.giswgorach.pl
```

## Aktualizacja

Nowe dane: wyślij paczkę do `/opt/syreny/paczki` i uruchom `install`, bez restartu.

Nowy kod: zachowaj poprzedni obraz (`docker tag soia-wiele:1 soia-wiele:poprzedni` na serwerze),
wyślij nowy przez `docker save` jak wyżej i uruchom `docker compose up -d`. Konta, analizy
i wgrane obszary są w wolumenach i zostają.

## Kopia zapasowa

Konta i zapisane analizy są w wolumenie `syreny_state`:

```bash
docker compose exec -T syreny python -c "
import sqlite3
for n in ('accounts', 'scenarios'):
    sqlite3.connect(f'/state/{n}.sqlite').execute(f\"VACUUM INTO '/state/kopia-{n}.sqlite'\")"
docker compose cp syreny:/state/kopia-accounts.sqlite . && docker compose cp syreny:/state/kopia-scenarios.sqlite .
docker compose exec -T syreny sh -c 'rm /state/kopia-*.sqlite'
```

Nie używaj `docker compose down -v`: usuwa konta i analizy.

## Wycofanie

Usuń `/opt/sophia/proxy/sites/syreny.caddy`, przeładuj Caddy jak wyżej i uruchom `docker compose down` w `/opt/syreny`.
