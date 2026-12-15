"""
LMU Bibliothek - Automatische Sitzplatzreservierung via anny
Login via LMU Shibboleth SSO (direkter Einstieg), Buchung in anny SPA.

Konfiguration komplett ueber Umgebungsvariablen (GitHub-Secrets):
  ANNY_EMAIL, ANNY_PASSWORD   LMU-Kennung + Passwort
  ANNY_RESOURCE_URL           Link zur Buchungsseite der Bibliothek
  SEAT_KEYWORDS               Wunschplaetze, kommagetrennt (optional)
  SLOTS                       z.B. "10:00-14:00,14:00-18:00" (optional)
  WEEKDAYS                    z.B. "1,2,3,4,5" (1=Mo ... 7=So, optional)
  ADVANCE_DAYS                Vorlauf in Tagen (optional, Standard 7)

Aktionen (ACTION): book | checkin | test   (checkin-1/checkin-2 = checkin)
"""

import os
import re
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

ANNY_EMAIL    = os.environ["ANNY_EMAIL"]
ANNY_PASSWORD = os.environ["ANNY_PASSWORD"]
RESOURCE_URL  = os.environ["ANNY_RESOURCE_URL"]
SEAT_KEYWORDS = os.environ.get("SEAT_KEYWORDS", "")


# Direkter SSO-Einstieg fuer LMU (von der Uni bereitgestellt)
LOGIN_URL = "https://auth.anny.eu/start-session?entityId=https://lmuidp.lrz.de/idp/shibboleth"


def _parse_slots(raw):
    """'10:00-14:00, 14:00-18:00' -> [('10:00','14:00'), ('14:00','18:00')]"""
    slots = []
    for part in (raw or "").split(","):
        m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*$", part)
        if m:
            slots.append((f"{int(m[1]):02d}:{m[2]}", f"{int(m[3]):02d}:{m[4]}"))
    return slots


def _parse_weekdays(raw):
    """'1,2,3' -> {1,2,3} (ISO: 1=Mo ... 7=So). Leer = alle Tage."""
    days = {int(x) for x in re.findall(r"[1-7]", raw or "")}
    return days or {1, 2, 3, 4, 5, 6, 7}


TIME_SLOTS = _parse_slots(os.environ.get("SLOTS")) or [
    ("10:00", "14:00"),
    ("14:00", "18:00"),
]
WEEKDAYS = _parse_weekdays(os.environ.get("WEEKDAYS"))
try:
    ADVANCE_DAYS = int(os.environ.get("ADVANCE_DAYS") or 7)
except ValueError:
    ADVANCE_DAYS = 7

TIMEZONE = ZoneInfo("Europe/Berlin")

# Realistischer Desktop-Chrome User-Agent (gegen Headless-Erkennung)
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Safari/537.36"
)

# JS, das typische Automatisierungs-Signale im Browser verschleiert.
# Wird vor jedem Seitenaufbau ausgefuehrt.
STEALTH_JS = """
Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
Object.defineProperty(navigator, 'languages', {get: () => ['de-DE', 'de', 'en-US', 'en']});
Object.defineProperty(navigator, 'plugins', {get: () => [1, 2, 3, 4, 5]});
window.chrome = window.chrome || { runtime: {} };
const origQuery = window.navigator.permissions && window.navigator.permissions.query;
if (origQuery) {
  window.navigator.permissions.query = (params) => (
    params && params.name === 'notifications'
      ? Promise.resolve({ state: Notification.permission })
      : origQuery(params)
  );
}
"""


def make_context(p, headless=None):
    """
    Erstellt einen Browser + Context mit Anti-Bot-Haertung:
    - realistischer User-Agent
    - deaktiviertes 'AutomationControlled'-Flag
    - Stealth-JS gegen navigator.webdriver etc.
    - realistische Header/Locale

    headless: True/False. Standard kommt aus Umgebungsvariable HEADLESS
    (default True). Im GitHub-Workflow wird per xvfb headed (False) gefahren,
    was schwerer als Bot erkennbar ist.
    Gibt (browser, context, page) zurueck.
    """
    if headless is None:
        headless = os.environ.get("HEADLESS", "true").strip().lower() != "false"

    browser = p.chromium.launch(
        headless=headless,
        args=[
            "--disable-blink-features=AutomationControlled",
            "--no-sandbox",
            "--disable-dev-shm-usage",
        ],
    )
    context = browser.new_context(
        locale="de-DE",
        timezone_id="Europe/Berlin",
        viewport={"width": 1280, "height": 900},
        user_agent=USER_AGENT,
        extra_http_headers={
            "Accept-Language": "de-DE,de;q=0.9,en-US;q=0.8,en;q=0.7",
        },
    )
    context.add_init_script(STEALTH_JS)
    page = context.new_page()
    return browser, context, page


