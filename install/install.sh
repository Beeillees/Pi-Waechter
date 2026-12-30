#!/bin/bash
# Richtet den Wächter auf einem Raspberry Pi ein. Mehrfach ausführen ist erlaubt (macht auch das Update).
#   curl -fsSL https://raw.githubusercontent.com/Beeillees/Pi-Waechter/main/install/install.sh | sudo bash
set -euo pipefail
main() {
umask 022
[ "$(id -u)" = 0 ] || { echo "Bitte mit sudo ausführen."; exit 1; }
REPO=https://github.com/Beeillees/Pi-Waechter
APP=/opt/waechter/app
export DEBIAN_FRONTEND=noninteractive

need=()
for p in git python3-venv iputils-ping bluez rfkill ca-certificates curl unattended-upgrades; do
    dpkg-query -W -f='${Status}' "$p" 2>/dev/null | grep -q "ok installed" || need+=("$p")
done
if [ ${#need[@]} -gt 0 ]; then
    echo "Installiere: ${need[*]}"
    apt-get update -qq
    apt-get install -y -qq --no-install-recommends "${need[@]}" </dev/null
fi

# Sicherheitsupdates von Debian täglich von selbst einspielen, aber nie von selbst neu starten
cat >/etc/apt/apt.conf.d/20auto-upgrades <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
APT::Periodic::AutocleanInterval "7";
Unattended-Upgrade::Automatic-Reboot "false";
EOF

if [ -d "$APP/.git" ]; then
    git -C "$APP" pull -q --ff-only
else
    mkdir -p /opt/waechter
    git clone -q --depth 1 "$REPO" "$APP"
fi

id waechter >/dev/null 2>&1 || useradd --system --home-dir /var/lib/waechter --shell /usr/sbin/nologin waechter
if getent group bluetooth >/dev/null; then usermod -aG bluetooth waechter; fi
[ -x /opt/waechter/venv/bin/python ] || python3 -m venv /opt/waechter/venv
echo "Installiere die Python-Pakete, das dauert auf dem Pi ein paar Minuten ..."
/opt/waechter/venv/bin/pip install -q --no-cache-dir --disable-pip-version-check -r "$APP/requirements.txt" </dev/null
chmod -R a+rX /opt/waechter

# Bluetooth einschalten und WLAN-Stromsparen aus: sonst schläft die Verbindung bei schwachem Empfang ein
rfkill unblock bluetooth 2>/dev/null || true
systemctl enable -q --now bluetooth.service 2>/dev/null || true
if [ -d /etc/NetworkManager/conf.d ]; then
    printf '[connection]\nwifi.powersave = 2\n' >/etc/NetworkManager/conf.d/waechter-wlan.conf
fi
for w in /sys/class/net/wl*; do
    [ -e "$w" ] && command -v iw >/dev/null && iw dev "$(basename "$w")" set power_save off 2>/dev/null || true
done

install -m 644 "$APP/install/waechter.service" /etc/systemd/system/waechter.service
cat >/usr/local/bin/waechter-update <<'EOF'
#!/bin/bash
set -euo pipefail
git -C /opt/waechter/app pull --ff-only
exec bash /opt/waechter/app/install/install.sh
EOF
cat >/usr/local/bin/waechter-passwort-neu <<'EOF'
#!/bin/bash
set -euo pipefail
cd /opt/waechter/app
systemctl stop waechter
WAECHTER_DATA=/var/lib/waechter runuser -u waechter -- /opt/waechter/venv/bin/python -m waechter --reset-password
systemctl start waechter
EOF
chmod 755 /usr/local/bin/waechter-update /usr/local/bin/waechter-passwort-neu
systemctl daemon-reload
systemctl enable -q waechter
systemctl restart waechter
echo
echo "Fertig. Öffne im Browser: http://$(hostname -I | awk '{print $1}'):8090"
}
main "$@"
