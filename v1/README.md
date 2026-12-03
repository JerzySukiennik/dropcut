# Dropcut

An AI editor for short vertical videos. Give it one line of direction, or your own photos and clips, and it returns a
finished 1080x1920 video: a beat-synced **edit** or a properly paced **film**.

Claude directs the whole thing: it researches the subject, plans the idea, searches for footage and a song, looks at
thumbnails of every usable moment, cuts the video on the song's beat grid, then checks its own render and fixes framing.

App: <https://dropcut.gzowo.fun>

## Parts

| Folder | What it is |
|---|---|
| `engine/` | The editor itself: research, sources, shot catalogue, music analysis, direction, render. |
| `app/` | Installable web app (PWA): write a line or drop media, pick edit or film, follow progress, save the result. |
| `server/` | The studio: a one-at-a-time job queue around the engine, chunked uploads and finished films. |
| `relay/` | Cloudflare Worker with a Durable Object: serves the app and pipes `/api` and `/media` to the studio. |

The studio connects **outward** to the relay over one WebSocket, so the machine that renders needs no open port and no
public address. Send a job, close the app, and the film is waiting when you come back.

## How the engine works

1. **Research and concept** (`director.py`): web research, then a plan with story parts, captions, search queries and songs.
2. **Sources** (`sources.py`): footage and audio through `yt-dlp`, stills from Wikimedia Commons, or a local media folder.
3. **Catalogue** (`shots.py`, `faces.py`): cut detection, short "moments", face size per moment, labelled thumbnail sheets.
4. **Music** (`audio.py`, `music.py`): tempo, beats, drops; the fragment and the cut grid are built around the drop.
5. **Direction** (`director.py`): Claude returns an edit decision list on that grid (shots, speed, camera, transitions, text).
6. **Render** (`render.py`, `text.py`): zoom and whip transitions with real motion blur, speed ramps, beat pulse, grade,
   glowing word-by-word captions, watermark, encoded with ffmpeg.
7. **Review**: Claude sees one rendered frame per segment and repairs crops or weak shots before the final render.

## Run the engine alone

```bash
uv venv -p 3.11 .venv && uv pip install -p .venv/bin/python -r requirements.txt
ANTHROPIC_API_KEY=... .venv/bin/python engine/dropcut.py make "NASA rockets, then MOGGED, then SpaceX landings" --mode edit
.venv/bin/python engine/dropcut.py make "a weekend at the lake" --mode film --media ~/Pictures/lake
.venv/bin/python engine/dropcut.py recut --job <job> --feedback "slower intro, a different song"
```

Needs `ffmpeg` and `yt-dlp` on the PATH (or in `bin/`). Jobs are kept in `jobs/` when that folder exists, otherwise in
`Niepotrzebne/jobs/`.

## Run the app

```bash
cd relay && npx wrangler deploy && npx wrangler secret put STUDIO_TOKEN
```

Put the Worker address in `relay/relay.url`, then start the studio on the machine that renders. It reads its secrets
from the environment or from `studio.env` in the project root:

```
ANTHROPIC_API_KEY=...        Claude API key
DROPCUTSTUDIO_API_KEY=...    the same value as STUDIO_TOKEN
DROPCUTPAIR_API_KEY=...      the pairing token for your devices
```

```bash
.venv/bin/python server/server.py --relay
```

Open `https://<worker>/#k=<pairing token>` once on each device, or pair a new device with a six-digit code from
"Dodaj urządzenie". On Windows, `server/install-hp.ps1` sets up the environment and ffmpeg. Local development without
the relay: `server/server.py --port 8791`.

## Credits

Fonts: Anton, Montserrat, Inter and Playfair Display, all under the SIL Open Font License 1.1 (`engine/fonts/OFL.txt`).
Face detection: YuNet from the OpenCV Zoo (MIT License).
Rights to the footage and music you cut with are yours to clear.