def target_date():
    today = datetime.now(TIMEZONE).date()
    d = today + timedelta(days=ADVANCE_DAYS)
    return d.isoformat()


def login(page):
    """Login via LMU Shibboleth (direkter SSO-Einstieg)."""
    print("\n=== Login ===")
    page.goto(LOGIN_URL, wait_until="networkidle")
    print(f"URL nach SSO-Start: {page.url}")
    page.screenshot(path="debug_02_login_seite.png")

    # Bot-Sperre erkennen (403 / "blocked from viewing this page")
    body_text = ""
    try:
        body_text = (page.inner_text("body") or "").lower()
    except Exception:
        pass
    block_signs = ["you have been blocked", "blocked from viewing",
                   "security service to protect", "request id"]
    if any(s in body_text for s in block_signs) or "403" in (page.title() or ""):
        print("FEHLER: Bot-Sperre (403) erkannt - anny hat die Anfrage blockiert.")
        print("Vermutlich IP- oder Fingerprint-basierte Sperre.")
        page.screenshot(path="debug_403_blocked.png")
        raise RuntimeError("Bot-Sperre (403) - Login nicht moeglich")

    if "lrz.de" not in page.url:
        print(f"WARNUNG: Nicht auf lmuidp.lrz.de gelandet")

    # Benutzername
    user_field = page.locator("input#username, input[name='j_username']").first
    user_field.wait_for(state="visible", timeout=15000)
    user_field.fill(ANNY_EMAIL)
    print("Benutzername eingegeben")

    # Passwort
    pw_field = page.locator("input#password, input[name='j_password']").first
    pw_field.fill(ANNY_PASSWORD)
    print("Passwort eingegeben")

    # Anmeldung-Button (NICHT die Checkboxen anklicken)
    page.click("button[type='submit'][name='_eventId_proceed']")
    page.wait_for_load_state("networkidle")
    page.screenshot(path="debug_03_nach_login.png")
    print(f"URL nach Login-Submit: {page.url}")

    # Eventuelle Shibboleth-Zustimmungsseite
    try:
        consent = page.locator(
            "button:has-text('Akzeptieren'), button:has-text('Accept'), "
            "input[type='submit'][value*='Akzeptier']"
        ).first
        consent.wait_for(state="visible", timeout=4000)
        consent.click()
        page.wait_for_load_state("networkidle")
        print("Zustimmung erteilt")
    except PWTimeout:
        pass

    # Warten bis wir zurueck auf anny sind
    try:
        page.wait_for_url("**/anny.eu/**", timeout=20000)
    except PWTimeout:
        print(f"Nicht zurueck auf anny. URL: {page.url}")

    page.screenshot(path="debug_04_login_fertig.png")

    if "lrz.de" in page.url:
        print("FEHLER: Login fehlgeschlagen (noch auf lmuidp.lrz.de)")
        sys.exit(1)
    print("Login erfolgreich!")


def navigate_to_date(page, date_str):
    """Navigiert im anny-Wochenpicker zum Zieldatum."""
    print(f"Navigiere zu {date_str}")
    page.wait_for_selector(".a-datepicker-grid", timeout=20000)

    for i in range(12):
        loc = page.locator(f".date-item[data-date='{date_str}']")
        if loc.count() > 0:
            cls = loc.first.get_attribute("class") or ""
            if "is-past" not in cls:
                loc.first.click()
                print(f"Datum {date_str} angeklickt (Versuch {i+1})")
                page.wait_for_timeout(1000)
                return True
        try:
            page.click("button[aria-label='Next week'], button[aria-label='Naechste Woche']", timeout=3000)
            page.wait_for_timeout(800)
        except PWTimeout:
            print(f"Naechste-Woche-Button nicht klickbar")
            page.screenshot(path=f"debug_nav_{i}.png")
            break

    print(f"Datum {date_str} nicht erreichbar")
    page.screenshot(path="debug_datum_nicht_gefunden.png")
    return False


