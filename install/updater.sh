#!/bin/bash
# Spielt Updates ein. Läuft als root, gestartet von waechter-updater.path, sobald der Wächter einen Auftrag ablegt.
set -uo pipefail
umask 022
ORDER=/var/lib/waechter/update-auftrag
RUN=/run/waechter-update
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
    status running "Aktualisiert den Wächter"
    /usr/local/bin/waechter-update </dev/null || failed="${failed}Wächter nicht aktualisiert. "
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
