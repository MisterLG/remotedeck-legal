# RemoteDeck Connect — Fernbedienungs-Schnittstelle für Anki
# Copyright (C) 2026 Lukas Gatzen
#
# Freie Software unter der GNU Affero General Public License, Fassung 3 oder
# später. Dieselbe Lizenz wie Anki selbst, in dessen Prozess dieses Add-on
# läuft. Es gibt keine Gewährleistung. Der Lizenztext liegt als LICENSE bei
# und unter <https://www.gnu.org/licenses/>.

"""HTTP-Schnittstelle für die iPhone-App RemoteDeck.

Bewusst schmal gehalten: Es gibt genau die Befehle, die eine Fernbedienung
braucht. Anders als eine allgemeine Automatisierungsschnittstelle kann hier
nichts gelöscht, angelegt oder ausgelesen werden — wer den Schlüssel kennt,
kann Karten aufdecken und bewerten, mehr nicht.

Alle Zugriffe auf die Sammlung laufen über Ankis Hauptthread; der HTTP-Thread
wartet auf das Ergebnis.
"""

import json
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import aqt

#: Zeitpunkt der letzten Anfrage vom iPhone. Wird im Kopplungsfenster
#: angezeigt, damit man beim Einrichten sieht, ob das Telefon durchkommt.
#: Bewusst nur eine Uhrzeit — keine Adressen, keine Befehle, kein Verlauf.
LAST_SEEN = None
_seen_lock = threading.Lock()


def _touch():
    global LAST_SEEN
    with _seen_lock:
        LAST_SEEN = time.strftime("%H:%M:%S")


def last_seen():
    with _seen_lock:
        return LAST_SEEN

PROTOCOL_VERSION = 1
_MAIN_THREAD_TIMEOUT = 10


class AnkiError(Exception):
    """Fachlicher Fehler, der als Klartext an die App zurückgeht."""


def _on_main(func):
    """Führt ``func`` im Hauptthread aus und reicht das Ergebnis durch.

    Anki verlangt, dass die Sammlung nur dort angefasst wird. Der HTTP-Thread
    blockiert währenddessen — die Aufrufe sind kurz, und die App wartet ohnehin
    nicht auf die Antwort, bevor sie ihre Anzeige umschaltet.
    """
    outcome = {}
    finished = threading.Event()

    def runner():
        try:
            outcome["value"] = func()
        except Exception as error:  # noqa: BLE001 — geht als Meldung zur App
            outcome["error"] = error
        finally:
            finished.set()

    aqt.mw.taskman.run_on_main(runner)

    if not finished.wait(timeout=_MAIN_THREAD_TIMEOUT):
        raise AnkiError("Anki reagiert nicht. Ist dort ein Fenster offen?")
    if "error" in outcome:
        raise outcome["error"]
    return outcome.get("value")


# ---------------------------------------------------------------- Anki-Zugriff

def _reviewer():
    reviewer = aqt.mw.reviewer
    if reviewer is None:
        raise AnkiError("Kein Lernbereich verfügbar")
    return reviewer


def _review_active():
    return aqt.mw.state == "review" and _reviewer().card is not None


def _require_review():
    if not _review_active():
        raise AnkiError("Es läuft gerade keine Lernsitzung")


#: Der Standardstapel, den jede Anki-Sammlung besitzt.
DEFAULT_DECK_ID = 1


def _decks():
    """Stapelnamen in Ankis eigener Reihenfolge.

    Bewusst unsortiert: Python ordnet nach Zeichencodes, wodurch Umlaute hinter
    „Z“ landen — „Öffentliches Recht“ stünde am Ende der Liste. Die App
    sortiert stattdessen sprachbewusst.

    Der leere Standardstapel fliegt raus, weil Anki ihn in seiner eigenen
    Liste ebenfalls verbirgt. Sonst stünde in der App ein Stapel, den der
    Nutzer am Rechner nie gesehen hat.
    """
    decks = list(aqt.mw.col.decks.all_names_and_ids())
    if _default_deck_is_hidden(decks):
        decks = [deck for deck in decks if deck.id != DEFAULT_DECK_ID]
    return decks


def _default_deck_is_hidden(decks):
    """Anki blendet den Standardstapel aus, wenn er leer ist und keine
    Unterstapel hat. Dieselbe Bedingung bilden wir hier nach."""
    default = next((d for d in decks if d.id == DEFAULT_DECK_ID), None)
    if default is None:
        return False

    prefix = default.name + "::"
    if any(deck.name.startswith(prefix) for deck in decks):
        return False

    # Auch Karten zählen, die nur vorübergehend in einem Filterstapel liegen
    # (odid verweist dann auf den ursprünglichen Stapel).
    count = aqt.mw.col.db.scalar(
        "select count() from cards where did = ? or odid = ?",
        DEFAULT_DECK_ID, DEFAULT_DECK_ID) or 0
    return count == 0