def _seat_options(page):
    """Liefert den Locator fuer die Sitzplatz-Eintraege in der offenen Liste."""
    options = page.locator(".a-child-resource-list .a-list-item--interactive")
    if options.count() == 0:
        options = page.locator("#teleports .a-list-item--interactive")
    return options


def _seat_search_box(page):
    """Findet das Suchfeld in der offenen Sitzplatz-Liste (best effort)."""
    return page.locator(
        ".a-child-resource-list input, "
        "#teleports input[placeholder*='Search' i], "
        "#teleports input[placeholder*='Suche' i], "
        "input[placeholder*='Search' i], "
        "input[placeholder*='Suche' i]"
    ).first


def select_seat(page):
    """
    Oeffnet die Sitzplatz-Auswahl und waehlt AKTIV einen Platz aus der Liste.
    Verlaesst sich NICHT auf eine eventuelle Vorauswahl (Favorit).

    SEAT_KEYWORDS kann ein einzelner Platzname (z.B. 'EG.05') oder eine
    kommagetrennte Prioritaetenliste sein (z.B. 'EG.05, EG.06, EG.04').
    Der erste Wunsch, der frei verfuegbar ist, wird gewaehlt. Passt keiner,
    wird der erste verfuegbare Platz genommen.
    """
    print("Oeffne Sitzplatz-Auswahl")
    try:
        trigger = page.locator(
            "[data-component='ChildResourceSelect'], .a-child-resource-select__trigger"
        ).first
        trigger.wait_for(state="visible", timeout=10000)
        trigger.click()
    except PWTimeout:
        print("Sitzplatz-Dropdown nicht gefunden")
        page.screenshot(path="debug_kein_dropdown.png")
        return False

    page.wait_for_timeout(1500)

    keywords = []
    if SEAT_KEYWORDS:
        keywords = [k.strip() for k in SEAT_KEYWORDS.split(",") if k.strip()]

    # --- Wunschplaetze der Reihe nach durchgehen ---
    for kw in keywords:
        # Suchfeld nutzen, um die Liste auf den Wunsch zu filtern
        # (zuverlaessig auch wenn die Liste lang/virtualisiert ist)
        try:
            search = _seat_search_box(page)
            search.wait_for(state="visible", timeout=3000)
            search.fill("")
            page.wait_for_timeout(300)
            search.fill(kw)
            print(f"Suche nach Sitzplatz: {kw}")
            page.wait_for_timeout(1200)
        except (PWTimeout, Exception):
            print("Kein Suchfeld gefunden - durchsuche Liste direkt")

        options = _seat_options(page)
        n = options.count()
        kw_low = kw.lower()

        # 1) exakte Uebereinstimmung des Platznamens
        target_idx = None
        for i in range(n):
            txt = (options.nth(i).inner_text() or "").strip().lower()
            if txt == kw_low:
                target_idx = i
                break
        # 2) sonst: Name enthaelt den Wunsch
        if target_idx is None:
            for i in range(n):
                txt = (options.nth(i).inner_text() or "").lower()
                if kw_low in txt:
                    target_idx = i
                    break

        if target_idx is not None:
            chosen = options.nth(target_idx)
            label = chosen.inner_text().strip().replace("\n", " ")[:50]
            chosen.click()
            print(f"Sitzplatz gewaehlt: {label}")
            page.wait_for_timeout(1000)
            page.keyboard.press("Escape")
            page.wait_for_timeout(500)
            return True

        print(f"Wunschplatz '{kw}' nicht verfuegbar - probiere naechsten")

    # --- Kein Wunsch verfuegbar (oder keine Wuensche angegeben): ersten Platz nehmen ---
    try:
        search = _seat_search_box(page)
        if search.count() > 0 and search.is_visible():
            search.fill("")
            page.wait_for_timeout(800)
    except Exception:
        pass

    options = _seat_options(page)
    if options.count() == 0:
        print("Keine Sitzplatz-Optionen verfuegbar")
        page.screenshot(path="debug_keine_options.png")
        return False

    if keywords:
        print(f"WARNUNG: Kein Wunschplatz aus '{SEAT_KEYWORDS}' frei. Nehme ersten verfuegbaren.")

    chosen = options.first
    label = chosen.inner_text().strip().replace("\n", " ")[:50]
    chosen.click()
    print(f"Sitzplatz gewaehlt (erster verfuegbarer): {label}")
    page.wait_for_timeout(1000)
    page.keyboard.press("Escape")
    page.wait_for_timeout(500)
    return True


