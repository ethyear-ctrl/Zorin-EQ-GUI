#!/bin/sh
# Build zorin-eq-gui_<version>_all.deb into ./dist
set -eu
cd "$(dirname "$0")"
VERSION=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' zorin_eq/__init__.py)
ROOT=build/zorin-eq-gui
rm -rf build && mkdir -p "$ROOT/DEBIAN" dist && chmod 755 "$ROOT"
install -d "$ROOT/usr/lib/zorin-eq/zorin_eq" "$ROOT/usr/bin" "$ROOT/usr/lib/systemd/user" \
           "$ROOT/usr/share/applications" "$ROOT/usr/share/icons/hicolor/scalable/apps" \
           "$ROOT/usr/share/doc/zorin-eq-gui"
install -m 644 zorin_eq/*.py "$ROOT/usr/lib/zorin-eq/zorin_eq/"
install -m 755 data/zorin-eq "$ROOT/usr/bin/zorin-eq"
install -m 644 data/zorin-eq.service "$ROOT/usr/lib/systemd/user/"
install -m 644 data/io.github.ethyear_ctrl.ZorinEQ.desktop "$ROOT/usr/share/applications/"
install -m 644 data/zorin-eq.svg "$ROOT/usr/share/icons/hicolor/scalable/apps/"
install -m 644 README.md LICENSE "$ROOT/usr/share/doc/zorin-eq-gui/"
sed "s/@VERSION@/$VERSION/" packaging/DEBIAN/control.in > "$ROOT/DEBIAN/control"
install -m 755 packaging/DEBIAN/postinst packaging/DEBIAN/prerm "$ROOT/DEBIAN/"
echo "Installed-Size: $(du -sk "$ROOT/usr" | cut -f1)" >> "$ROOT/DEBIAN/control"
dpkg-deb --build --root-owner-group "$ROOT" "dist/zorin-eq-gui_${VERSION}_all.deb"
