# AutoClip

[Português](README.md) · **English**

![AutoClip](docs/img/banner-en.png)

## About

AutoClip turns long videos and live streams into vertical (9:16) clips with captions, title, hashtags, cover and your brand. It runs on your computer (Windows, Linux or macOS) or on GitHub Actions.

## Contents

[Demo](#demo) · [How it works](#how-it-works) · [Install](#install) · [Usage](#usage) · [Your brand](#your-brand) · [Channels](#channels) · [GitHub Actions](#github-actions) · [Troubleshooting](#troubleshooting) · [Privacy](#privacy) · [Responsible use](#responsible-use)

## Demo

![The four layouts in motion](docs/video/demo-en.gif)

![Layouts](docs/img/formatos-en.png)

These use a test video drawn by code (`demo.py`). [Watch as MP4](docs/video/demo-en.mp4).

## How it works

![Steps](docs/img/fluxo-en.png)

## Install

![Installation animation](docs/video/install-en.gif)

[MP4 video](docs/video/install-en.mp4). The terminal in the video is an illustrative animation with shortened output.

### Windows 10 or 11

1. On this page: **Code > Download ZIP**, then extract the folder.
2. Double-click `instalar.bat`. It installs whatever is missing (Python, FFmpeg and Deno, through `winget`) plus the libraries.
3. Answer the assistant: language (`en`), your handle, website and Gemini key.
4. Test it from a terminal in the folder:

```powershell
.\autoclip.bat demo
```

### Linux and macOS

Install Python 3.10+, FFmpeg and [Deno](https://docs.deno.com/runtime/). Then:

```sh
sh instalar.sh
.venv/bin/python demo.py
```

### Gemini key (free)

1. Open <https://aistudio.google.com/apikey> and sign in with a Google account.
2. Click **Create API key**.
3. Paste it into the assistant (`autoclip.bat configurar`).

Without a key AutoClip still cuts and frames, and uses YouTube automatic captions when available. With a key it also picks the moment from speech, transcribes, translates and writes title, description and hashtags. The free tier has a daily limit.

## Usage

On Linux and macOS, replace `.\autoclip.bat` with `.venv/bin/python clipper.py`. Option names are in Portuguese.

```powershell
.\autoclip.bat "https://www.youtube.com/watch?v=YOUR_VIDEO"
```

```powershell
.\autoclip.bat "C:\Videos\my-stream.mp4" --canal "My Channel"
```

Or double-click `autoclip.bat` and paste the link.

| Option | Meaning |
|---|---|
| `--inicio 600` | start at second 600 |
| `--duracao 90` | clip length in seconds (over 240 is split into parts) |
| `--modo gameplay`, `noticia` or `preencher` | force a layout (`preencher` fills the whole screen) |
| `--cam-pos top-left` | webcam corner |
| `--sem-legenda`, `--no-captions` | faster, no captions |
| `--canal "Name"` | channel name shown on the video |
| `--auto` | clip a new video from the active channels |
| `--live "Name" --live-link URL` | follow a live stream and clip while it runs |

Each clip is saved in `saida/<id>/`: `final.mp4`, `capa.jpg` (cover), `legendas.json` (captions) and `meta.json` (title, description, hashtags).

Wrong word? Edit `legendas.json` and run:

```powershell
.\autoclip.bat --legenda saida/CLIP_ID
```

To change framing, edit `layout` in `meta.json` and use `--rerender saida/CLIP_ID`.

## Your brand

Edit `marca.json`:

| Field | Meaning |
|---|---|
| `idioma` | `pt` or `en`: language of captions, titles and on-video text |
| `arroba` | shown as "Follow @you" |
| `site` | your website |
| `chamada_criador`, `chamada_seguir` | `null` uses the default text, `""` hides it |
| `logo` | transparent PNG at `template/logo.png` (optional) |

## Channels

`canais.json` lists the channels for automatic mode. Replace `SEU_CANAL`, set the color, set `idioma` to the language spoken and change `ativo` to `true`.

## GitHub Actions

1. Fork the repository.
2. Under **Settings > Secrets and variables > Actions**, create `GEMINI_API_KEY`.
3. In the **Actions** tab, open **cortes** and click **Run workflow**.

Clips are kept as an artifact for 1 day. In a public repository other signed-in GitHub users can download them; use a private repository if that matters. YouTube often blocks GitHub servers, so running locally is more reliable.

## Troubleshooting

Start with:

```powershell
.\autoclip.bat configurar --check
```

| Problem | Fix |
|---|---|
| "ffmpeg not found" right after installing | close the terminal and open a new one |
| YouTube asks to confirm you are not a bot | run `instalar.bat` again to update; try another network |
| No captions | check the Gemini key and daily limit |
| Webcam in the wrong place | use `--cam-pos` |
| Slow or failing GPU render | set `CLIPPER_CODIFICADOR=x264` |

The engine's terminal messages are in Portuguese; the installer and the check are bilingual.

## Privacy

Video is processed on your computer. With a key set, audio excerpts, frames and text are sent to Google (Gemini) and, if used, audio goes to Groq. Keys stay in `.env`, which Git ignores.

## Responsible use

Only clip videos you own or have permission to use, and follow each platform's terms.

## License

[MIT](LICENSE). Outfit and Archivo fonts: SIL Open Font License (`template/OFL-*.txt`). YuNet face detector: [OpenCV Zoo](https://github.com/opencv/opencv_zoo).
