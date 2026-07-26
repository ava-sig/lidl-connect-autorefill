# Lidl Connect automatic 1 GB refill

[English](#english) · [Deutsch](#deutsch)

<a id="english"></a>

## English

An unofficial, lightweight Docker service for the German Lidl Connect
**Unlimited on Demand L** tariff. It monitors the refillable data bucket and
automatically requests another included 1 GB refill before the current bucket
runs out.

This project does not bypass Lidl's eligibility rules or grant additional
services. It automates the same refill action already available to an eligible
customer through the Lidl Connect account interface.

> [!IMPORTANT]
> This is an independent community project. It is not affiliated with,
> sponsored by, or supported by Lidl, Lidl Connect, or Vodafone.

## Who can use it

You need all of the following:

- An active German Lidl Connect **Unlimited on Demand L** tariff with its
  initial 100 GB allowance and included, repeatable 1 GB refills.
- A Lidl Connect account for the SIM. Lidl already requires this account for
  SIM activation.
- An account for which the Lidl Connect interface already offers and permits
  the 1 GB refill.
- Docker with Docker Compose.
- A device that remains online while the service runs.

The username is the Lidl Connect phone number in its German national format:

```text
01xxxxxxxxx
```

Do **not** use `+49`, `0049`, spaces, or punctuation.

## How it works

The service uses two endpoints also used by the Lidl Connect web interface:

```text
POST https://api.lidl-connect.de/api/token
POST https://api.lidl-connect.de/api/graphql
```

The control loop is deterministic:

1. Authenticate with the Lidl Connect account and receive a one-hour access
   token.
2. Query the GraphQL `consumptions` operation.
3. Find the bucket whose type is `REFILLABLE_DATA`.
4. Poll every five minutes normally and every 30 seconds near depletion.
5. At or below the configured threshold (0.05 GB by default), execute
   `bookTariffOptionsDirect` with tariff option `CCS_92061`.
6. Query `consumptions` again and verify that the refillable quota increased.

From the second observation onward, the daemon calculates a smoothed usage
rate and logs it in MB/min together with the estimated time remaining. It
projects whether the bucket can survive one more normal polling interval plus a
configurable safety window. If not, it enters 30-second fast polling even when
the fixed near-empty threshold has not yet been reached.

The verification step is important. The booking endpoint has been observed
returning HTTP 500 even when the refill was successfully provisioned and
confirmed by SMS. The provider's explicit business confirmation is:

```text
Deine Unlimited Nachbuchoption ist jetzt gebucht. Dein Lidl Connect Team.
```

The daemon cannot read incoming SMS messages, so its machine-observable
verification signal is the subsequent increase in the consumption state. The
mutation's HTTP status is not authoritative.

Provisioning can also become visible after the first follow-up query. The
service therefore verifies every ten seconds for up to five minutes before
classifying an attempt as unverified. Cooldown and exponential-backoff logic
prevent repeated booking attempts if the quota still does not increase.

### Known HTTP 500 refill response

Observed refill requests consistently return HTTP 500 with this generic
GraphQL error even when the 1 GB refill is subsequently provisioned and
confirmed by SMS:

```json
{
  "errors": [
    {
      "message": "Ein Fehler ist aufgetreten. Bitte wende dich unter Angabe des Fehlers an die LIDL Connect Kundenbetreuung unter der Rufnummer 0172 222 20 22 (Als LIDL Connect Kunde nutzen deine Inklusiveinheiten, wenn vorhanden. Andernfalls zahlst du in Deutschland 0,09 €/Minute. Aus Fremdnetzen gilt der vom jew. Anbieter ausgewiesene Preis für einen Mobilfunkanruf ins deutsche Vodafone-Netz.)"
    }
  ]
}
```

This appears to describe a separate backend or response-generation failure
after the refill command has been accepted. It is not reliable evidence that
the business operation failed.

The daemon explicitly recognizes this response only when all of the following
match:

- HTTP status is `500`.
- The response contains a GraphQL `errors` array.
- Its message begins with the known Lidl customer-service text and telephone
  number.

It records the response in the container log as a known, non-authoritative
outcome and begins the normal quota-verification window. Other HTTP 500
responses remain classified and logged as unknown backend errors. Recognition
of this response never counts as successful provisioning. For the account
holder, receipt of
`Deine Unlimited Nachbuchoption ist jetzt gebucht. Dein Lidl Connect Team.`
is Lidl's explicit success confirmation. Within the daemon, which cannot read
SMS, an increase in `REFILLABLE_DATA.left` is the operational verification
signal.

If `%` appears immediately after the JSON in an interactive zsh terminal, it
is zsh's prompt/unterminated-line marker and is not part of Lidl's response
body.

## Run directly from Docker Hub (no clone)

No repository checkout, Compose file, or YAML configuration is required when
the default settings are suitable. Pull and run the published image:

```sh
docker pull ava2016/lidl-connect-autorefill:latest

docker run -d \
  --name lidl-connect-autorefill \
  --restart unless-stopped \
  -e LIDL_USERNAME='01xxxxxxxxx' \
  -e LIDL_PASSWORD='YOUR_LIDL_ACCOUNT_PASSWORD' \
  -e LIDL_FAST_POLL_SAFETY_SECONDS=60 \
  ava2016/lidl-connect-autorefill:latest
```

`docker run` also pulls the image automatically when it is not present, so this
can be reduced to the second command alone.

Follow its logs:

```sh
docker logs -f lidl-connect-autorefill
```

Update it later:

```sh
docker pull ava2016/lidl-connect-autorefill:latest
docker rm -f lidl-connect-autorefill

docker run -d \
  --name lidl-connect-autorefill \
  --restart unless-stopped \
  -e LIDL_USERNAME='01xxxxxxxxx' \
  -e LIDL_PASSWORD='YOUR_LIDL_ACCOUNT_PASSWORD' \
  -e LIDL_FAST_POLL_SAFETY_SECONDS=60 \
  ava2016/lidl-connect-autorefill:latest
```

This simplest form exposes the password through the container environment and
may also save it in shell history. For better secret hygiene and configurable
thresholds, use the Compose setup below.

## Quick start from source

Clone or download the project, enter its directory, and create the local
configuration:

```sh
cp config.example.yaml config.yaml
mkdir -p secrets
printf '%s' 'YOUR_LIDL_ACCOUNT_PASSWORD' > secrets/lidl_password
chmod 600 secrets/lidl_password
export LIDL_USERNAME='01xxxxxxxxx'
```

Build and start it:

```sh
docker compose up --build -d
docker compose logs -f
```

Pressing `Ctrl+C` while following logs stops only the log viewer. The container
continues running in the background.

Check its status:

```sh
docker compose ps
```

Stop and remove the container:

```sh
docker compose down
```

## Safe first run

Before allowing a refill, run one read-only cycle:

```sh
docker compose run --rm autorefill --once --dry-run
```

This authenticates and reads the refillable bucket but never books anything. If
the threshold has already been reached, the log reports that a refill would be
requested.

Run one real cycle:

```sh
docker compose run --rm autorefill --once
```

Then start continuous operation:

```sh
docker compose up -d
```

## Credentials and secrets

The default configuration deliberately separates credentials:

- The phone number is supplied through `LIDL_USERNAME`.
- The password is mounted read-only at `/run/secrets/lidl_password`.
- The access token is retained only in process memory.

The password file is preferable to a normal environment variable because
container environments are easy to display with diagnostic and inspection
tools. A local Compose secret is not a remote secret vault, but it reduces
accidental disclosure through shell history, environment dumps, and container
metadata.

The following are excluded from both Git and the Docker build context:

```text
.env
config.yaml
secrets/
```

Environment variables are supported if that trade-off is preferable for a
private installation. Change `config.yaml` to:

```yaml
username_env: LIDL_USERNAME
password_env: LIDL_PASSWORD
```

and add `LIDL_PASSWORD` to the service's `environment` section. Never bake
credentials into the image or commit them to a repository.

## Configuration

The supplied `config.example.yaml` documents every setting:

```yaml
username_env: LIDL_USERNAME
password_file: /run/secrets/lidl_password

refill_threshold_gb: 0.05
near_empty_threshold_gb: 0.10

poll_interval_seconds: 300
near_empty_poll_interval_seconds: 30
fast_poll_safety_seconds: 60
usage_rate_smoothing: 0.5
verification_delay_seconds: 10
verification_attempts: 30
refill_cooldown_seconds: 300
max_backoff_seconds: 1800
token_refresh_margin_seconds: 120
request_timeout_seconds: 30
```

Lidl permits `CCS_92061` during the lifetime of the active refill bucket,
including after it reaches zero. The default threshold requests the next refill
with approximately 50 MB remaining to reduce the chance of an interruption.

The configuration format is intentionally limited to a flat YAML mapping of
scalar values.

`fast_poll_safety_seconds` is added to the normal polling interval when
projecting future consumption. Increase it for bursty or very fast data use.
`usage_rate_smoothing` controls the exponential moving average: `1.0` follows
only the latest observation, while lower values reduce short-lived spikes. The
same values can be overridden without YAML:

```sh
-e LIDL_FAST_POLL_SAFETY_SECONDS=120
-e LIDL_USAGE_RATE_SMOOTHING=0.5
```

## Logs and privacy

Typical output:

```text
INFO Authenticated; token valid for approximately 60 minutes
INFO Refill bucket: 0.600 GB left of 1.000 GB
INFO Usage rate: 32.8 MB/min (smoothed); estimated 4.0 minutes remaining
INFO Fast polling active: 0.130 GB left is within the rate-adjusted 0.247 GB threshold
```

The service does not log the password, access token, phone number, or complete
API bodies. Backend failures are reduced to non-sensitive process and error-code
metadata.

## Docker Hub

Build the image for the current machine:

```sh
docker build -t ava2016/lidl-connect-autorefill:latest .
```

Test the image locally before publishing:

```sh
docker compose run --rm autorefill --once --dry-run
```

Authenticate and publish:

```sh
docker login
docker push ava2016/lidl-connect-autorefill:latest
```

For a multi-platform Apple Silicon and Intel/AMD image:

```sh
docker buildx create --use --name lidl-builder
docker buildx build \
  --platform linux/amd64,linux/arm64 \
  --tag ava2016/lidl-connect-autorefill:latest \
  --push .
```

Create the builder only once. On subsequent releases, reuse it and run only the
`docker buildx build` command.

The repository's `compose.yaml` contains both:

```yaml
image: ava2016/lidl-connect-autorefill:latest
build: .
```

This gives the locally built image its Docker Hub identity. `docker compose
pull` can therefore retrieve the published image, while `docker compose up
--build` explicitly rebuilds it from the local source. Consumers who download
only the deployment files may omit `build: .`.

Pinning a numbered release rather than `latest` is recommended for unattended
deployments.

### Running the published image

A consumer needs four local files. None of them are part of the image:

```text
lidl-connect-autorefill/
├── compose.yaml
├── config.yaml
├── .env
└── secrets/
    └── lidl_password
```

Use a `compose.yaml` that points to the published image:

```yaml
services:
  autorefill:
    image: ava2016/lidl-connect-autorefill:latest
    restart: unless-stopped
    environment:
      LIDL_USERNAME: "${LIDL_USERNAME:?Set LIDL_USERNAME}"
      LOG_LEVEL: INFO
    volumes:
      - ./config.yaml:/config/config.yaml:ro
    secrets:
      - lidl_password

secrets:
  lidl_password:
    file: ./secrets/lidl_password
```

Copy `config.example.yaml` to `config.yaml` without changing its two credential
references. Create `.env`:

```dotenv
LIDL_USERNAME=01xxxxxxxxx
```

Create the password file without a trailing newline:

```sh
mkdir -p secrets
printf '%s' 'YOUR_LIDL_ACCOUNT_PASSWORD' > secrets/lidl_password
chmod 600 secrets/lidl_password
```

Compose automatically reads `.env` from its project directory and substitutes
`LIDL_USERNAME` while creating the container. Do not use `docker compose up -e`;
`up` has no equivalent of `docker run -e`. Alternatively, export
`LIDL_USERNAME` in the shell or use:

```sh
docker compose --env-file .env up -d
```

Start or update the service:

```sh
docker compose pull
docker compose up -d
docker compose logs -f
```

After publishing a newer image under the configured tag, the same `pull` and
`up -d` commands download it and recreate the service when necessary.

## Development and tests

The service uses only the Python standard library at runtime.

```sh
python3 -m unittest discover -s tests -v
```

Tests use a fake API client and never contact Lidl.

## Limitations

- Lidl Connect does not publish this web API for third-party integrations.
  Endpoint behavior or GraphQL schemas may change without notice.
- The service must still have Internet access when the refill threshold is
  reached. Running it on the affected mobile connection cannot guarantee a
  seamless refill if that connection is cut off before the next poll.
- Authentication may fail if Lidl introduces an interactive CAPTCHA or requires
  multifactor authentication for the account.
- The daemon supports one Lidl Connect account per container.

Use it only with an account you control and in accordance with the applicable
tariff and account terms.

---

<a id="deutsch"></a>

## Deutsch

Ein inoffizieller, leichtgewichtiger Docker-Dienst für den deutschen Tarif
**Lidl Connect Unlimited on Demand L**. Er überwacht den nachladbaren
Daten-Pool und fordert automatisch ein weiteres enthaltenes 1-GB-Paket an,
bevor das aktuelle Paket verbraucht ist.

Dieses Projekt umgeht keine Berechtigungsregeln von Lidl und schaltet keine
zusätzlichen Leistungen frei. Es automatisiert dieselbe Nachladefunktion, die
berechtigten Kunden bereits im Lidl-Connect-Kundenkonto angeboten wird.

> [!IMPORTANT]
> Dies ist ein unabhängiges Community-Projekt. Es steht in keiner Verbindung
> zu Lidl, Lidl Connect oder Vodafone und wird von diesen Unternehmen weder
> unterstützt noch gesponsert.

### Voraussetzungen

Du benötigst:

- Einen aktiven deutschen Tarif **Lidl Connect Unlimited on Demand L** mit dem
  anfänglichen Datenvolumen von 100 GB und den enthaltenen, wiederholbaren
  1-GB-Nachladungen.
- Ein Lidl-Connect-Kundenkonto für die SIM-Karte. Dieses Konto wird von Lidl
  bereits zur Aktivierung der SIM-Karte vorausgesetzt.
- Ein Kundenkonto, in dessen Lidl-Connect-Oberfläche die 1-GB-Nachladung bereits
  angeboten und zugelassen wird.
- Docker mit Docker Compose.
- Ein Gerät, das während der Ausführung des Dienstes online bleibt.

Als Benutzername wird die Lidl-Connect-Rufnummer im deutschen nationalen Format
verwendet:

```text
01xxxxxxxxx
```

Verwende **nicht** `+49`, `0049`, Leerzeichen oder Satzzeichen.

### Funktionsweise

Der Dienst verwendet zwei Endpunkte, die auch von der
Lidl-Connect-Weboberfläche genutzt werden:

```text
POST https://api.lidl-connect.de/api/token
POST https://api.lidl-connect.de/api/graphql
```

Der Ablauf ist vollständig deterministisch:

1. Der Dienst meldet sich am Lidl-Connect-Konto an und erhält ein eine Stunde
   gültiges Zugriffstoken.
2. Er fragt über GraphQL die Operation `consumptions` ab.
3. Er sucht den Daten-Pool vom Typ `REFILLABLE_DATA`.
4. Normalerweise wird alle fünf Minuten geprüft; kurz vor Verbrauch alle
   30 Sekunden.
5. Sobald der konfigurierbare Grenzwert erreicht oder unterschritten wird
   (standardmäßig 0,05 GB), führt der Dienst `bookTariffOptionsDirect` mit der
   Tarifoption `CCS_92061` aus.
6. Danach fragt er `consumptions` erneut ab und überprüft, ob das nachladbare
   Datenvolumen tatsächlich gestiegen ist.

Ab der zweiten Beobachtung berechnet der Dienst eine geglättete
Verbrauchsrate. Er protokolliert sie in MB/min zusammen mit der geschätzten
Restlaufzeit. Anschließend wird hochgerechnet, ob der Daten-Pool noch ein
normales Abfrageintervall zuzüglich eines konfigurierbaren Sicherheitspuffers
übersteht. Falls nicht, beginnt die schnelle 30-Sekunden-Abfrage bereits vor
Erreichen des festen Grenzwerts.

Der letzte Schritt ist wichtig: Der Buchungsendpunkt wurde dabei beobachtet, wie
er HTTP 500 zurückgab, obwohl die Nachladung erfolgreich bereitgestellt und per
SMS bestätigt wurde. Die ausdrückliche geschäftliche Bestätigung des Anbieters
lautet:

```text
Deine Unlimited Nachbuchoption ist jetzt gebucht. Dein Lidl Connect Team.
```

Der Dienst kann eingehende SMS nicht lesen. Als maschinell beobachtbares
Prüfsignal verwendet er deshalb den anschließenden Anstieg des gemeldeten
Datenvolumens. Der HTTP-Status der Mutation ist nicht maßgeblich.

Die Bereitstellung kann außerdem erst nach der ersten Kontrollabfrage sichtbar
werden. Deshalb prüft der Dienst bis zu fünf Minuten lang alle zehn Sekunden,
bevor ein Versuch als unbestätigt gilt. Eine Abkühlzeit und exponentiell
steigende Wartezeiten verhindern wiederholte Buchungsversuche, falls das
Datenvolumen weiterhin nicht steigt.

### Bekannte HTTP-500-Antwort beim Nachladen

Bei den beobachteten Nachladeversuchen liefert der Endpunkt regelmäßig HTTP 500
mit diesem allgemeinen GraphQL-Fehler zurück, obwohl das 1-GB-Paket anschließend
bereitgestellt und per SMS bestätigt wird:

```json
{
  "errors": [
    {
      "message": "Ein Fehler ist aufgetreten. Bitte wende dich unter Angabe des Fehlers an die LIDL Connect Kundenbetreuung unter der Rufnummer 0172 222 20 22 (Als LIDL Connect Kunde nutzen deine Inklusiveinheiten, wenn vorhanden. Andernfalls zahlst du in Deutschland 0,09 €/Minute. Aus Fremdnetzen gilt der vom jew. Anbieter ausgewiesene Preis für einen Mobilfunkanruf ins deutsche Vodafone-Netz.)"
    }
  ]
}
```

Die Antwort scheint auf einen getrennten Backend- oder Antwortfehler
hinzuweisen, der auftritt, nachdem der Nachladebefehl bereits angenommen wurde.
Sie ist kein verlässlicher Beleg dafür, dass der Geschäftsvorgang fehlgeschlagen
ist.

Der Dienst erkennt diese Antwort nur dann ausdrücklich, wenn alle folgenden
Merkmale übereinstimmen:

- Der HTTP-Status lautet `500`.
- Die Antwort enthält ein GraphQL-Array `errors`.
- Die Meldung beginnt mit dem bekannten Lidl-Kundenservice-Text einschließlich
  der Rufnummer.

Die Antwort wird im Container-Protokoll als bekanntes, nicht maßgebliches
Ergebnis festgehalten. Anschließend beginnt das normale Zeitfenster zur
Überprüfung des Datenvolumens. Andere HTTP-500-Antworten werden weiterhin als
unbekannte Backend-Fehler eingestuft und protokolliert. Das Erkennen dieser
Antwort gilt niemals als erfolgreiche Bereitstellung. Für den Kontoinhaber ist
der Empfang von
`Deine Unlimited Nachbuchoption ist jetzt gebucht. Dein Lidl Connect Team.`
die ausdrückliche Erfolgsbestätigung von Lidl. Innerhalb des Dienstes, der
keine SMS lesen kann, dient ein Anstieg von `REFILLABLE_DATA.left` als
technisches Prüfsignal.

Erscheint in einem interaktiven zsh-Terminal direkt hinter dem JSON ein `%`,
gehört dieses Zeichen zur zsh-Eingabeaufforderung beziehungsweise markiert eine
fehlende abschließende Zeile. Es ist kein Bestandteil der Lidl-Antwort.

### Direkt von Docker Hub starten (ohne Klonen)

Wenn die Standardeinstellungen ausreichen, werden weder ein ausgechecktes
Repository noch eine Compose-Datei oder YAML-Konfiguration benötigt. Das
veröffentlichte Image kann direkt geladen und gestartet werden:

```sh
docker pull ava2016/lidl-connect-autorefill:latest

docker run -d \
  --name lidl-connect-autorefill \
  --restart unless-stopped \
  -e LIDL_USERNAME='01xxxxxxxxx' \
  -e LIDL_PASSWORD='DEIN_LIDL_KONTOPASSWORT' \
  -e LIDL_FAST_POLL_SAFETY_SECONDS=60 \
  ava2016/lidl-connect-autorefill:latest
```

`docker run` lädt ein noch nicht vorhandenes Image automatisch. Deshalb genügt
auch der zweite Befehl allein.

Protokolle anzeigen:

```sh
docker logs -f lidl-connect-autorefill
```

Später aktualisieren:

```sh
docker pull ava2016/lidl-connect-autorefill:latest
docker rm -f lidl-connect-autorefill

docker run -d \
  --name lidl-connect-autorefill \
  --restart unless-stopped \
  -e LIDL_USERNAME='01xxxxxxxxx' \
  -e LIDL_PASSWORD='DEIN_LIDL_KONTOPASSWORT' \
  -e LIDL_FAST_POLL_SAFETY_SECONDS=60 \
  ava2016/lidl-connect-autorefill:latest
```

Bei dieser einfachsten Variante ist das Passwort über die Container-Umgebung
sichtbar und kann außerdem im Shell-Verlauf gespeichert werden. Für einen
besseren Umgang mit Secrets und konfigurierbare Grenzwerte empfiehlt sich die
nachfolgende Compose-Einrichtung.

### Schnellstart aus dem Quellcode

Klone oder lade das Projekt herunter, wechsle in das Projektverzeichnis und
erstelle die lokale Konfiguration:

```sh
cp config.example.yaml config.yaml
mkdir -p secrets
printf '%s' 'DEIN_LIDL_KONTOPASSWORT' > secrets/lidl_password
chmod 600 secrets/lidl_password
export LIDL_USERNAME='01xxxxxxxxx'
```

Baue und starte den Dienst:

```sh
docker compose up --build -d
docker compose logs -f
```

`Ctrl+C` beendet beim Anzeigen der Protokolle nur die Protokollansicht. Der
Container läuft im Hintergrund weiter.

Status prüfen:

```sh
docker compose ps
```

Container anhalten und entfernen:

```sh
docker compose down
```

### Sicherer erster Test

Führe zunächst einen einmaligen, nur lesenden Test aus:

```sh
docker compose run --rm autorefill --once --dry-run
```

Der Dienst meldet sich an und liest den nachladbaren Daten-Pool, nimmt aber
keine Buchung vor. Wurde der Grenzwert bereits erreicht, meldet das Protokoll
lediglich, dass jetzt eine Nachladung angefordert würde.

Einmaligen echten Durchlauf ausführen:

```sh
docker compose run --rm autorefill --once
```

Anschließend dauerhaft im Hintergrund starten:

```sh
docker compose up -d
```

### Zugangsdaten und Secrets

Die Standardkonfiguration trennt die Zugangsdaten bewusst:

- Die Rufnummer wird über `LIDL_USERNAME` übergeben.
- Das Passwort wird schreibgeschützt unter
  `/run/secrets/lidl_password` eingebunden.
- Das Zugriffstoken wird ausschließlich im Arbeitsspeicher des Prozesses
  gehalten.

Die Passwortdatei ist einer normalen Umgebungsvariable vorzuziehen, weil sich
Container-Umgebungen leicht über Diagnose- und Inspektionswerkzeuge anzeigen
lassen. Ein lokales Compose-Secret ist kein externer Secret-Tresor, verringert
aber das Risiko einer unbeabsichtigten Offenlegung durch Shell-Verlauf,
Umgebungs-Dumps und Container-Metadaten.

Folgende Dateien und Verzeichnisse werden sowohl von Git als auch vom
Docker-Build-Kontext ausgeschlossen:

```text
.env
config.yaml
secrets/
```

Falls du bei einer privaten Installation bewusst die einfachere Variante
bevorzugst, werden auch Umgebungsvariablen unterstützt. Ändere `config.yaml`:

```yaml
username_env: LIDL_USERNAME
password_env: LIDL_PASSWORD
```

Füge anschließend `LIDL_PASSWORD` im Abschnitt `environment` des Dienstes
hinzu. Zugangsdaten dürfen niemals in das Image eingebaut oder in ein
Repository eingecheckt werden.

### Konfiguration

Die mitgelieferte Datei `config.example.yaml` dokumentiert sämtliche
Einstellungen:

```yaml
username_env: LIDL_USERNAME
password_file: /run/secrets/lidl_password

refill_threshold_gb: 0.05
near_empty_threshold_gb: 0.10

poll_interval_seconds: 300
near_empty_poll_interval_seconds: 30
fast_poll_safety_seconds: 60
usage_rate_smoothing: 0.5
verification_delay_seconds: 10
verification_attempts: 30
refill_cooldown_seconds: 300
max_backoff_seconds: 1800
token_refresh_margin_seconds: 120
request_timeout_seconds: 30
```

Lidl erlaubt `CCS_92061` während der gesamten Laufzeit des aktiven
1-GB-Daten-Pools, auch nachdem dieser null erreicht hat. Der Standardgrenzwert
fordert die nächste Nachladung bei ungefähr 50 MB Restvolumen an, um eine
Unterbrechung möglichst zu vermeiden.

Das Konfigurationsformat ist bewusst auf eine flache YAML-Zuordnung mit
einfachen Werten beschränkt.

`fast_poll_safety_seconds` wird bei der Verbrauchsprognose zum normalen
Abfrageintervall addiert. Bei stark schwankendem oder sehr hohem Verbrauch kann
der Wert erhöht werden. `usage_rate_smoothing` steuert den exponentiell
geglätteten Mittelwert: `1.0` folgt nur der neuesten Beobachtung, kleinere Werte
dämpfen kurzfristige Spitzen. Beide Werte lassen sich auch ohne YAML
überschreiben:

```sh
-e LIDL_FAST_POLL_SAFETY_SECONDS=120
-e LIDL_USAGE_RATE_SMOOTHING=0.5
```

### Protokolle und Datenschutz

Typische Ausgabe:

```text
INFO Authenticated; token valid for approximately 60 minutes
INFO Refill bucket: 0.600 GB left of 1.000 GB
INFO Usage rate: 32.8 MB/min (smoothed); estimated 4.0 minutes remaining
INFO Fast polling active: 0.130 GB left is within the rate-adjusted 0.247 GB threshold
```

Der Dienst protokolliert weder Passwort noch Zugriffstoken, Rufnummer oder
vollständige API-Antworten. Backend-Fehler werden auf nicht sensible Prozess-
und Fehlercode-Metadaten reduziert.

### Docker Hub

Image für den aktuellen Rechner bauen:

```sh
docker build -t ava2016/lidl-connect-autorefill:latest .
```

Image vor der Veröffentlichung lokal testen:

```sh
docker compose run --rm autorefill --once --dry-run
```

Anmelden und veröffentlichen:

```sh
docker login
docker push ava2016/lidl-connect-autorefill:latest
```

Multi-Plattform-Image für Apple Silicon sowie Intel/AMD erstellen:

```sh
docker buildx create --use --name lidl-builder
docker buildx build \
  --platform linux/amd64,linux/arm64 \
  --tag ava2016/lidl-connect-autorefill:latest \
  --push .
```

Der Builder muss nur einmal erstellt werden. Bei späteren Veröffentlichungen
reicht der Befehl `docker buildx build`.

Die `compose.yaml` des Repositorys enthält beides:

```yaml
image: ava2016/lidl-connect-autorefill:latest
build: .
```

Dadurch erhält das lokal gebaute Image zugleich seine Docker-Hub-Identität.
`docker compose pull` kann das veröffentlichte Image laden, während
`docker compose up --build` es ausdrücklich aus dem lokalen Quellcode neu
erstellt. Nutzer, die ausschließlich die Bereitstellungsdateien herunterladen,
können `build: .` weglassen.

Für unbeaufsichtigte Installationen empfiehlt sich eine nummerierte Version
anstelle von `latest`.

### Veröffentlichtes Image ausführen

Ein Nutzer benötigt vier lokale Dateien. Keine davon ist Bestandteil des
Images:

```text
lidl-connect-autorefill/
├── compose.yaml
├── config.yaml
├── .env
└── secrets/
    └── lidl_password
```

Die `compose.yaml` verweist auf das veröffentlichte Image:

```yaml
services:
  autorefill:
    image: ava2016/lidl-connect-autorefill:latest
    restart: unless-stopped
    environment:
      LIDL_USERNAME: "${LIDL_USERNAME:?Set LIDL_USERNAME}"
      LOG_LEVEL: INFO
    volumes:
      - ./config.yaml:/config/config.yaml:ro
    secrets:
      - lidl_password

secrets:
  lidl_password:
    file: ./secrets/lidl_password
```

Kopiere `config.example.yaml` als `config.yaml`, ohne die beiden Verweise auf
die Zugangsdaten zu ändern. Erstelle `.env`:

```dotenv
LIDL_USERNAME=01xxxxxxxxx
```

Erstelle die Passwortdatei ohne abschließenden Zeilenumbruch:

```sh
mkdir -p secrets
printf '%s' 'DEIN_LIDL_KONTOPASSWORT' > secrets/lidl_password
chmod 600 secrets/lidl_password
```

Compose liest `.env` automatisch aus dem Projektverzeichnis und setzt
`LIDL_USERNAME` beim Erstellen des Containers ein. Verwende nicht
`docker compose up -e`; `up` besitzt keine Entsprechung zu `docker run -e`.
Alternativ kannst du `LIDL_USERNAME` in der Shell exportieren oder Folgendes
verwenden:

```sh
docker compose --env-file .env up -d
```

Dienst starten oder aktualisieren:

```sh
docker compose pull
docker compose up -d
docker compose logs -f
```

Wird unter dem konfigurierten Tag ein neueres Image veröffentlicht, laden
dieselben Befehle `pull` und `up -d` das Image herunter und erstellen den Dienst
bei Bedarf neu.

### Entwicklung und Tests

Zur Laufzeit verwendet der Dienst ausschließlich die Python-Standardbibliothek.

```sh
python3 -m unittest discover -s tests -v
```

Die Tests verwenden einen simulierten API-Client und kontaktieren Lidl nicht.

### Einschränkungen

- Lidl Connect veröffentlicht diese Web-API nicht als Schnittstelle für
  Drittanbieter. Endpunktverhalten und GraphQL-Schema können sich ohne
  Vorankündigung ändern.
- Beim Erreichen des Grenzwerts benötigt der Dienst weiterhin Internetzugang.
  Läuft er über genau die betroffene Mobilfunkverbindung, kann eine
  unterbrechungsfreie Nachladung nicht garantiert werden, falls die Verbindung
  vor der nächsten Prüfung getrennt wird.
- Die Anmeldung kann fehlschlagen, falls Lidl ein interaktives CAPTCHA einführt
  oder für das Konto eine Mehrfaktor-Authentifizierung verlangt.
- Pro Container wird ein Lidl-Connect-Konto unterstützt.

Verwende den Dienst ausschließlich für ein eigenes Konto und im Einklang mit
den jeweils geltenden Tarif- und Kontobedingungen.
