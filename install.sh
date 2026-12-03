#!/bin/sh
# Install the .deb (apt pulls in any missing dependencies), verify that
# PipeWire processing will work, and start Zorin EQ for the current user.
set -eu
cd "$(dirname "$0")"
DEB=$(ls -t dist/zorin-eq-gui_*_all.deb 2>/dev/null | head -1)
[ -n "$DEB" ] || { ./build-deb.sh; DEB=$(ls -t dist/zorin-eq-gui_*_all.deb | head -1); }
echo "Installing $DEB (apt resolves dependencies)..."
sudo apt-get install -y "./$DEB"
echo
echo "Checking dependencies and PipeWire..."
if ! zorin-eq --check; then
    echo "Some checks failed - see above. Zorin EQ will show the same error in its panel." >&2
fi
systemctl --user daemon-reload
systemctl --user restart zorin-eq.service && echo "Zorin EQ is running - look for the meter icon in the tray."
