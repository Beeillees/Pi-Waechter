# Wächter

Ein kleines Programm für einen Raspberry Pi, der auf das Heimnetz aufpasst. Im Browser hakst du an, was der Pi machen soll:

- **Geräte überwachen:** prüft alle 30 Sekunden Internet, Proxmox, Home Assistant, AdGuard, hosec und was du sonst einträgst. Fällt etwas länger als 3 Minuten aus, kommt eine Telegram-Nachricht, und noch eine, wenn es wieder läuft.
- **Handy per Bluetooth erkennen:** meldet Home Assistant, wie nah das Handy ist. Die Tür öffnet der Wächter nicht selbst.
- **Für AdGuard einspringen:** Auf dem Pi läuft ein zweiter AdGuard mit, der sich stündlich Listen und Einstellungen vom Haupt-AdGuard holt. Fällt das Hauptgerät aus, übernimmt der Pi nach etwa 30 Sekunden dessen Adresse. An der Fritzbox muss nichts umgestellt werden. Kommt das Original zurück, gibt er sie wieder her.

Es läuft auf mehreren Pis gleichzeitig. Jeder bekommt einen eigenen Namen.

## Installieren

Auf dem Pi im Terminal:

```
curl -fsSL https://raw.githubusercontent.com/Beeillees/Pi-Waechter/main/install/install.sh | sudo bash
```

Danach im Browser `http://<Adresse des Pi>:8090` öffnen, Passwort festlegen, Aufgaben anhaken, Telegram und MQTT eintragen.

- Aktualisieren: auf der Statusseite unter „Updates“, für Wächter, AdGuard und Betriebssystem. Auf Wunsch jeden Tag automatisch zu einer Uhrzeit, die du dort einstellst; startet eine neue Fassung nicht, läuft die alte weiter. Im Terminal geht `sudo waechter-update` (nur Wächter und AdGuard)
- Passwort vergessen: `sudo waechter-passwort-neu`
- Log ansehen: `journalctl -u waechter -f`

## Gut zu wissen

- Erreicht der Wächter die Fritzbox nicht, liegt es an seinem eigenen Netz. Dann meldet er nichts Falsches, sondern wartet.
- Ist AdGuard weg, findet er Telegram trotzdem: Er fragt dann direkt bei öffentlichen DNS-Servern nach.
- Er sendet nur und liest keine Nachrichten. Deshalb darf er denselben Telegram-Bot wie hosec benutzen.
- Alle Zugangsdaten liegen nur auf dem Pi in `/var/lib/waechter`, nie in diesem Repo.
- Die Seite ist nur aus dem Heimnetz erreichbar.
- Die Installation schaltet auch die täglichen Debian-Sicherheitsupdates ein (ohne automatischen Neustart) und das Stromsparen beim WLAN aus.

- Der Ersatz springt nur ein, wenn das Hauptgerät ganz weg ist (Server aus, Container gestoppt). Hängt nur das Programm AdGuard, während das Gerät noch an ist, sagt der Wächter Bescheid, kann aber nicht übernehmen.
- Der Ersatz-AdGuard führt kein Abfrageprotokoll und keine Statistik, das schont die SD-Karte.

## Entwickeln

`pip install -r requirements.txt pytest`, dann `pytest tests` (braucht `mosquitto` und `ping`). Der Test mit zwei echten AdGuards läuft nur als root mit `WAECHTER_ADGUARD=/pfad/zu/AdGuardHome` und `pip install bcrypt`.
