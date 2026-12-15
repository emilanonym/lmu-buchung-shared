"""
Richtet die "Wecker" bei cron-job.org automatisch ein.
Wird vom Workflow "Einrichtung" gestartet (setup.yml), nicht von Hand.

Benoetigte Secrets:
  CRONJOB_API_KEY  API-Schluessel von cron-job.org (Settings -> API)
  GH_TOKEN         GitHub-Token, mit dem cron-job.org die Buchung startet
Optionale Secrets:
  SLOTS, WEEKDAYS, CHECKIN ("on"/"off"), ADVANCE_DAYS

Bereits vorhandene Wecker dieses Repos werden vorher geloescht, sodass man
die Einrichtung beliebig oft wiederholen kann (z.B. nach Aenderungen).
"""

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

API = "https://api.cron-job.org"
TITLE_PREFIX = "LMU-Buchung"

CRON_KEY = (os.environ.get("CRONJOB_API_KEY") or "").strip()
GH_TOKEN = (os.environ.get("GH_TOKEN") or "").strip()
REPO = os.environ["GITHUB_REPOSITORY"]            # z.B. "max/lmu-buchung"
BRANCH = os.environ.get("GITHUB_REF_NAME") or "main"
DISPATCH_URL = f"https://api.github.com/repos/{REPO}/actions/workflows/book_seat.yml/dispatches"


def summary(text):
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(text + "\n")
    print(text)


def fail(msg):
    summary(f"❌ **Einrichtung fehlgeschlagen:** {msg}")
    sys.exit(1)


def api(method, path, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(API + path, data=data, method=method, headers={
        "Authorization": f"Bearer {CRON_KEY}",
        "Content-Type": "application/json",
    })
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read().decode() or "{}"
            return r.status, json.loads(body)
    except urllib.error.HTTPError as e:
        return e.code, {"error": e.read().decode(errors="replace")[:300]}


def parse_slots(raw):
    out = []
    for part in (raw or "").split(","):
        m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*$", part)
        if m:
            out.append((int(m[1]), int(m[2])))
    return out or [(10, 0), (14, 0)]


def parse_weekdays(raw):
    days = sorted({int(x) for x in re.findall(r"[1-7]", raw or "")})
    return days or [1, 2, 3, 4, 5, 6, 7]


def to_cron_wday(iso):          # ISO 1=Mo..7=So  ->  cron-job.org 0=So..6=Sa
    return iso % 7


def job(title, hours, minutes, wdays, action):
    return {"job": {
        "url": DISPATCH_URL,
        "enabled": True,
        "title": f"{TITLE_PREFIX} {title}",
        "saveResponses": True,
        "requestMethod": 1,     # POST
        "schedule": {
            "timezone": "Europe/Berlin",
            "expiresAt": 0,
            "hours": hours,
            "minutes": minutes,
            "mdays": [-1],
            "months": [-1],
            "wdays": wdays,
        },
        "extendedData": {
            "headers": {
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {GH_TOKEN}",
                "X-GitHub-Api-Version": "2022-11-28",
                "Content-Type": "application/json",
            },
            "body": json.dumps({"ref": BRANCH, "inputs": {"action": action}}),
        },
    }}


def main():
    if not CRON_KEY:
        fail("Der cron-job.org-Schlüssel fehlt.")
    if not GH_TOKEN:
        fail("Der GitHub-Schlüssel fehlt.")

    slots = parse_slots(os.environ.get("SLOTS"))
    weekdays = parse_weekdays(os.environ.get("WEEKDAYS"))
    checkin = (os.environ.get("CHECKIN") or "on").strip().lower() not in ("off", "0", "false", "nein")
    try:
        advance = int(os.environ.get("ADVANCE_DAYS") or 7)
    except ValueError:
        advance = 7

    # 1) Schluessel pruefen + alte Wecker dieses Repos entfernen
    status, data = api("GET", "/jobs")
    if status in (401, 403):
        fail("cron-job.org lehnt den Schlüssel ab. Bitte in cron-job.org unter "
             "*Settings → API* einen neuen Schlüssel erstellen (ohne IP-Beschränkung) "
             "und die Einrichtung im Assistenten wiederholen.")
    if status != 200:
        fail(f"cron-job.org antwortet nicht wie erwartet (Status {status}).")

    old = [j for j in data.get("jobs", []) if j.get("url") == DISPATCH_URL]
    for j in old:
        api("DELETE", f"/jobs/{j['jobId']}")
        time.sleep(0.4)
    if old:
        print(f"{len(old)} alte Wecker entfernt")

    # 2) Neue Wecker bauen
    # Buchung: 00:01 an dem Tag, der ADVANCE_DAYS vor einem gewuenschten Tag liegt
    book_wdays = sorted({to_cron_wday(((d - 1 - advance) % 7) + 1) for d in weekdays})
    jobs = [("Buchung 00:01", job("Buchung", [0], [1], book_wdays, "book"))]

    if checkin:
        # Check-in zu Beginn jedes Slots. Slots mit gleicher Minute -> ein Wecker
        by_minute = {}
        for h, m in slots:
            by_minute.setdefault(m, set()).add(h)
        for m, hours in sorted(by_minute.items()):
            hs = sorted(hours)
            label = ", ".join(f"{h:02d}:{m:02d}" for h in hs)
            jobs.append((f"Check-in {label}",
                         job(f"Check-in {label}", hs, [m],
                             sorted({to_cron_wday(d) for d in weekdays}), "checkin")))

    created = []
    for i, (label, payload) in enumerate(jobs):
        if i:
            time.sleep(13 if i >= 4 else 1.5)   # cron-job.org: max. 5 neue Jobs pro Minute
        status, data = api("PUT", "/jobs", payload)
        if status != 200:
            fail(f"Wecker „{label}“ konnte nicht angelegt werden (Status {status}).")
        created.append(label)

    names = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]
    summary(
        "✅ **Einrichtung abgeschlossen.**\n\n"
        f"- Gebucht wird {advance} Tage im Voraus für: "
        + ", ".join(names[d - 1] for d in weekdays) + "\n"
        + "- Zeitfenster: " + ", ".join(f"{h:02d}:{m:02d}" for h, m in slots) + " (Start)\n"
        + "- Wecker bei cron-job.org: " + "; ".join(created)
    )


if __name__ == "__main__":
    main()