def _card_state():
    """Zustand der aktuellen Karte — ohne jeden Karteninhalt.

    Frage und Antwort bleiben bewusst auf dem Rechner. Übertragen wird nur,
    was die Fernbedienung zum Aufbau ihrer Tasten braucht.
    """
    _require_review()
    reviewer = _reviewer()
    card = reviewer.card
    buttons = reviewer._answerButtonList()

    return {
        "cardId": card.id,
        "buttons": [b[0] for b in buttons],
        "nextReviews": [
            aqt.mw.col.sched.nextIvlStr(card, b[0], True) for b in buttons
        ],
        # Der entscheidende Vorteil gegenüber einer allgemeinen Schnittstelle:
        # Die App muss nicht raten, ob die Antwort schon sichtbar ist.
        "answerShown": reviewer.state == "answer",
        "deckName": aqt.mw.col.decks.current()["name"],
    }


def _start_review(deck_name):
    deck = aqt.mw.col.decks.by_name(deck_name)
    if deck is None:
        raise AnkiError("Stapel nicht gefunden: %s" % deck_name)

    aqt.mw.col.decks.select(deck["id"])
    # Der Rechner steht durch `showOverview` in aller Regel schon hier; der
    # Aufruf schadet nicht und fängt den Fall ab, dass direkt gestartet wird.
    if aqt.mw.state != "overview":
        aqt.mw.onOverview()
    aqt.mw.moveToState("review")
    return True


def _show_overview(deck_name):
    """Stapelübersicht auf dem Rechner zeigen und die Zahlen zurückgeben.

    Der Zwischenschritt bleibt bewusst erhalten: Auf dem Rechner ist er
    gewohnt, und auf dem iPhone gibt er dir die Gelegenheit zu sehen, was
    ansteht, bevor die erste Karte kommt.
    """
    deck = aqt.mw.col.decks.by_name(deck_name)
    if deck is None:
        raise AnkiError("Stapel nicht gefunden: %s" % deck_name)

    aqt.mw.col.decks.select(deck["id"])
    aqt.mw.onOverview()

    # counts() bezieht sich auf den gerade gewählten Stapel samt Unterstapeln.
    new, learning, review = aqt.mw.col.sched.counts()
    return {
        "deckName": deck_name,
        "new": new,
        "learning": learning,
        "review": review,
    }


def _show_deck_list():
    """Zurück zur Stapelübersicht mit allen Stapeln.

    Gegenstück zu „Weiter“ nach der Auswertung: Das iPhone zeigt dann wieder
    die Stapelauswahl, und der Rechner soll dasselbe tun, statt auf der
    Übersicht eines einzelnen Stapels stehen zu bleiben.
    """
    aqt.mw.moveToState("deckBrowser")
    return True


def _end_review():
    """Zurück zur Stapelübersicht — sonst bliebe auf dem Rechner eine
    aufgedeckte Karte stehen, nachdem am iPhone beendet wurde."""
    aqt.mw.onOverview()
    return True


def _status():
    """Was zeigt Anki gerade an?

    Damit kann das iPhone dem Rechner folgen, statt nur ihn zu steuern: Wer am
    Rechner einen Stapel anklickt, soll ihn auf dem iPhone geöffnet vorfinden.
    Ohne das läuft die Fernbedienung dem, was auf dem Bildschirm steht,
    hinterher.

    Bewusst schlank und ohne Karteninhalt — dieselbe Zurückhaltung wie überall
    sonst.
    """
    state = aqt.mw.state
    deck = aqt.mw.col.decks.current()["name"]
    new, learning, review = aqt.mw.col.sched.counts()
    return {
        "state": state,          # deckBrowser | overview | review
        "deckName": deck,
        "new": new,
        "learning": learning,
        "review": review,
    }


def _show_answer():
    _require_review()
    if _reviewer().state != "answer":
        _reviewer()._showAnswer()
    return True


def _answer(ease):
    _require_review()
    reviewer = _reviewer()
    if reviewer.state != "answer":
        raise AnkiError("Die Antwort ist noch nicht aufgedeckt")
    if ease <= 0 or ease > aqt.mw.col.sched.answerButtons(reviewer.card):
        raise AnkiError("Ungültige Bewertung: %s" % ease)
    reviewer._answerCard(ease)
    return True


def _undo():
    aqt.mw.undo()
    return True


def _reviewed_today():
    """Heute gelernte Karten. Der Tageswechsel richtet sich nach Ankis
    eigener Grenze, nicht nach Mitternacht."""
    cutoff = (aqt.mw.col.sched.dayCutoff - 86400) * 1000
    return aqt.mw.col.db.scalar(
        "select count() from revlog where id > ?", cutoff) or 0


# ------------------------------------------------------------------- Befehle