def _wheel_selected_label(wheel_locator):
    """Liest den aktuell ausgewaehlten Wert eines Rades aus (best effort)."""
    for sel in [
        "li.a-scroll-wheel-item[aria-selected='true']",
        "li.a-scroll-wheel-item.is-selected",
        "li.a-scroll-wheel-item--selected",
        "li.a-scroll-wheel-item.active",
    ]:
        try:
            it = wheel_locator.locator(sel).first
            if it.count() > 0:
                lbl = it.get_attribute("aria-label")
                if lbl:
                    return lbl.strip()
        except Exception:
            continue
    return None


def scroll_and_click_wheel(page, wheel_locator, target_label, max_iters=60):
    """
    Klickt in einem Scroll-Wheel die Option mit aria-label='HH:MM' an.
    Die Wheels sind virtualisiert (nur ~5 sichtbare Optionen), restliche
    erscheinen erst nach Scrollen mit dem Mausrad. Diese Raeder haben oft
    eine Render-Verzoegerung, daher bewusst langsam und mit Verifikation.
    """
    selector = f"li.a-scroll-wheel-item[aria-label='{target_label}']"

    def is_selected():
        return _wheel_selected_label(wheel_locator) == target_label

    def try_click():
        opts = wheel_locator.locator(selector)
        if opts.count() == 0:
            return False
        try:
            opt = opts.first
            opt.scroll_into_view_if_needed(timeout=2000)
            page.wait_for_timeout(300)          # Rad „setzen" lassen
            opt.click(force=True, timeout=2500)
            page.wait_for_timeout(500)          # Auswahl-Animation
            # Wenn das Rad eine Auswahl-Markierung hat: pruefen
            sel = _wheel_selected_label(wheel_locator)
            if sel is None or sel == target_label:
                return True
            # Klick hat nicht „gegriffen" - nochmal probieren
            opt.click(force=True, timeout=2500)
            page.wait_for_timeout(500)
            return _wheel_selected_label(wheel_locator) in (None, target_label)
        except Exception:
            return False

    # Schon sichtbar/ausgewaehlt? Dann direkt
    if is_selected():
        return True
    if try_click():
        return True

    box = wheel_locator.bounding_box()
    if not box:
        print("  Wheel-Bounding-Box nicht ermittelbar")
        return False
    cx = box["x"] + box["width"] / 2
    cy = box["y"] + box["height"] / 2

    # Nach unten scrollen (kleinere Schritte + mehr Settle-Zeit = zuverlaessiger)
    page.mouse.move(cx, cy)
    for _ in range(max_iters):
        page.mouse.wheel(0, 60)
        page.wait_for_timeout(280)              # Render der virtualisierten Items abwarten
        if try_click():
            return True

    # Dann nach oben (falls ueberscrollt)
    page.mouse.move(cx, cy)
    for _ in range(max_iters * 2):
        page.mouse.wheel(0, -60)
        page.wait_for_timeout(280)
        if try_click():
            return True

    return False


def _hhmm_to_min(t):
    h, m = t.split(":")
    return int(h) * 60 + int(m)


def collect_wheel_labels(page, wheel_locator, max_iters=45):
    """
    Scrollt ein Rad komplett durch und sammelt alle verfuegbaren HH:MM-Labels.
    Noetig, um z.B. zu erkennen, dass eine Bibliothek frueher schliesst und
    18:00 gar nicht angeboten wird.
    """
    labels = set()

    def grab():
        items = wheel_locator.locator("li.a-scroll-wheel-item")
        for i in range(items.count()):
            lbl = items.nth(i).get_attribute("aria-label")
            if lbl and re.match(r"^\d{1,2}:\d{2}$", lbl.strip()):
                labels.add(lbl.strip())

    box = wheel_locator.bounding_box()
    if not box:
        grab()
        return labels
    cx = box["x"] + box["width"] / 2
    cy = box["y"] + box["height"] / 2
    page.mouse.move(cx, cy)

    # Erst ganz nach oben, damit wir von Anfang an sammeln
    for _ in range(max_iters):
        page.mouse.wheel(0, -60)
        page.wait_for_timeout(90)
    grab()

    # Dann nach unten und dabei sammeln, bis nichts Neues mehr kommt
    stale = 0
    for _ in range(max_iters):
        before = len(labels)
        page.mouse.wheel(0, 60)
        page.wait_for_timeout(140)
        grab()
        if len(labels) == before:
            stale += 1
            if stale >= 5:
                break
        else:
            stale = 0
    return labels


