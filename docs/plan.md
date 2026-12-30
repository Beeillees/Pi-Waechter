# Plan

**Warum:** Fällt der OptiPlex aus, fallen Home Assistant, AdGuard und hosec zusammen aus, und niemand meldet es. Zusätzlich soll ein Pi an der Haustür erkennen, dass das Handy da ist.

**Ein Programm, zwei Pis, Aufgaben zum Anhaken**

| Pi | Netz | Aufgaben |
|---|---|---|
| Haustür (früher hosec) | WLAN | Wächter, Bluetooth |
| Fritzbox (früher Home Assistant) | LAN | Ersatz-AdGuard, Bluetooth, auf Wunsch Wächter |

**Betrachtete Wege**

- Fertiges SD-Karten-Image: veraltet schnell und muss ständig neu gebaut werden.
- Uptime Kuma: gute Überwachung, aber kein Bluetooth und deutlich mehr Overhead.
- Eigenes kleines Programm wie hosec: gewählt, weil es beides kann und sich gleich bedient.

**Schritte**

1. Wächter (fertig)
2. Bluetooth-Empfang (fertig). Danach in Home Assistant erst nur mitschreiben, wann die Tür aufgegangen wäre.
3. Ersatz-AdGuard als dritte Aufgabe zum Anhaken (fertig). Gewählt: Adresse übernehmen statt zweitem DNS-Server in der Fritzbox, weil die nur einen lokalen DNS-Server verteilt und am Haupt-AdGuard nichts geändert werden muss.

**Regel für die Tür:** nie nur Bluetooth. Vorher weg gewesen, Garage gerade ausgelöst, dann Handy ganz nah, dann einmal öffnen.
