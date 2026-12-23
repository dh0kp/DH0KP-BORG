# DH0KP-BORG — Autonomous Radio Operator
Stand: 23.12.2026 · Erweiterung der Projektgrundlage · Konzept, keine Hardwareabnahme

## Zielbild
„Assimilate. Don't replace.“ BORG digitalisiert vorhandene analoge Amateurfunkgeräte reversibel und entwickelt daraus eine modulare, KI-gestützte Amateurfunkstation. Der menschliche Stationsleiter überwacht; die Maschine soll perspektivisch hören, sprechen, abstimmen, QSOs strukturieren und die Antenne optimieren. Technischer Wettbewerb und reproduzierbare Messung der Systemleistung sind zentrale Entwicklungsziele. Offizielle Contestwertung und autonomer HF-Betrieb sind getrennte, noch offene Freigaben.

## Architektur und erste Hardware
- TRIO TS-700G (2 m, 10 W nominell): zuerst reversible VOX-3-kompatible Schnittstelle. Empfangs-NF, mögliche TX-NF-Einspeisung, PTT/Standby, Originalbrücke und Versorgung am G-spezifischen Schaltplan und Gerät verifizieren; Pinbelegung, Richtung, Pegel und Strombudget nicht voraussetzen. I²S-Codec, isolierte PTT, sichere Pegelanpassung.
- Heltec ESP32 (genaue Revision offen): lokaler Node mit Audio, Steuerung, Watchdog und Hardware-Inhibit. Kein direkter Breitband-SDR; RX/Stop beim Boot, Reset oder Netzverlust. PTT-Zeitlimit und manuelle Übersteuerung.
- Digitaler VFO: originalen mechanischen Abstimmknopf und Originalbetrieb erhalten. Digital abstimmbarer Festkanal oder geprüfter HET-Einspeisepunkt; Si5351 mit stabiler Referenz, Filter, Dämpfung/Puffer ist Kandidat. Nicht ungeprüft in Quarzsockel einspeisen. Frequenzmessung des Original-VFO optional.
- HET des TS-700G: Servicehandbuch nennt 125,100 MHz (144), 126,100 MHz (145) und 125,500 MHz (145 Repeater/REV). Originale Relaisablage −600 kHz im NOR-Modus erhalten; keine doppelte Softwareablage. OFF/NOR/REV, 1750-Hz-Rufton, CTCSS-Pfad und FM-Hub/RX-Bandbreite für heutiges 12,5-kHz-Raster prüfen. Erst Messungen an geeigneter Last, kein unfreigegebener TX.
- FRITZ!Box 7490/OpenWrt ist Kandidat für dedizierten, schlanken Edge-Gateway (Ethernet, USB, lokale Dienste). Keine Zusatzlast auf dem Internetrouter; konkrete Firmware, USB-Treiber, Speicher und Recovery prüfen, nicht flashen ohne Freigabe. Linux-Core auf Pi/Server als Fallback. KI und schwere DSP-Last auf Linux-Compute, nicht auf 7490. Keine Pflicht-Cloud.
- Weitere Bestandsgeräte: UV-5R++ für FM, Rotor mit sicheren Interlocks, TS-520 falls vorhanden. 10 m zuerst für HF, modularer HF-Ausbau bis 100 W erst nach Messung; 2 m/70 cm getrennte HF-Ketten, Surplus recherchieren.

## BORG Intelligence
Radio Ear: lokale ASR (z.B. faster-whisper) und DSP (RNNoise/GNU Radio als Kandidaten); speziell Rufzeichen, Buchstabieralphabet, Rapporte, Seriennummern und Locator; Unsicherheiten sichtbar. Radio Voice: lokale TTS (z.B. Piper) oder feste Sprachbausteine, kurze und klare Ausgaben. QSO Engine: deterministischer Zustandsautomat, LLM nur als Interpretationshilfe, nie fehlende Felder erfinden; PTT immer vom unabhängigen lokalen Guard kontrolliert. Hamlib-kompatibler Adapter, MQTT/WebSocket als Transportkandidaten, ADIF/EDI-Export. Optional Dashboard-Anbindung an JAR JAR über versionierte API, keine Abhängigkeit von dessen Verfügbarkeit.