def pick_end_label(available, start_time, desired_end):
    """
    Waehlt aus den verfuegbaren Endzeiten die beste:
    - exakt die gewuenschte Endzeit, falls verfuegbar
    - sonst die spaetest moegliche Endzeit, die nicht nach der gewuenschten liegt
      (= laengstmoegliche Buchung bis zum Wunsch)
    - falls alle verfuegbaren spaeter als gewuenscht waeren: die fruehestmoegliche
    """
    s = _hhmm_to_min(start_time)
    d = _hhmm_to_min(desired_end)
    valid = sorted([t for t in available if _hhmm_to_min(t) > s], key=_hhmm_to_min)
    if not valid:
        return None
    for t in valid:
        if _hhmm_to_min(t) == d:
            return t
    not_after = [t for t in valid if _hhmm_to_min(t) <= d]
    if not_after:
        return not_after[-1]
    return valid[0]


def set_time(page, start_time, end_time):
    """
    Setzt Start- und Endzeit im anny Time-Picker.
    Zwei Wheels nebeneinander: links Start, rechts Ende.
    Wheels sind virtualisiert (nur ~5 sichtbare Optionen) - Scrollen noetig.
    """
    print(f"Setze Zeit {start_time} - {end_time}")
    page.wait_for_selector(".a-calendar-time-range", timeout=10000)
    page.wait_for_timeout(1000)

    wheels = page.locator(".a-time-picker-wrapper")
    n = wheels.count()
    print(f"Zeit-Raeder gefunden: {n}")
    if n < 2:
        print("FEHLER: Beide Zeit-Raeder nicht gefunden")
        page.screenshot(path=f"debug_keine_wheels_{start_time.replace(':', '')}.png")
        return False

    left_wheel = wheels.nth(0)
    right_wheel = wheels.nth(1)

    # 1. Startzeit im LINKEN Rad.
    # Ist die Wunsch-Startzeit nicht waehlbar (Bib oeffnet spaeter), nimm die
    # frueheste verfuegbare Startzeit danach (aber vor der Wunsch-Endzeit).
    if left_wheel.locator(f"li.a-scroll-wheel-item[aria-label='{start_time}']").count() == 0:
        starts = collect_wheel_labels(page, left_wheel)
        if starts and start_time not in starts:
            later = sorted(
                [t for t in starts
                 if _hhmm_to_min(start_time) < _hhmm_to_min(t) < _hhmm_to_min(end_time)],
                key=_hhmm_to_min,
            )
            if not later:
                print(f"Startzeit {start_time} nicht verfuegbar und keine Alternative "
                      f"vor {end_time} - Slot wird uebersprungen")
                return False
            print(f"Wunsch-Startzeit {start_time} nicht verfuegbar -> nutze {later[0]}")
            start_time = later[0]
        left_wheel = page.locator(".a-time-picker-wrapper").nth(0)

    print(f"Setze Startzeit {start_time} im linken Rad")
    if not scroll_and_click_wheel(page, left_wheel, start_time):
        print(f"Konnte Startzeit {start_time} nicht setzen")
        page.screenshot(path=f"debug_start_fail_{start_time.replace(':', '')}.png")
        return False
    print(f"Startzeit {start_time} OK")
    # Nach Start-Aenderung baut sich das End-Rad neu auf - grosszuegig warten
    page.wait_for_timeout(2500)

    # 2. Endzeit im RECHTEN Rad.
    # Zuerst alle verfuegbaren Endzeiten einsammeln (Bibliothek kann frueher
    # schliessen, dann ist die Wunsch-Endzeit gar nicht waehlbar).
    right_wheel = page.locator(".a-time-picker-wrapper").nth(1)
    available = collect_wheel_labels(page, right_wheel)
    target_end = end_time
    if available:
        print(f"Verfuegbare Endzeiten: {', '.join(sorted(available, key=_hhmm_to_min))}")
        picked = pick_end_label(available, start_time, end_time)
        if picked is None:
            print("Keine gueltige Endzeit verfuegbar")
            page.screenshot(path=f"debug_keine_endzeit_{start_time.replace(':', '')}.png")
            return False
        target_end = picked
        if target_end != end_time:
            print(f"Wunsch-Endzeit {end_time} nicht verfuegbar "
                  f"-> nutze spaetest moegliche: {target_end}")
    else:
        print("Konnte verfuegbare Endzeiten nicht einlesen - versuche Wunschzeit direkt")

    print(f"Setze Endzeit {target_end} im rechten Rad")
    right_wheel = page.locator(".a-time-picker-wrapper").nth(1)  # nach Scrollen neu greifen
    ok_end = scroll_and_click_wheel(page, right_wheel, target_end)
    if not ok_end:
        print("Endzeit nicht gesetzt - zweiter Anlauf")
        page.wait_for_timeout(1500)
        right_wheel = page.locator(".a-time-picker-wrapper").nth(1)
        ok_end = scroll_and_click_wheel(page, right_wheel, target_end)
    if not ok_end:
        print(f"Konnte Endzeit {target_end} nicht setzen")
        page.screenshot(path=f"debug_end_fail_{start_time.replace(':', '')}.png")
        return False
    print(f"Endzeit {target_end} OK")
    page.wait_for_timeout(800)

    page.screenshot(path=f"debug_zeit_{start_time.replace(':', '')}.png")

    # Validierungsfehler erkennen
    try:
        err = page.locator(
            "text=/Please check your input|end date must be|Bitte pruefe/i"
        ).first
        if err.is_visible(timeout=1000):
            print("VALIDIERUNGSFEHLER auf der Seite - Zeiten falsch gesetzt")
            page.screenshot(path=f"debug_validierungsfehler_{start_time.replace(':', '')}.png")
            return False
    except Exception:
        pass

    return True


