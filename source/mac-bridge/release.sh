#!/bin/bash
#
# Baut, signiert, beglaubigt und verpackt „RemoteDeck Bridge“.
#
# Voraussetzungen (einmalig, siehe README):
#   1. Ein „Developer ID Application“-Zertifikat im Schlüsselbund
#   2. Hinterlegte Beglaubigungs-Zugangsdaten unter dem Profil „notarytool“:
#        xcrun notarytool store-credentials notarytool \
#          --apple-id <deine@apple-id> --team-id HL47GADX5Q --password <app-spezifisch>
#
# Ohne Beglaubigung startet das Programm nur auf dem Rechner, auf dem es
# gebaut wurde — auf allen anderen blockiert macOS es wortlos.

set -euo pipefail
cd "$(dirname "$0")"

# Liegt der Ordner in iCloud Drive, hängt macOS an jede gebaute Datei
# „com.apple.provenance“-Metadaten — Codesign lehnt das ab. Deshalb hier
# stets aufräumen, bevor signiert wird.
xattr -cr . 2>/dev/null || true

APP_NAME="RemoteDeck Bridge"
APP="build/${APP_NAME}.app"
DMG="../remotedeck-legal/RemoteDeckBridge.dmg"
PROFILE="notarytool"

echo "==> Signaturzertifikat suchen"
IDENTITY=$(security find-identity -v -p codesigning \
  | grep "Developer ID Application" | head -1 \
  | sed -E 's/.*"(.*)"/\1/')

if [ -z "$IDENTITY" ]; then
  echo "FEHLER: Kein „Developer ID Application“-Zertifikat gefunden."
  echo "        Xcode → Settings → Accounts → Manage Certificates → + →"
  echo "        Developer ID Application"
  exit 1
fi
echo "    $IDENTITY"

echo "==> App-Gerüst aus der Vorlage aufbauen"
# Frisch aus AppTemplate/ statt auf einen vorhandenen build-Ordner zu
# hoffen: Der lag bisher nur lokal auf einem einzigen Rechner, weil
# build/ komplett von Git ausgeschlossen ist (Build-Artefakt). Ohne
# diesen Schritt lief das Skript auf jedem anderen Rechner ins Leere —
# der cp weiter unten hätte kein Ziel gehabt.
rm -rf "$APP"
mkdir -p build
cp -R "AppTemplate/${APP_NAME}.app" "$APP"
# Nur dazu da, damit Git den sonst leeren MacOS-Ordner mitverfolgt —
# gehört nicht mit ins ausgelieferte Paket.
rm -f "$APP/Contents/MacOS/.gitkeep"

echo "==> Bauen"
swift build -c release >/dev/null
cp .build/release/RemoteDeckBridge "$APP/Contents/MacOS/${APP_NAME}"

# Ab hier außerhalb von iCloud arbeiten. Der Grund ist hartnäckig: iCloud Drive
# hängt „com.apple.provenance“ und „com.apple.FinderInfo“ an alles, was hier
# liegt — und zwar auch wieder *nachdem* man aufgeräumt hat. Codesign lehnt
# genau das ab („resource fork, Finder information, or similar detritus not
# allowed“). Ein Aufräumen kurz vor dem Signieren reicht deshalb nicht; das
# Signieren muss anderswo passieren.
STAGE=$(mktemp -d)
trap 'rm -rf "$STAGE"' EXIT
cp -R "$APP" "$STAGE/"
xattr -cr "$STAGE/${APP_NAME}.app"

echo "==> Signieren"
# --options runtime ist Pflicht: Ohne diese verschärfte Laufzeitumgebung
# verweigert Apple die Beglaubigung.
# --timestamp bindet einen Zeitstempel ein, damit die Signatur gültig bleibt,
# wenn das Zertifikat später abläuft.
codesign --force --deep --options runtime --timestamp \
         --sign "$IDENTITY" "$STAGE/${APP_NAME}.app"
codesign --verify --strict --verbose=2 "$STAGE/${APP_NAME}.app"

echo "==> Datenträgerabbild erstellen"
ln -s /Applications "$STAGE/Programme"
TMP_DMG="$STAGE/../$(basename "$DMG")"
rm -f "$TMP_DMG"
hdiutil create -quiet -volname "$APP_NAME" -srcfolder "$STAGE" -ov -format UDZO "$TMP_DMG"

echo "==> Zur Beglaubigung einreichen (dauert meist 1–5 Minuten)"
xcrun notarytool submit "$TMP_DMG" --keychain-profile "$PROFILE" --wait

echo "==> Beglaubigung anheften"
# Angeheftet läuft das Programm auch ohne Internetverbindung sofort an;
# sonst müsste macOS bei jedem Start bei Apple nachfragen.
xcrun stapler staple "$TMP_DMG"
xcrun stapler validate "$TMP_DMG"

echo "==> Gegenprobe: Wie beurteilt macOS das Ergebnis?"
# Das Diskabbild selbst trägt keine eigene Signatur — geprüft wird das
# Programm darin, so wie es ein Nutzer nach dem Öffnen erlebt.
MOUNT=$(mktemp -d)
hdiutil attach "$TMP_DMG" -nobrowse -quiet -mountpoint "$MOUNT"
spctl --assess --type execute -vv "$MOUNT/${APP_NAME}.app"
hdiutil detach "$MOUNT" -quiet
rmdir "$MOUNT"

# Erst jetzt zurück in den iCloud-Ordner — fertig beglaubigt kann die Ablage
# der Datei nichts mehr kaputt machen.
rm -f "$DMG"
cp "$TMP_DMG" "$DMG"

echo
echo "Fertig: $DMG"
