# RemoteDeck Connect — Fernbedienungs-Schnittstelle für Anki
# Copyright (C) 2026 Lukas Gatzen
#
# Freie Software unter der GNU Affero General Public License, Fassung 3 oder
# später. Dieselbe Lizenz wie Anki selbst, in dessen Prozess dieses Add-on
# läuft. Es gibt keine Gewährleistung. Der Lizenztext liegt als LICENSE bei
# und unter <https://www.gnu.org/licenses/>.

"""RemoteDeck Connect — verbindet Anki mit der iPhone-App RemoteDeck.

Das Add-on startet mit Anki einen kleinen Server im lokalen Netz und zeigt auf
Wunsch einen QR-Code. Das iPhone scannt ihn und hat damit Adresse, Port und
Schlüssel — es gibt nichts von Hand einzutragen.
"""

import json
import os
import urllib.parse
import secrets
import socket

import aqt
from aqt.qt import (QDialog, QGuiApplication, QImage, QLabel, QPainter,
                    QPixmap, QPushButton, Qt, QTimer, QVBoxLayout, qconnect)
from aqt.utils import tooltip

from . import server as server_module
from .server import RemoteDeckServer

# Eigener Port, damit es keine Kollision mit anderen Add-ons gibt.
DEFAULT_PORT = 8766

_server = None


# ------------------------------------------------------------- Einstellungen

def _config_path():
    return os.path.join(os.path.dirname(__file__), "user_files", "config.json")


def _load_config():
    """Schlüssel und Port; beim ersten Start wird ein Schlüssel erzeugt.

    Es gibt bewusst keinen Betrieb ohne Schlüssel — auch nicht als Voreinstellung.
    """
    path = _config_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)

    config = {}
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as handle:
                config = json.load(handle)
        except Exception:
            config = {}

    changed = False
    if not config.get("token"):
        # 160 Bit Zufall, als URL-taugliche Zeichenkette.
        config["token"] = secrets.token_urlsafe(20)
        changed = True
    if not config.get("port"):
        config["port"] = DEFAULT_PORT
        changed = True

    if changed:
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(config, handle, indent=2)

    return config


def _local_addresses():
    """Adressen, unter denen der Rechner im Netz erreichbar sein sollte.

    Ermittelt über eine Testverbindung nach außen — das liefert zuverlässig die
    Adresse der tatsächlich benutzten Schnittstelle, ohne dass Pakete fließen.
    """
    addresses = []
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("192.0.2.1", 9))  # reservierter Testbereich, kein Verkehr
        addresses.append(probe.getsockname()[0])
    except Exception:
        pass
    finally:
        probe.close()

    # Zusaetzlich alle Adressen aller Schnittstellen. Wichtig fuer Rechner,
    # die gleichzeitig im WLAN und am iPhone haengen, und fuer Leitungen per
    # Kabel oder Bluetooth, deren Adressen ausserhalb der ueblichen privaten
    # Bereiche liegen (etwa 192.0.0.2).
    try:
        import subprocess
        out = subprocess.run(["ifconfig"], capture_output=True, text=True,
                             timeout=3).stdout
        for line in out.splitlines():
            line = line.strip()
            if not line.startswith("inet "):
                continue
            candidate = line.split()[1]
            if candidate.startswith("127.") or candidate.startswith("169.254."):
                continue
            if candidate not in addresses:
                addresses.append(candidate)
    except Exception:
        pass

    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            address = info[4][0]
            if address not in addresses and not address.startswith("127."):
                addresses.append(address)
    except Exception:
        pass

    return addresses


def _pairing_url(host, port, token, addresses=None):
    """Baut den Inhalt des Kopplungscodes.

    Entscheidend ist der Schlüssel — er wird genau einmal ausgetauscht.
    Der Rechnername dient der Anzeige („Verbunden mit …"). Die Adressen sind
    nur ein Notnagel: Sie veralten bei jedem Netzwechsel; neuere App-Fassungen
    finden den Rechner stattdessen selbst per Bonjour.
    """
    name = urllib.parse.quote(socket.gethostname().replace(".local", ""))
    url = "remotedeck://pair?key=%s&port=%d&host=%s&name=%s" % (
        token, port, host, name)
    if addresses and len(addresses) > 1:
        url += "&hosts=" + ",".join(addresses)
    return url


