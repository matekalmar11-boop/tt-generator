# tt-generator

Twitch-VOD → vertikale TikTok-Clips (1080×1920, 30 fps, H.264/AAC, −14 LUFS) mit Hook-Text,
Fortschrittsbalken und fertiger Caption inkl. Hashtags (`#Marli` steht nur in der Caption, nicht im Video).

```bash
pip install -r requirements.txt        # numpy (+ yt-dlp für URLs); ffmpeg muss installiert sein

# Highlights nur anzeigen
python -m ttgen detect <VOD-URL | video.mp4>

# Clips rendern
python -m ttgen run <VOD-URL | video.mp4> -n 8 -o out
python -m ttgen run vod.mp4 --start 1:20:00 --end 2:00:00 --layout split --facecam 1500:700:420:380
```

Ergebnis in `out/`: `clip_01_hype100_00h12m34s.mp4`, passende `.txt` mit Caption, `captions.txt`
(alle Captions, bestes Highlight zuerst) und `manifest.json` (Zeitstempel, Hype, Hook, Hashtags).

## Wie die Highlights gefunden werden

Keine KI-Modelle, kein Netzwerk – nur Signalverarbeitung:

* **Audio-Ausschlag**: Lautstärke gegenüber dem *lokalen* Grundpegel (gleitender Median über 60 s,
  robuster z-Score). Schreien, Lachen und plötzliche Reaktionen stechen heraus; ein dauerhaft lautes
  Spiel nicht. Anhaltende Reaktionen (~2 s) schlagen einzelne Klicks.
* **Chat-Aktivität** (optional, `--chat chat.json`, TwitchDownloader-Export): Nachrichtenrate-Spitzen.
* Fenster 20–45 s, Peak ca. bei ⅔, Start auf der ruhigsten Stelle in der Nähe (kein Schnitt mitten im Wort),
  keine Überlappungen. Clips unter 15 % des besten Moments werden verworfen.

**Hype ist relativ zum besten Moment dieses VODs, keine Viral-Prognose.** Es misst „laut und überraschend“,
nicht „lustig“ oder „gut“. Schau dir die Clips an, bevor du postest.

## Layouts

| `--layout` | Aussehen |
|---|---|
| `blur` (Standard) | 16:9-Bild mittig über unscharfer, abgedunkelter Kopie |
| `crop` | Mitte auf 9:16 zugeschnitten (`--focus 0..1` verschiebt den Ausschnitt) |
| `split` | Gameplay oben, Facecam groß darunter (`--facecam X:Y:W:H` in Quellpixeln) |

Im Bild steht nur der Hook-Text (die ersten 4,5 s) – unten bleibt Platz für nachträgliche Untertitel und TikToks UI.

## Grenzen

* Hooks sind Textvorlagen (Deutsch/Englisch, `--lang`), das Tool versteht den gesprochenen Inhalt nicht.
  Eigene Hooks: `manifest.json`/`.txt` anpassen oder `ttgen/captions.py` erweitern.
* Keine automatische Untertitelung (Sprache→Text) und **kein Upload zu TikTok** – das läuft über dein Konto.
* URL-Modus (`yt-dlp`): lädt nur die Audiospur zur Analyse und danach die gewählten Abschnitte. Das ist
  gegen echte Twitch-VODs noch nicht getestet; getestet ist der Pfad mit lokalen Dateien.
* Cliptauglichkeit: Nur Material verwenden, für das du die Rechte bzw. die Erlaubnis des Streamers hast.

## Tests

```bash
python -m pytest
```
