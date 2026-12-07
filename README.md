# Aiyori Hub

A local hub for watching anime and **studying languages** with your own videos: organized library with AniList covers and metadata, airing calendar, built-in downloads via `aria2c`, optional LAN mobile access, and a **Study Player** with dual subtitles, contextual word explanations, TTS audio, and an SRS Notebook.

Everything runs locally on your PC (`http://127.0.0.1:18770`). No mandatory account and no paid APIs.

## Installation (Windows)

### Option 1: Installer (`v1.0.0`)
1. Download `AiyoriHub-Setup-1.0.0.exe` from the **Releases** page.
2. Run the installer (per-user install in `%LOCALAPPDATA%\AiyoriHub`, no administrator privileges required).
3. Launch **Aiyori Hub** from the Start Menu or Desktop shortcut; the local server starts and opens in your browser automatically.

### Option 2: Run from source
1. Make sure **Python 3.12** is installed.
2. Run `1_Instalar.bat` to create the `venv`, install dependencies, and download `aria2c` into `bin\`.
   - Pass `1_Instalar.bat /sem-aria2` to skip downloading `aria2c`.
3. Run `2_Iniciar_Hub.bat` to start the server and open the Hub in your browser.

## Key Features

- **Local Library & AniList**: recursive folder scanning with automatic episode recognition (`[Group] Title - 02 (1080p).mkv`, `Title S01E02`, etc.), AniList matching, manual match correction, **Continue Watching**, **Discover**, and public **My Lists**.
- **Airing Calendar**: weekly and monthly airing schedule highlighting titles in your library.
- **Study Player**:
  - Embedded subtitles (ASS/SRT/WebVTT) and external subtitle files (`.srt`/`.ass`), audio track switching, and automatic MKV/HEVC transcoding via FFmpeg.
  - **Dual subtitles** (support translation + clickable original track), **Student Mode**, **Spoiler Mode** (blurred helper subtitle), customizable subtitle spacing/styling, and OP/ED chapter skipping.
  - **Built-in translation & explanation engine**: click any word in the subtitle to inspect its contextual meaning, listen to pronunciation (**Edge TTS** or offline **Kokoro ONNX**), and save entries to the **Study Notebook** with spaced repetition (SRS) and per-series glossary. Works with your own free API key (e.g., Google AI Studio / Groq) configured in **Settings**.
- **Providers & Downloads**:
  - Generic drivers for **RSS**, **JSON**, and **Torznab** feeds (including local presets for Prowlarr and Jackett in `hub/providers/catalog.json`; active profiles are stored in `data/providers/*.json`).
  - Filter by episode, quality, and packs with per-file selection, managed by `aria2c` with optional automatic subtitle pre-translation on completion.
- **Mobile Mode (LAN)**: opt-in local network access with PIN pairing (`/pair`) and responsive mobile layout.
- **Multilingual UI & Maintenance**: interface available in `pt-BR`, `en`, `es`, and `ja`, ZIP backup/restore, and video cache management.

## Player Shortcuts

| Shortcut | Action |
|---|---|
| `Space` | Play / Pause |
| `Alt+←` / `Alt+→` | Previous / Next line |
| `Alt+R` | Repeat current line |
| `Alt+S` | Save phrase to Notebook |
| `Alt+D` / `Alt+I` | Student Mode / Invert highlight |
| `Alt+F` | Fullscreen |
| `Esc` | Close |

## Tests

The test suite runs 100% offline (AniList, LLMs, feeds, and `aria2c` are mocked locally; test media is generated via FFmpeg):

```powershell
venv\Scripts\python.exe tests\test_hub.py
```

## License

This project is licensed under the [MIT License](LICENSE).

For third-party notices and licenses of bundled components (FFmpeg, aria2, Kokoro ONNX, ONNX Runtime, edge-tts, espeak-ng, phonemizer, etc.), see [licenses/THIRD_PARTY_LICENSES.txt](licenses/THIRD_PARTY_LICENSES.txt).