## Betriebsarten und Freigaben
1. Shadow: nur RX, Gesprächsverständnis und hypothetische QSOs; Ergebnisse klar als Simulation kennzeichnen, nie als tatsächliche Contestkontakte einreichen.
2. Assisted: Mensch bleibt Operator; erforderliche explizite Sendefreigaben, echte Kontakte nur bei gültigem Austausch und Einhaltung der jeweiligen Regeln. Audio-/PTT-Tests auf Last erst nach Freigabe.
3. Autonomous: ausschließlich Simulation, bis technische Sicherheit, Amateurfunkrecht und ggf. Wettbewerbsauswertung separat geklärt und dokumentiert sind. Für unbesetzt-automatischen Betrieb ist §13 AFuV relevant; die Einordnung eines beaufsichtigten KI-Operators ist nicht vorentschieden. §16 Abs.2 bietet einen möglichen Weg für zeitlich begrenzte experimentelle Ausnahmen. ARRL untersagt vollautomatische gewertete Kontakte; DARC definiert menschliche Operatoren. IARU-UKW-Contests werten keine Kontakte über aktive Relais. Keine offiziellen Ergebnisse ohne Veranstalterklärung.

## Mess- und Contestprogramm
Synthetische Dialoge, QRM, Teilrufzeichen, Wiederholung, Dupe, Fehlinterpretation, Timeouts, Neustart, Netzwerkverlust und manuelles Stoppen testen. RX-Scanner für Relais und Contestfrequenzen, Azimut/RSSI/SNR-Messfenster und Rotoroptimierung ohne automatische Bewegung ohne Freigabe. Relaisprofile von Contestprofilen trennen. Zielmetriken: Rufzeichen-/Felderkennungsrate vs. SNR, Latenz, QSO-Dauer, Logfehler, Dupe-Rate, Reichweite, Energieverbrauch. Log nur aus tatsächlich empfangenen und bestätigten Daten; hypothetische und echte Kontakte strikt trennen. Testdaten synthetisch oder ausdrücklich freigegeben, keine privaten Mitschnitte im öffentlichen Repo.

## Arbeitspakete (GitHub ist kanonischer Backlog)
- #5 Guard: TX/PTT und Aktor-Sicherheit.
- #7 TS-700G VOX, #9 Audio/IP, #11 VFO/ZF und Relaisbetrieb.
- #8/#14 Rotor/Signaloptimierung, #10/#12 HF und PA.
- #16 Edge 7490/OpenWrt; #17 Regulatory & Contest Guard (P0).
- #20 Radio Ear/Voice, #19 QSO Engine, #18 Contest Engine und EDI/ADIF (P1).
- Bestehende Roadmap M0–M9 bleibt bestehen; M10 KI-Funkoperator und M11 Contest/Benchmark werden ergänzt und können im Shadow Mode parallel zu Hardwarearbeiten entwickelt werden.

## Quellen
- Kenwood Service Manual TS-700A/G: https://www.k9rod.net/TS-700A_G%20Service%20Manual.pdf (insb. S.53 HET, S.48 FM).
- G-Bedienhandbuch: https://www.manualslib.com/manual/4347273/Kenwood-Ts-700g.html
- AFuV: https://www.gesetze-im-internet.de/afuv_2005/ (§§ 2, 13, 13a, 16).
- DARC: https://www.darc.de/fileadmin/filemounts/referate/conteste/contest/AllgemeineRegeln/Allgemeine_Contestregeln_des_DARC_2025.pdf
- IARU: https://www.iaru-r1.org/wp-content/uploads/2026/09/Rules-IARU-R1-VHF-up-Contests.pdf
- ARRL: https://www.arrl.org/news/arrl-contest-and-dxcc-rules-now-prohibit-automated-contacts
