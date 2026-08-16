#!/bin/bash
#
# Schnürt das Add-on zu „RemoteDeckConnect.ankiaddon“ und legt es dort ab,
# wo die Hilfeseite es zum Download anbietet.
#
# Warum ein Skript: Das Paket wurde einmal von Hand gebaut und blieb danach
# stehen, während server.py weiterwuchs — heruntergeladen wurde wochenlang
# eine Fassung ohne die Nachführung vom Rechner zum iPhone. Ein Aufruf hier
# schließt diese Lücke.

set -euo pipefail
cd "$(dirname "$0")"

TARGET="../RemoteDeckConnect.ankiaddon"
SITE="../remotedeck-legal/RemoteDeckConnect.ankiaddon"

echo "==> Prüfen"
for file in server.py __init__.py; do
  python3 -c "import ast,sys; ast.parse(open('$file').read())" \
    || { echo "FEHLER: $file ist syntaktisch kaputt"; exit 1; }
done

# Anki lädt das Add-on aus einem Zip ohne umschließenden Ordner. Übersetzte
# Zwischendateien und die lokale Konfiguration (mit dem eigenen Schlüssel!)
# dürfen nicht mit hinein.
echo "==> Packen"
rm -f "$TARGET"
zip -q -r -X "$TARGET" . \
  -x '*.pyc' -x '*__pycache__*' -x 'user_files/*' -x 'package.sh' -x '.DS_Store'

echo "==> Gegenprobe"
python3 - "$TARGET" <<'PY'
import sys, zipfile
names = zipfile.ZipFile(sys.argv[1]).namelist()
for required in ("manifest.json", "server.py", "__init__.py"):
    assert required in names, "fehlt im Paket: " + required
leaked = [n for n in names if "user_files" in n or "__pycache__" in n]
assert not leaked, "gehört nicht ins Paket: %s" % leaked
body = zipfile.ZipFile(sys.argv[1]).read("server.py").decode()
assert '"status"' in body, "server.py im Paket ist veraltet (keine status-Aktion)"
print("   %d Dateien, Inhalt vollständig" % len(names))
PY

cp "$TARGET" "$SITE"
echo
echo "Fertig: $TARGET"
echo "        $SITE"