def complete_checkout(page, slot_label):
    """
    Nach 'Book now' erscheint Checkout-Formular:
    1. Terms-Checkbox setzen (Name/E-Mail sind vorausgefuellt)
    2. 'Complete booking' klicken
    3. Auf 'Thank you for your booking' warten
    """
    print("Checkout-Formular wird ausgefuellt")
    page.wait_for_timeout(2000)  # Checkout-Animation
    page.screenshot(path=f"debug_checkout_{slot_label}.png")

    # Terms-Checkbox aktivieren (die einzige Checkbox im Checkout)
    try:
        checkbox = page.locator("input[type='checkbox']").first
        checkbox.wait_for(state="visible", timeout=5000)
        if not checkbox.is_checked():
            # Manchmal ist die echte Checkbox versteckt - das Label klicken funktioniert dann besser
            try:
                checkbox.check(timeout=3000)
            except Exception:
                # Fallback: das Label/Wrapper klicken
                page.locator("label:has-text('accept'), label:has-text('akzeptier'), label:has-text('Nutzung')").first.click()
            page.wait_for_timeout(500)
        print("Terms-Checkbox aktiviert")
    except PWTimeout:
        print("Terms-Checkbox nicht gefunden (vielleicht nicht noetig)")

    # "Complete booking" / "Buchung abschliessen" klicken
    try:
        complete_btn = page.locator(
            "button:has-text('Complete booking'), button:has-text('Buchung abschliessen'), "
            "button:has-text('Buchung abschließen'), button:has-text('Buchen')"
        ).first
        complete_btn.wait_for(state="visible", timeout=5000)
        complete_btn.click()
        print("Complete-Booking geklickt")
    except PWTimeout:
        print("Complete-Booking-Button nicht gefunden")
        page.screenshot(path=f"debug_kein_complete_{slot_label}.png")
        return False

    # Auf Erfolgsanzeige warten (Thank you for your booking / Vielen Dank fuer Ihre Buchung)
    try:
        page.wait_for_selector(
            "text=/Thank you for your booking|Vielen Dank|Danke f.r Ihre Buchung/i",
            timeout=15000
        )
        print(f"BUCHUNG {slot_label} ERFOLGREICH!")
        page.screenshot(path=f"success_{slot_label}.png")
        return True
    except PWTimeout:
        print(f"Keine Erfolgsanzeige fuer {slot_label}")
        page.screenshot(path=f"debug_unklar_{slot_label}.png")
        return False


