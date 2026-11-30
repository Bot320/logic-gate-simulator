#!/bin/sh
# Per-user install (no root needed). Usage: ./install.sh [--uninstall]
set -e
PREFIX="${PREFIX:-$HOME/.local}"
APP_ID=de.local.LogicGateSimulator
LIB="$PREFIX/share/logic-gate-simulator"
BIN="$PREFIX/bin/logic-gate-simulator"
DESKTOP="$PREFIX/share/applications/$APP_ID.desktop"
ICON="$PREFIX/share/icons/hicolor/scalable/apps/$APP_ID.svg"

if [ "$1" = "--uninstall" ]; then
    rm -rf "$LIB" "$BIN" "$DESKTOP" "$ICON"
    echo "Uninstalled."
    exit 0
fi

SRC="$(cd "$(dirname "$0")" && pwd)"
rm -rf "$LIB"
mkdir -p "$LIB" "$(dirname "$BIN")" "$(dirname "$DESKTOP")" "$(dirname "$ICON")"
cp -r "$SRC/logicsim" "$LIB/"
find "$LIB" -name __pycache__ -prune -exec rm -rf {} +

cat > "$BIN" <<LAUNCH
#!/bin/sh
export PYTHONPATH="$LIB\${PYTHONPATH:+:\$PYTHONPATH}"
exec python3 -m logicsim "\$@"
LAUNCH
chmod +x "$BIN"

install -m 644 "$SRC/data/$APP_ID.desktop" "$DESKTOP"
install -m 644 "$SRC/data/$APP_ID.svg" "$ICON"
update-desktop-database "$PREFIX/share/applications" 2>/dev/null || true
gtk-update-icon-cache -q -t "$PREFIX/share/icons/hicolor" 2>/dev/null || true
echo "Installed: run 'logic-gate-simulator' or open 'Logic Gate Simulator' from your app menu."
