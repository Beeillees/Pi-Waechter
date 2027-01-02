#!/bin/bash
# Spielt Updates ein. Läuft als root, gestartet von waechter-updater.path, sobald der Wächter einen Auftrag ablegt.
set -uo pipefail
umask 022
ORDER=/var/lib/waechter/update-auftrag
RUN=/run/waechter-update
APP=/opt/waechter/app
export DEBIAN_FRONTEND=noninteractive LC_ALL=C.UTF-8

read -r -n 20 what <"$ORDER" || true
rm -f "$ORDER"
case "$what" in suchen|waechter|system|alles|neustart) ;; *) exit 0 ;; esac

started=$(date +%s)
status() {   # Zustand, Text
    printf '{"job":"%s","state":"%s","text":"%s","started":%s,"finished":%s}\n' "$what" "$1" "$2" "$started" \
        "$([ "$1" = running ] && echo null || date +%s)" >"$RUN/status.neu"
    mv "$RUN/status.neu" "$RUN/status.json"
}
APT=(apt-get -y -q -o DPkg::Lock::Timeout=900 -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold)
failed=""

lists() {
    status running "Sucht nach neuen Paketen"
    "${APT[@]}" update </dev/null || failed="${failed}Paketlisten nicht vollständig geladen. "
}
system() {
    lists
    status running "Aktualisiert das Betriebssystem. Pi nicht ausstecken"
    dpkg --configure -a </dev/null
    if "${APT[@]}" upgrade --with-new-pkgs </dev/null; then
        "${APT[@]}" clean
    else
        failed="${failed}Betriebssystem nicht vollständig aktualisiert. "
    fi
}
waechter() {
    local old
    status running "Aktualisiert den Wächter"
    old=$(git -C "$APP" rev-parse HEAD)
    /usr/local/bin/waechter-update </dev/null && return
    failed="${failed}Wächter nicht aktualisiert. "
    # Startet die neue Fassung nicht, muss der Pi trotzdem weiter aufpassen: zurück zur alten
    if [ "$(git -C "$APP" rev-parse HEAD)" != "$old" ]; then
        echo "== Zurück zur alten Fassung"
        git -C "$APP" reset -q --hard "$old" \
            && /opt/waechter/venv/bin/pip install -q --no-cache-dir --disable-pip-version-check -r "$APP/requirements.txt" </dev/null \
            && install -m 644 "$APP/install/waechter.service" /etc/systemd/system/waechter.service \
            && systemctl daemon-reload && systemctl reset-failed waechter; systemctl restart waechter \
            && failed="${failed}Die alte Fassung läuft weiter. "
    fi
}

{
    echo "== $(date '+%d.%m.%Y %H:%M') $what"
    case "$what" in
        suchen) lists ;;
        waechter) waechter ;;
        system) system ;;
        alles) system; waechter ;;
        neustart) status done "Startet neu"; sleep 2; systemctl reboot; exit 0 ;;
    esac
} >"$RUN/log" 2>&1
if [ -n "$failed" ]; then status failed "${failed}Details stehen im Protokoll"; else status done "Fertig"; fi
