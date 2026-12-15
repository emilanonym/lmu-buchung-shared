# 📚 LMU Bibliothek – Platz automatisch buchen

Reserviert jede Nacht um 00:01 deinen Wunschplatz in einer LMU-Bibliothek über [anny.eu](https://anny.eu), eine Woche im Voraus, und checkt dich zu Beginn jedes Zeitfensters automatisch ein. Läuft in der Cloud, dein Laptop muss nicht an sein.

## Einrichten

**👉 [Einrichtungs-Assistent öffnen](https://emilanonym.github.io/lmu-buchung-shared/)**

Der Assistent führt dich durch alles. Du brauchst nur:

- ein kostenloses GitHub-Konto
- ein kostenloses Konto bei cron-job.org (der „Wecker")
- deine LMU-Kennung und dein Passwort

Dauer: etwa 10 Minuten. Danach musst du nichts mehr tun.

**Später etwas ändern** (andere Zeiten, Tage, Plätze, neues Passwort): Assistenten einfach nochmal durchgehen.

## Woran sehe ich, ob es läuft?

- In deiner [anny-Buchungsübersicht](https://anny.eu/bookings) tauchen die Buchungen auf.
- In deinem GitHub-Projekt `lmu-buchung` unter **Actions**: grüner Haken = erfolgreich, rotes X = Fehler. Ein Klick auf einen Lauf zeigt eine Zusammenfassung.

## Häufige Fragen

**Ein Zeitfenster schlägt fehl.** Meist war der Platz an dem Tag schon weg oder du hattest dort schon selbst gebucht. Ist keiner deiner Wunschplätze frei, wird automatisch ein anderer freier Platz genommen.

**Die Bib hat an einem Tag kürzer offen.** Dann wird automatisch so lange wie möglich gebucht.

**Nach einem Jahr geht nichts mehr.** Dann ist der GitHub-Schlüssel abgelaufen. Im Assistenten einen neuen erstellen und einmal „Einrichten" klicken.

**Was passiert mit meinen Daten?** Sie werden in deinem Browser verschlüsselt und nur als „Secrets" in deinem eigenen, privaten GitHub-Projekt gespeichert. Das Buchungsprogramm wird bei jedem Lauf aus diesem Original-Projekt geladen, damit Korrekturen automatisch bei allen ankommen. Wer das nicht möchte, kann im eigenen Projekt unter *Settings → Secrets and variables → Actions → Variables* eine Variable `UPSTREAM_REPO` mit dem eigenen Projektnamen (`deinname/lmu-buchung`) anlegen.

Bitte fair bleiben: Buche nur, was du wirklich nutzt.

---

## Für den Betreuer: einmalige Vorbereitung dieses Repos

1. Alle Dateien committen (inkl. `docs/` und `.github/workflows/setup.yml`).
2. **Settings → General** → Häkchen bei **Template repository** setzen. Der Assistent erzeugt die privaten Kopien daraus.
3. **Settings → Pages** → *Source: Deploy from a branch*, Branch `main`, Ordner `/docs` → Save. Nach 1–2 Minuten ist der Assistent unter `https://emilanonym.github.io/lmu-buchung-shared/` erreichbar.

Heißt das Repo oder Konto anders, oben in `docs/index.html` `TEMPLATE_OWNER`/`TEMPLATE_REPO` und in beiden Workflows den Standardwert `emilanonym/lmu-buchung-shared` anpassen.

### Aufbau

| Datei | Zweck |
|---|---|
| `docs/index.html` | Einrichtungs-Assistent (GitHub Pages) |
| `docs/sodium.js` | Verschlüsselung der Secrets im Browser (libsodium) |
| `book_seat.py` | Buchung, Check-in, Probelauf |
| `setup_cron.py` | Legt die Wecker bei cron-job.org per API an |
| `.github/workflows/book_seat.yml` | Führt `book_seat.py` aus (Aktionen `book`, `checkin`, `test`) |
| `.github/workflows/setup.yml` | Führt `setup_cron.py` aus |

### Secrets (setzt der Assistent)

| Name | Inhalt |
|---|---|
| `ANNY_EMAIL`, `ANNY_PASSWORD` | LMU-Kennung und Passwort |
| `ANNY_RESOURCE_URL` | Link zur Buchungsseite |
| `SEAT_KEYWORDS` | Wunschplätze, kommagetrennt (optional) |
| `SLOTS` | z. B. `10:00-14:00,14:00-18:00` |
| `WEEKDAYS` | z. B. `1,2,3,4,5` (1 = Mo … 7 = So) |
| `CHECKIN` | `on` / `off` |
| `CRONJOB_API_KEY`, `GH_TOKEN` | Schlüssel für cron-job.org und GitHub |
