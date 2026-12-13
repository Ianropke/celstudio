#!/bin/bash
# Dobbeltklik: lægger CelStudio i Programmer, fjerner Apples karantæne og gør klar.
cd "$(dirname "$0")"
echo "=============================================="
echo "  CelStudio — installation"
echo "=============================================="
DEST="/Applications/CelStudio.app"
if [ ! -d "CelStudio.app" ]; then echo "❌ Kan ikke finde CelStudio.app ved siden af dette script."; read -r -p "Tryk Enter..."; exit 1; fi
pkill -f "CelStudio.app/Contents/MacOS/CelStudio" 2>/dev/null
rm -rf "$DEST" 2>/dev/null || sudo rm -rf "$DEST"
cp -R "CelStudio.app" "/Applications/" 2>/dev/null || sudo cp -R "CelStudio.app" "/Applications/"
xattr -dr com.apple.quarantine "$DEST" 2>/dev/null
chmod +x "$DEST/Contents/MacOS/CelStudio"
codesign --force --deep -s - "$DEST" >/dev/null 2>&1 && echo "✓ Signeret lokalt"
touch "$DEST"
echo "✓ CelStudio ligger nu i Programmer (find den i Launchpad / Spotlight)"
echo "→ Starter første gang (installerer billedmotor, kræver internet i ca. 1 min)…"
open "$DEST"
sleep 2
echo "✓ Færdig! Dine tegninger gemmes i mappen ~/CelStudio"
echo "  Tip: træk CelStudio fra Programmer ned i Dock."
echo "  Du kan lukke dette vindue."
