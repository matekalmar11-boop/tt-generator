# tt-generator

Twitch-VOD → kurze, saubere Hochkant-Clips (1080×1920, 30 fps, H.264/AAC) für TikTok / YouTube Shorts.
**Kein Text, keine Overlays im Video** – nur der Clip. Caption mit `#Marli` & Co. liegt als `.txt` daneben.

```bash
pip install -r requirements.txt        # numpy, yt-dlp; ffmpeg muss installiert sein

python -m ttgen detect https://www.twitch.tv/marli/v/2943438176          # Momente nur auflisten
python -m ttgen run    https://www.twitch.tv/marli/v/2943438176 -n 10    # Clips rendern -> ./out
```

## Wie die Momente gefunden werden

1. **Zuschauer-Clips als Abstimmung.** Jeder Clip, den ein Zuschauer während des Streams erstellt,
   zeigt: *hier ist was passiert*. Alle Clips, die während des VODs erstellt wurden, werden geladen
   (Twitch listet unzuverlässig, daher mehrere Durchläufe + Cache).
2. **Exakte Position per Audio-Abgleich.** Jeder Clip wird per Kreuzkorrelation im VOD-Audio gesucht
   (Treffer typ. 0,9+, Fehltreffer < 0,2). Der Erstellungszeitpunkt allein liegt oft 10–60 s daneben.
3. **Momente bündeln & ranken.** Überlappende Clips = ein Moment; dort, wo sich alle überschneiden,
   liegt die Szene. Rang = Anzahl verschiedener Clipper + Anzahl Clips + Views.
4. **Schnitt auf die Action.** Im Moment wird der schärfste Lautstärkesprung gesucht (Lachen, Schreien,
   Reaktion). Der Clip beginnt **0,8 s davor** (`--lead`) und endet, wenn sich die Lage beruhigt –
   **8–15 s** (`--min-len/--max-len`).
5. **Bildquelle in bester Qualität.** Deckt ein Zuschauer-Clip den Schnitt ab, wird dessen 1440p-Datei
   verwendet (das VOD hat oft nur 720p), sonst der VOD-Abschnitt.
6. **Bildausschnitt folgt der Person.** `crop` (Standard) schneidet 9:16 dort aus, wo sich im Bild
   am meisten bewegt (oberes Viertel mit Chat-Overlay ignoriert), statt stur in der Mitte.

Ohne Zuschauer-Clips (lokale Datei, `--signal audio`) wird nur die Lautstärke relativ zum lokalen
Grundpegel genutzt – deutlich schwächer.

## Ausgabe (`out/`)

`clip_01_00h17m05s.mp4` + `.txt` (Caption), `captions.txt` (alle, bester Moment zuerst),
`manifest.json` (VOD-Zeit, Länge, Lautstärkesprung, Clipper, Views, Titel der Zuschauer-Clips).
Gibt es einen brauchbaren Zuschauer-Titel, wird er als Caption verwendet.

## Optionen

| Option | Standard | |
|---|---|---|
| `-n` | 10 | Anzahl Clips |
| `--min-len` / `--max-len` | 8 / 15 | Länge in s |
| `--lead` | 0,8 | Sekunden vor dem Einsatz der Action |
| `--start` / `--end` | – | nur Momente in diesem VOD-Bereich |
| `--layout` | `crop` | `crop`, `blur` (ganzes Bild über Unschärfe), `split` (+ `--facecam X:Y:W:H`) |
| `--focus` | auto | fester Ausschnitt 0 (links) … 1 (rechts) |
| `--signal` | `auto` | `clips`, `audio` |

## Grenzen

* „Viral“ kann niemand vorhersagen. Das Tool findet Momente, die Zuschauer clippen wollten, und
  schneidet sie kurz und mit Action am Anfang. Anschauen vor dem Posten.
* Der Lautstärkesprung findet Reaktionen, aber nicht jeden guten Moment (z. B. trockene Sprüche).
* Kein Upload zu TikTok/YouTube – das läuft über dein Konto.
* Benötigte Hosts (eingeschränktes Netzwerk): `www.twitch.tv`, `gql.twitch.tv`, `usher.ttvnw.net`
  und die Twitch-CDNs für VOD-Segmente und Clips (`*.cloudfront.net`).
* Nur Material verwenden, für das du die Rechte bzw. die Erlaubnis des Streamers hast.

## Tests

```bash
python -m pytest
```