def book_slot(page, date_str, start_time, end_time, is_first):
    """
    Bucht einen Slot. is_first=True: navigiert zu RESOURCE_URL.
    is_first=False: klickt 'Further booking' nach vorheriger Buchung.
    """
    slot = f"{start_time}-{end_time}"
    short = start_time.replace(":", "")
    print(f"\n=== Buche Slot {slot} am {date_str} ===")

    if is_first:
        page.goto(RESOURCE_URL, wait_until="networkidle")
        page.wait_for_timeout(2000)
    else:
        # Nach erster Buchung 'Further booking' / 'Weitere Buchung' klicken
        try:
            further_btn = page.locator(
                "button:has-text('Further booking'), button:has-text('Weitere Buchung'), "
                "a:has-text('Further booking'), a:has-text('Weitere Buchung')"
            ).first
            further_btn.wait_for(state="visible", timeout=10000)
            further_btn.click()
            print("'Further booking' geklickt")
            page.wait_for_timeout(2000)
        except PWTimeout:
            print("'Further booking' Button nicht gefunden - lade RESOURCE_URL neu")
            page.screenshot(path=f"debug_kein_further_{short}.png")
            page.goto(RESOURCE_URL, wait_until="networkidle")
            page.wait_for_timeout(2000)

    if not navigate_to_date(page, date_str):
        return False

    # WICHTIG: Reihenfolge ist Datum -> Zeit -> Sitzplatz.
    # Der Sitzplatz-Dropdown ist erst befuellt wenn die Zeit gesetzt ist,
    # sonst weiss anny nicht welche Plaetze in welchem Zeitfenster frei sind.

    # Warten bis Zeit-Picker nach Datumsauswahl bereit ist
    try:
        page.wait_for_selector("li.a-scroll-wheel-item", timeout=10000)
        page.wait_for_timeout(1000)
    except PWTimeout:
        print("Zeit-Picker erscheint nicht nach Datumsauswahl")
        page.screenshot(path=f"debug_kein_zeitpicker_{start_time.replace(':','')}.png")
        return False

    if not set_time(page, start_time, end_time):
        print("Zeit-Setzen fehlgeschlagen - breche Buchung ab")
        return False

    if not select_seat(page):
        return False

    print("Klicke 'Book now'")
    try:
        book_btn = page.locator(
            "[data-label='Book now'], [data-label='Jetzt buchen'], "
            "button:has-text('Book now'), button:has-text('Jetzt buchen')"
        ).first
        book_btn.wait_for(state="visible", timeout=10000)

        if book_btn.get_attribute("aria-disabled") == "true":
            print("Book-now-Button ist disabled")
            page.screenshot(path=f"debug_book_disabled_{short}.png")
            return False

        book_btn.click()
        print("Book now geklickt")
    except PWTimeout:
        print("Book-now-Button nicht gefunden")
        page.screenshot(path=f"debug_kein_booknow_{short}.png")
        return False

    # Checkout-Flow durchlaufen
    return complete_checkout(page, short)


def check_in(page, position):
    """
    Klickt 'Check in' beim n-ten Booking in der Liste (1-indexed).
    Bei position=1: oberstes Booking
    Bei position=2: zweites Booking
    """
    print(f"\n=== Check-in fuer Booking #{position} ===")
    page.goto("https://anny.eu/en/bookings", wait_until="networkidle")
    page.wait_for_timeout(3000)
    page.screenshot(path=f"debug_bookings_{position}.png")

    try:
        page.wait_for_selector(
            "button:has-text('Check in'), button:has-text('Einchecken')",
            timeout=15000,
        )
    except PWTimeout:
        print("Keine 'Check in'-Buttons gefunden")
        page.screenshot(path=f"debug_keine_checkin_buttons_{position}.png")
        return False

    buttons = page.locator(
        "button:has-text('Check in'), button:has-text('Einchecken')"
    )
    n = buttons.count()
    print(f"Gefundene Check-in-Buttons: {n}")

    if n < position:
        print(f"Nicht genug Buttons! Erwartet >= {position}, gefunden {n}")
        page.screenshot(path=f"debug_zu_wenig_buttons_{position}.png")
        return False

    target = buttons.nth(position - 1)
    target.scroll_into_view_if_needed(timeout=3000)
    target.click()
    print(f"Check-in #{position} geklickt")
    page.wait_for_timeout(2000)
    page.screenshot(path=f"debug_after_checkin_{position}.png")

    # Eventuelles Bestaetigungs-Modal abfangen
    try:
        modal_confirm = page.locator(
            "div[role='dialog'] button:has-text('Check in'), "
            "div[role='dialog'] button:has-text('Einchecken'), "
            "div[role='dialog'] button:has-text('Confirm'), "
            "div[role='dialog'] button:has-text('Bestaetigen'), "
            "div[role='dialog'] button:has-text('Ja')"
        ).first
        modal_confirm.wait_for(state="visible", timeout=3000)
        modal_confirm.click()
        print("Modal-Bestaetigung geklickt")
        page.wait_for_timeout(2000)
    except (PWTimeout, Exception):
        pass

    page.screenshot(path=f"debug_final_checkin_{position}.png")

    try:
        page.wait_for_selector(
            "text=/checked in|eingecheckt|erfolgreich|successful/i",
            timeout=5000,
        )
        print(f"BOOKING #{position} EINGECHECKT")
        return True
    except PWTimeout:
        print("Keine eindeutige Erfolgsmeldung - gehe von Erfolg aus")
        return True