# -------------------------------------------------------------- QR-Darstellung

def _qr_pixmap(data, size=260):
    """Zeichnet den QR-Code selbst, ohne Bildbibliothek.

    ``segno`` liefert die Matrix, gemalt wird mit Qt — das erspart uns
    Pillow und damit eine schwergewichtige Abhängigkeit im Add-on.
    """
    from .vendor import segno

    code = segno.make(data, error="m")
    matrix = [list(row) for row in code.matrix]
    modules = len(matrix)
    quiet = 2
    total = modules + 2 * quiet
    scale = max(1, size // total)

    image = QImage(total * scale, total * scale, QImage.Format.Format_RGB32)
    image.fill(Qt.GlobalColor.white)

    painter = QPainter(image)
    painter.setBrush(Qt.GlobalColor.black)
    painter.setPen(Qt.PenStyle.NoPen)
    for y, row in enumerate(matrix):
        for x, value in enumerate(row):
            if value:
                painter.drawRect((x + quiet) * scale, (y + quiet) * scale,
                                 scale, scale)
    painter.end()

    return QPixmap.fromImage(image)


class PairingDialog(QDialog):
    """Zeigt den QR-Code und, als Ausweichweg, die Angaben im Klartext."""

    def __init__(self, parent, host, port, token, addresses=None):
        super().__init__(parent)
        self.setWindowTitle("RemoteDeck verbinden")
        self._url = _pairing_url(host, port, token, addresses)

        layout = QVBoxLayout(self)
        layout.setSpacing(12)

        intro = QLabel("Scanne diesen Code mit RemoteDeck auf deinem iPhone.")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        # Schlägt das Zeichnen fehl, bleibt das Fenster trotzdem brauchbar:
        # Darunter stehen dieselben Angaben im Klartext. Ein Absturz hier
        # nähme dem Nutzer auch diesen Ausweg — und zwar mit einer
        # Fehlermeldung statt eines Fensters.
        qr = QLabel()
        try:
            qr.setPixmap(_qr_pixmap(self._url))
        except Exception:
            qr.setText("QR-Code lässt sich nicht anzeigen —\n"
                       "bitte die Angaben unten von Hand eintragen.")
            qr.setStyleSheet("color: gray;")
        qr.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(qr)

        details = QLabel(
            "Falls die Kamera nicht geht, trage in der App von Hand ein:\n\n"
            "Adresse: %s\nPort: %d\nSchlüssel: %s"
            % (", ".join(addresses or [host]), port, token))
        details.setWordWrap(True)
        details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(details)

        copy_button = QPushButton("Schlüssel kopieren")
        qconnect(copy_button.clicked, self._copy_token)
        layout.addWidget(copy_button)

        hint = QLabel(
            "Beim ersten Verbindungsversuch fragt dein Rechner eventuell, ob Anki "
            "eingehende Verbindungen annehmen darf — das muss erlaubt werden.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: gray;")
        layout.addWidget(hint)

        # Rückmeldung beim Einrichten: Ohne sie weiß man nicht, ob das Telefon
        # überhaupt ankommt — man sieht nur, dass nichts passiert.
        self._status = QLabel()
        self._status.setStyleSheet("color: gray;")
        layout.addWidget(self._status)

        self._timer = QTimer(self)
        qconnect(self._timer.timeout, self._refresh_status)
        self._timer.start(1000)
        self._refresh_status()

        self._token = token

    def closeEvent(self, event):
        """Hält den Zeitgeber an.

        Ohne das lief er weiter, auch wenn das Fenster längst zu war: Der
        Dialog hängt als Kind am Hauptfenster und wird nicht abgeräumt, also
        tickte bei jedem erneuten Öffnen ein weiterer Zeitgeber mit — einmal
        pro Sekunde, für den Rest der Sitzung.
        """
        self._timer.stop()
        super().closeEvent(event)

    def showEvent(self, event):
        # Beim Wiederöffnen desselben Fensters muss er wieder anlaufen.
        super().showEvent(event)
        if not self._timer.isActive():
            self._timer.start(1000)
        self._refresh_status()

    def _refresh_status(self):
        seen = server_module.last_seen()
        self._status.setText(
            "Zuletzt vom iPhone erreicht: %s" % seen if seen
            else "Warte auf das iPhone …")

    def _copy_token(self):
        QGuiApplication.clipboard().setText(self._token)
        tooltip("Schlüssel kopiert", parent=self)


#: Referenz aufs offene Fenster, sonst räumt Python es sofort wieder ab.
_pairing_dialog = None


def show_pairing():
    """Zeigt das Kopplungsfenster — bewusst **nicht** modal.

    Ein modaler Dialog blockiert Ankis Hauptthread. Da alle Befehle der App
    genau dort ausgeführt werden, stünde die Fernbedienung still, solange das
    Fenster offen ist — und offen ist es genau dann, wenn man gerade scannt.
    """
    global _pairing_dialog

    config = _load_config()
    if _server is not None:
        _server.ensure_bonjour()
    addresses = _local_addresses()
    if not addresses:
        tooltip("Keine Netzwerkadresse gefunden. Ist der Rechner im WLAN?")
        return

    if _pairing_dialog is not None:
        _pairing_dialog.close()

    _pairing_dialog = PairingDialog(aqt.mw, addresses[0],
                                    config["port"], config["token"], addresses)
    _pairing_dialog.setModal(False)
    _pairing_dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
    _pairing_dialog.show()
    _pairing_dialog.raise_()
    _pairing_dialog.activateWindow()


# ------------------------------------------------------------------- Aufbau

#: Wo „RemoteDeck Bridge“ liegt, wenn sie installiert ist.
BRIDGE_PATH = "/Applications/RemoteDeck Bridge.app"
#: Kennung des Brücken-Programms, um es wiederzuerkennen.
BRIDGE_BUNDLE_ID = "com.lukasgatzen.remotedeck.bridge"


def _start_bridge():
    """Startet die Bluetooth-Brücke mit, falls sie installiert ist.

    Damit muss niemand daran denken: Anki auf, Brücke läuft; Anki zu, Brücke
    ist weg (darum kümmert sie sich selbst). Wer sie nicht installiert hat,
    merkt von alldem nichts — der Weg übers WLAN braucht sie nicht.

    Absichtlich ohne Rückmeldung bei Fehlschlag: Die Brücke ist Zubehör. Wenn
    sie nicht startet, funktioniert Anki weiter, und eine Fehlermeldung beim
    Programmstart wäre lästiger als der ausbleibende Zusatzweg.
    """
    import platform
    import subprocess

    if platform.system() != "Darwin" or not os.path.isdir(BRIDGE_PATH):
        return
    try:
        # `open -g` bringt sie im Hintergrund hoch, ohne Anki den Fokus zu
        # nehmen. Läuft sie schon, holt derselbe Aufruf sie nur nach vorn —
        # ein zweites Exemplar entsteht nicht.
        subprocess.Popen(["open", "-g", "-b", BRIDGE_BUNDLE_ID],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


def _start():
    global _server

    # Ein bereits laufender Server wird zuerst abgeräumt. Ohne das liefe der
    # zweite Start beim Profilwechsel in einen belegten Port.
    _stop()

    config = _load_config()
    _server = RemoteDeckServer(config["token"], config["port"])
    try:
        _server.start()
    except OSError as error:
        tooltip("RemoteDeck: Port %d belegt (%s)" % (config["port"], error))
    _start_bridge()


def _stop():
    global _server
    if _server is not None:
        _server.stop()
        _server = None


def _install_menu():
    action = aqt.qt.QAction("RemoteDeck verbinden …", aqt.mw)
    qconnect(action.triggered, show_pairing)
    aqt.mw.form.menuTools.addAction(action)


def setup():
    _install_menu()
    # Beide Haken gehören zum selben Lebenszyklus — das ist der Kern.
    # Vorher hing der Start an `main_window_did_init`, das genau einmal beim
    # Programmstart feuert, das Ende aber an `profile_will_close`, das bei
    # jedem Profilwechsel feuert. Wer das Profil wechselte, hatte danach einen
    # gestoppten Server, der nie wieder anlief: Die Fernbedienung war tot bis
    # zum Neustart von Anki, ohne dass irgendwo etwas darauf hindeutete.
    aqt.gui_hooks.profile_did_open.append(_start)
    aqt.gui_hooks.profile_will_close.append(_stop)


setup()