def _handle(action, params):
    if action == "hello":
        return {
            "protocol": PROTOCOL_VERSION,
            "app": "RemoteDeck Connect",
            "name": socket.gethostname().replace(".local", ""),
            "reviewActive": _on_main(_review_active),
        }
    if action == "decks":
        return [d.name for d in _on_main(_decks)]
    if action == "showOverview":
        return _on_main(lambda: _show_overview(params["deck"]))
    if action == "startReview":
        return _on_main(lambda: _start_review(params["deck"]))
    if action == "endReview":
        return _on_main(_end_review)
    if action == "showDeckList":
        return _on_main(_show_deck_list)
    if action == "currentCard":
        return _on_main(_card_state)
    if action == "showAnswer":
        return _on_main(_show_answer)
    if action == "answer":
        return _on_main(lambda: _answer(int(params["ease"])))
    if action == "undo":
        return _on_main(_undo)
    if action == "status":
        return _on_main(_status)
    if action == "reviewedToday":
        return _on_main(_reviewed_today)
    raise AnkiError("Unbekannter Befehl: %s" % action)


# -------------------------------------------------------------------- Server

class _Handler(BaseHTTPRequestHandler):
    server_version = "RemoteDeckConnect/1"

    # Zugriffe nicht in Ankis Log schreiben — das wären bei laufender Sitzung
    # mehrere Zeilen pro Sekunde.
    def log_message(self, *args):
        pass

    def _reply(self, payload, status=200):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
            request = json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            self._reply({"error": "Anfrage nicht lesbar"}, 400)
            return

        # Schlüssel prüfen, bevor irgendetwas passiert. Er wird beim ersten
        # Start erzeugt und steckt im QR-Code — es gibt keinen ungeschützten
        # Betrieb, auch nicht versehentlich.
        action = request.get("action", "")

        if request.get("key") != self.server.remotedeck_token:
            self._reply({"error": "Falscher oder fehlender Schlüssel"}, 403)
            return

        try:
            result = _handle(action, request.get("params") or {})
            _touch()
            self._reply({"result": result, "error": None})
        except AnkiError as error:
            self._reply({"result": None, "error": str(error)})
        except Exception as error:  # noqa: BLE001
            self._reply({"result": None, "error": "Unerwarteter Fehler: %s" % error})


class BonjourAdvertiser:
    """Meldet den Dienst per Bonjour an, damit das iPhone ihn findet.

    ## Warum Bonjour und kein eigener Rundruf
    iOS verbietet Apps seit iOS 14 das Senden von Broadcast- und
    Multicast-Paketen, sofern Apple dafür nicht eigens eine Genehmigung
    erteilt. Ein selbstgebauter „wer ist da?"-Ruf scheitert auf echten Geräten
    also lautlos. Bonjour ist von dieser Sperre ausgenommen, sofern die App den
    Diensttyp deklariert — es ist der Weg, den Apple dafür vorsieht, und
    derselbe, über den etwa Keynote seine Fernbedienung findet.

    Angemeldet wird über `dns-sd`, das macOS mitbringt. Das erspart eine
    Fremdbibliothek für mDNS, die es für Ankis Python nicht als reines
    Python-Paket gibt.
    """

    SERVICE_TYPE = "_remotedeck._tcp"

    def __init__(self, port):
        self._port = port
        self._process = None

    def start(self):
        if self._process is not None:
            return
        name = "RemoteDeck auf %s" % socket.gethostname().replace(".local", "")
        try:
            self._process = subprocess.Popen(
                ["dns-sd", "-R", name, self.SERVICE_TYPE, "local", str(self._port)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, FileNotFoundError):
            # Auf Systemen ohne Bonjour bleibt der Weg über die Adresse im
            # Kopplungscode; die App kommt damit weiterhin zurecht.
            self._process = None

    def stop(self):
        if self._process is None:
            return
        self._process.terminate()
        try:
            self._process.wait(timeout=2)
        except Exception:
            self._process.kill()
        self._process = None

    @property
    def is_running(self):
        return self._process is not None and self._process.poll() is None


class RemoteDeckServer:
    """Lauscht im lokalen Netz, solange Anki läuft."""

    def __init__(self, token, port):
        self._token = token
        self._port = port
        self._httpd = None
        self._thread = None
        self._bonjour = BonjourAdvertiser(port)
        self.last_seen = None

    def start(self):
        if self._httpd is not None:
            return
        # 0.0.0.0 ist hier richtig voreingestellt — genau die Handarbeit, die
        # den Nutzern bei allgemeinen Schnittstellen abverlangt wird.
        self._httpd = ThreadingHTTPServer(("0.0.0.0", self._port), _Handler)
        self._httpd.remotedeck_token = self._token
        self._httpd.daemon_threads = True
        self._thread = threading.Thread(target=self._httpd.serve_forever,
                                        daemon=True)
        self._thread.start()
        self._bonjour.start()

    def ensure_bonjour(self):
        """Meldet den Dienst neu an, falls der Anmeldeprozess gestorben ist.

        Wird beim Öffnen des Kopplungsfensters aufgerufen: Genau dort merkt
        man es sofort, wenn der Dienst nicht mehr sichtbar ist.
        """
        if not self._bonjour.is_running:
            self._bonjour.stop()
            self._bonjour.start()

    def stop(self):
        self._bonjour.stop()
        if self._httpd is None:
            return
        self._httpd.shutdown()
        self._httpd.server_close()
        self._httpd = None

    @property
    def port(self):
        return self._port