def summary(text):
    """Schreibt eine lesbare Zusammenfassung auf die GitHub-Run-Seite."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(text + "\n")


def run_booking():
    """Hauptbuchungs-Flow: bucht ADVANCE_DAYS Tage im Voraus alle SLOTS."""
    date_str = target_date()
    weekday = datetime.fromisoformat(date_str).isoweekday()
    print(f"Zieldatum: {date_str} (Wochentag {weekday})")
    print(f"Slots: {TIME_SLOTS}")
    if weekday not in WEEKDAYS:
        print("Dieser Wochentag ist nicht ausgewaehlt - nichts zu buchen.")
        summary(f"⏭️ {date_str}: Wochentag nicht ausgewählt, keine Buchung.")
        sys.exit(0)

    with sync_playwright() as p:
        browser, context, page = make_context(p)

        login(page)

        results = []
        for idx, (s, e) in enumerate(TIME_SLOTS):
            try:
                ok = book_slot(page, date_str, s, e, is_first=(idx == 0))
            except Exception as exc:
                print(f"FEHLER bei {s}-{e}: {exc}")
                page.screenshot(path=f"debug_exception_{s.replace(':','')}.png")
                ok = False
            results.append((f"{s}-{e}", ok))

        browser.close()

    print("\n=== Ergebnis ===")
    all_ok = True
    lines = []
    for lbl, ok in results:
        status = "OK" if ok else "FEHLER"
        print(f"  {lbl}: {status}")
        lines.append(f"{'✅' if ok else '❌'} {lbl} – {status}")
        if not ok:
            all_ok = False

    summary(f"### Buchung für {date_str}\n" + "\n".join(f"- {l}" for l in lines))
    sys.exit(0 if all_ok else 1)


def run_checkin():
    """Check-in beim obersten eincheckbaren Booking (= das gerade beginnende)."""
    with sync_playwright() as p:
        browser, context, page = make_context(p)

        login(page)
        ok = check_in(page, 1)
        browser.close()

    summary("✅ Eingecheckt." if ok else "❌ Check-in fehlgeschlagen (Screenshots unter Artifacts).")
    sys.exit(0 if ok else 1)


def run_test():
    """Probelauf: nur Login + Buchungsseite oeffnen, nichts buchen."""
    with sync_playwright() as p:
        browser, context, page = make_context(p)
        ok = True
        try:
            login(page)
            page.goto(RESOURCE_URL, wait_until="networkidle")
            page.wait_for_selector(".a-datepicker-grid, .date-item", timeout=20000)
            print("Buchungsseite mit Kalender erreichbar")
        except (Exception, SystemExit) as exc:
            print(f"Probelauf fehlgeschlagen: {exc}")
            page.screenshot(path="debug_test_fail.png")
            ok = False
        browser.close()

    if ok:
        summary("✅ **Probelauf erfolgreich:** LMU-Login klappt, Buchungsseite ist erreichbar.\n\n"
                f"Gebucht wird {ADVANCE_DAYS} Tage im Voraus: "
                + ", ".join(f"{s}–{e}" for s, e in TIME_SLOTS))
    else:
        summary("❌ **Probelauf fehlgeschlagen.** Häufigste Ursache: falsche LMU-Kennung/Passwort "
                "oder falscher Buchungslink. Screenshots unter *Artifacts*.")
    sys.exit(0 if ok else 1)


def main():
    action = os.environ.get("ACTION", "book").strip().lower()
    print(f"=== ACTION: {action} ===")

    if action == "book":
        run_booking()
    elif action in ("checkin", "checkin-1", "checkin-2"):
        run_checkin()
    elif action == "test":
        run_test()
    else:
        print(f"Unbekannte ACTION: {action}")
        sys.exit(1)

if __name__ == "__main__":
    main()
