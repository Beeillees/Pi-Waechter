# Wächter

Ein kleines Programm für einen Raspberry Pi, der auf das Heimnetz aufpasst. Im Browser hakst du an, was der Pi machen soll:

- **Geräte überwachen:** prüft alle 30 Sekunden Internet, Proxmox, Home Assistant, AdGuard, hosec und was du sonst einträgst. Fällt etwas länger als 3 Minuten aus, kommt eine Telegram-Nachricht, und noch eine, wenn es wieder läuft.
- **Handy per Bluetooth erkennen:** meldet Home Assistant, wie nah das Handy ist. Die Tür öffnet der Wächter nicht selbst.

Es läuft auf mehreren Pis gleichzeitig. Jeder bekommt einen eigenen Namen.

## Installieren

Auf dem Pi im Terminal:

```
curl -fsSL https://raw.githubusercontent.com/Beeillees/Pi-Waechter/main/install/install.sh | sudo bash
```

Danach im Browser `http://<Adresse des Pi>:8090` öffnen, Passwort festlegen, Aufgaben anhaken, Telegram und MQTT eintragen.

- Aktualisieren: `sudo waechter-update`
- Passwort vergessen: `sudo waechter-passwort-neu`
- Log ansehen: `journalctl -u waechter -f`

## Gut zu wissen

- Erreicht der Wächter die Fritzbox nicht, liegt es an seinem eigenen Netz. Dann meldet er nichts Falsches, sondern wartet.
- Ist AdGuard weg, findet er Telegram trotzdem: Er fragt dann direkt bei öffentlichen DNS-Servern nach.
- Er sendet nur und liest keine Nachrichten. Deshalb darf er denselben Telegram-Bot wie hosec benutzen.
- Alle Zugangsdaten liegen nur auf dem Pi in `/var/lib/waechter`, nie in diesem Repo.
- Die Seite ist nur aus dem Heimnetz erreichbar.
- Die Installation schaltet auch die täglichen Debian-Sicherheitsupdates ein (ohne automatischen Neustart) und das Stromsparen beim WLAN aus.

## Entwickeln

`pip install -r requirements.txt pytest`, dann `pytest tests` (braucht `mosquitto` und `ping`).
