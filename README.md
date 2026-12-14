# llama.cpp Windows Web Manager

![llama.cpp Windows Web Manager](llama.cpp-windows-web-manager.png)

A Windows tray application that runs [llama.cpp](https://github.com/ggml-org/llama.cpp)
`llama-server` behind a management web UI, with Caddy as the reverse proxy and
optional Tailscale Serve or Funnel for remote access.

## Features

- **Model manager** – load, stop, restart, and globally unload GGUF models from
  a web UI, with per-model toggles for vision (`mmproj`), web search, and MTP
  speculative decoding, plus automatic pairing of MTP draft models and
  multimodal projection (`mmproj`) files.
- **Flexible context sizes** – choose from context sizes generated between
  `LLAMA_MIN_CONTEXT_SIZE` and `LLAMA_MAX_CONTEXT_SIZE` (power-of-two steps).
- **Performance tuning** – flash attention, quantized KV cache, and KV-cache
  reuse (`--cache-reuse N`) are configurable from `.env`.
- **ComfyUI integration** – optionally starts [ComfyUI](https://github.com/comfyanonymous/ComfyUI)
  on a dedicated port at launch, proxies it at `/8188/`, and adds an
  **Open ComfyUI** entry to the tray menu.
- **Built-in web research** – an optional agentic web-search tool backed by
  DuckDuckGo and safe, public-only URL fetching.
- **Reverse proxy** – Caddy exposes llama.cpp (`/8080/`), the management UI
  (`/8081/`), and ComfyUI (`/8188/`) on a single port.
- **Remote access** – optional Tailscale Serve (tailnet-only) or Tailscale
  Funnel (public internet) exposes Caddy over HTTPS without port forwarding.
- **System tray** – starts minimized, clean shutdown of every child process.

## Architecture

Everything runs from a single entry point, `app.py`:

```text
                    ┌─────────────────────────────────────────────┐
                    │                  app.py                     │
                    │                                             │
  llama-server ─────┤  model process (0.0.0.0:8080)               │
  ComfyUI ──────────┤  image server (0.0.0.0:8188, optional)      │
                    │  management UI (Waitress/Flask 0.0.0.0:8081)│
                    │  reverse proxy  (Caddy 0.0.0.0:8082)        │
                    │  remote access  (tailscale, optional)       │
                    └─────────────────────────────────────────────┘
```

- `llama-server` on `0.0.0.0:8080` – the model inference server, spawned only
  when you load a model from the UI.
- ComfyUI on `0.0.0.0:8188` – the image-generation web UI, started at launch
  when `LOAD_COMFY_UI=true`.
- Waitress/Flask on `0.0.0.0:8081` – the management web UI and REST API.
- Caddy on `0.0.0.0:8082` – single entry point; `/8080/` proxies to llama.cpp,
  `/8081/` to the management UI, and `/8188/` to ComfyUI.
- `tailscale` – started only when `ENABLE_TAILSCALE=true`, forwarding the
  tailnet or public HTTPS URL to Caddy.

ComfyUI is proxied under `/8188/` and is also reachable directly at
`http://<lan-or-tailscale-ip>:8188/`. Subpath hosting works because the bundled
ComfyUI frontend derives its API base from the current URL path.

When Tailscale is enabled the routes are:

```text
https://<machine>.<tailnet>.ts.net/8080/  -> llama.cpp
https://<machine>.<tailnet>.ts.net/8081/  -> management UI
https://<machine>.<tailnet>.ts.net/8188/  -> ComfyUI
```

## Requirements

- Windows with **Python 3.11+** (`py -3.11` in the instructions below).
- `llama-server.exe` (from a llama.cpp release, e.g. CUDA build).
- `caddy.exe` (single static binary from <https://caddyserver.com/download>).
- Tailscale (the Windows client) – only if you want remote access.
- ComfyUI (optional) – only when `LOAD_COMFY_UI=true`; the manager uses the
  installation's own `.venv\Scripts\python.exe`.
- A `models` folder containing GGUF files.

## Windows setup

Open PowerShell in the project directory:

```powershell
Set-Location "C:\Users\%LOCALAPPDATA%\OneDrive\Documents\llama.cpp Windows Web Manager"
```

Create the virtual environment and install dependencies:

```powershell
py -3.11 -m venv .venv
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
python -m pip install -r .\requirements.txt
```

Copy `.env.example` to `.env` and adjust the paths and options for your machine
(the checked-in `.env` is ignored by git and already configured for this PC).

## Running

Start the entire stack with one command:

```powershell
.\.venv\Scripts\python.exe .\app.py
```

On Windows this starts a notification-area icon:

- **Double-click** – open the settings page.
- **Right-click** – open Settings, open the llama.cpp UI, open ComfyUI (when
  enabled), or choose **Exit**.
- **Exit** cleanly stops Waitress, Caddy, the Tailscale Serve/Funnel endpoint
  (when enabled), ComfyUI, and any llama-server process loaded by the UI.

To start minimized without a PowerShell window (e.g. from a desktop or
Startup-folder shortcut):

```powershell
Start-Process .\.venv\Scripts\pythonw.exe -ArgumentList ".\app.py" -WorkingDirectory "C:\Users\%LOCALAPPDATA%\OneDrive\Documents\llama.cpp Windows Web Manager"
```

When launched with `pythonw.exe`, always stop the application from the tray
icon's **Exit** command.

For console-only operation without a tray icon:

```powershell
.\.venv\Scripts\python.exe .\app.py --no-tray
```

In console-only mode, `Ctrl+C` performs the same clean shutdown.

### Process and log behavior

Child executables are started with `CREATE_NO_WINDOW` (no console windows). Caddy
and an enabled Tailscale Serve/Funnel endpoint write their output to nowhere;
llama-server output is kept in a bounded in-memory buffer and also appended to
`logs\manager.log` (rotated at 2 MB, up to 4 files). ComfyUI's high-volume output
is kept only in the website console. The log file is useful when the app is
started with `pythonw.exe`, where there is no console. Startup URL announcements
are printed to the console when one is present.

## Remote access with Tailscale

Tailscale creates a private network between your devices (a tailnet) without
opening inbound firewall ports. `app.py` starts `tailscale serve` (tailnet-only)
or `tailscale funnel` (public internet) and points it at Caddy. The feature is
disabled by default:

```dotenv
ENABLE_TAILSCALE=false
```

### Setup

1. Install the Tailscale Windows client from <https://tailscale.com/download>
   and sign in (`tailscale up`).
2. Enable HTTPS certificates for your tailnet in the admin console
   (<https://login.tailscale.com/admin/dns>) so Serve/Funnel can provision a
   certificate.
3. Set these in `.env`:

   ```dotenv
   ENABLE_TAILSCALE=true
   TAILSCALE_MODE=serve
   TAILSCALE_HTTPS_PORT=443
   ```

4. Start the app as usual. The console and startup log print the HTTPS URL, for
   example `https://my-pc.example-tailnet.ts.net/8081/`.

`tailscale.exe` is resolved from `TAILSCALE_PATH`, the default install location
`C:\Program Files\Tailscale\tailscale.exe`, `PATH`, or the project directory.

### Serve vs Funnel

- `TAILSCALE_MODE=serve` (default) – reachable only by devices signed in to your
  tailnet. Nothing is exposed to the public internet.
- `TAILSCALE_MODE=funnel` – reachable from the public internet. Funnel is limited
  to HTTPS ports `443`, `8443`, or `10000`, and Funnel must be allowed by your
  tailnet policy.

Both modes proxy the same Caddy routes:

```text
https://<machine>.<tailnet>.ts.net/8080/  -> llama.cpp
https://<machine>.<tailnet>.ts.net/8081/  -> management UI
https://<machine>.<tailnet>.ts.net/8188/  -> ComfyUI
```

The HTTPS URL is detected automatically from `tailscale status --json`. If the
startup log says the URL could not be determined, make sure the Tailscale client
is signed in and `tailscale status` reports `Running`.

`tailscale serve`/`funnel` runs in the foreground under `app.py`, so it stops
when the app exits instead of leaving a persistent background configuration.

## ComfyUI

The optional ComfyUI integration is controlled by `LOAD_COMFY_UI`:

```dotenv
LOAD_COMFY_UI=true
COMFY_UI_DIR=C:\Users\%USERNAME%\AppData\Local\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI
COMFY_UI_HOST=0.0.0.0
COMFY_UI_PORT=8188
COMFY_UI_ENABLE_MANAGER=true
COMFY_UI_EXTRA_MODEL_PATHS_CONFIG=C:\Users\%USERNAME%\AppData\Roaming\Comfy Desktop\instance-model-paths\inst-1790346569122.yaml
COMFY_UI_INPUT_DIRECTORY=C:\Users\%USERNAME%\AppData\Local\Comfy-Desktop\ComfyUI-Shared\input
COMFY_UI_OUTPUT_DIRECTORY=C:\Users\%USERNAME%\AppData\Local\Comfy-Desktop\ComfyUI-Shared\output
```

When enabled, `app.py` starts ComfyUI from `COMFY_UI_DIR` using its own virtual
environment (`COMFY_UI_PYTHON`, defaulting to
`<COMFY_UI_DIR>\.venv\Scripts\python.exe`) and runs:

```text
python.exe -s main.py --listen <host> --port <port>
  [--enable-manager]
  [--extra-model-paths-config <yaml>]
  [--input-directory <path>] [--output-directory <path>]
```

The optional arguments are only added when the matching variable is set. Empty
`COMFY_UI_EXTRA_MODEL_PATHS_CONFIG`, `COMFY_UI_INPUT_DIRECTORY`, and
`COMFY_UI_OUTPUT_DIRECTORY` values omit their flags.

ComfyUI starts automatically with the application; there are no start/stop
controls in the management page. Its output is mixed into the website console
under the `comfy-ui` source, and the tray menu gains an **Open ComfyUI** entry.
Exiting the application stops the ComfyUI instance it started, but leaves an
instance that was launched manually alone.

If ComfyUI cannot start (missing installation, unavailable virtual environment,
or files still locked during boot), the manager logs `ComfyUI not started: ...`
and keeps starting llama.cpp, Caddy, Tailscale, and the management UI. It retries
the ComfyUI start up to three times, 20 seconds apart, before giving up.

ComfyUI is reachable through Caddy at `/8188/` and directly at
`http://localhost:8188/` (or `http://<lan-or-tailscale-ip>:8188/`). Subpath
hosting requires a recent ComfyUI frontend that derives its API base from
`location.pathname`; upgrade ComfyUI if the page loads but API calls fail under
`/8188/`.

## Whisper.cpp (API only)

The optional whisper.cpp server at `C:\whisper.cpp` is managed entirely through
the API. It has no panel, tray entry, or startup message. It is **not** started
automatically.

- Executable: `C:\whisper.cpp\whisper-server.exe`
- Model: `C:\whisper.cpp\models\model.bin` (or the configured `WHISPER_MODEL`)
- Host/port: `0.0.0.0:8189`

```dotenv
WHISPER_DIR=C:\whisper.cpp
WHISPER_SERVER_PATH=C:\whisper.cpp\whisper-server.exe
WHISPER_MODELS_DIR=C:\whisper.cpp\models
WHISPER_MODEL=
WHISPER_HOST=0.0.0.0
WHISPER_PORT=8189
```

Control it through the manager API:

```text
GET  /api/whisper/status    current process state
POST /api/whisper/start     start whisper-server
POST /api/whisper/stop      stop whisper-server
POST /api/whisper/restart   restart whisper-server
```

Example:

```powershell
curl.exe -m 30 -X POST "https://<machine>.<tailnet>.ts.net/8081/api/whisper/start"
```

Once running, the whisper HTTP API is available directly on port `8189`
(for example, `POST http://<lan-or-tailscale-ip>:8189/inference`). whisper-server
output appears in the management console under the `whisper-server` source and
in `logs\manager.log`. The manager stops a whisper-server it started when the
app exits.

## Model management

**Unload models** in the Model Library header stops every running llama-server
process (freeing all GGUF models) and asks a running ComfyUI instance to unload
its models and free memory. The individual **Unload** button on a model card
only stops the current llama-server process.

### File naming conventions

Files containing `mmproj` are hidden from the model list. A matching projection
file is attached automatically. The `mmproj` filename is derived from the model
name without the quantization token, so a model named `model-name-q4-mtp.gguf`
looks for `model-name-mtp-mmproj.gguf`.

Display names remove both the internal `-mtp` marker and any `-q<number>`
quantization token, while the original filename remains available for applying
MTP launch options. The quantization is shown separately in the model list in
uppercase after the file size, for example
`model-name-q4-mtp.gguf · 21.11 GB · Q4`.

Active-parameter tokens are shown in uppercase: a name containing `a3b` or
`e4b` (any number, such as `a22b`) is displayed as `A3B` or `E4B`. Parameter
sizes also get an uppercase `B` (`35b` → `35B`), and hyphens in the display name
become spaces — for example, `qwen4-35b-q4-a3b-part1.gguf` is shown as
`Qwen4 35B A3B`.

### Split models

GGUF models split across multiple files appear as one model card. Two naming
styles are recognized:

- **Standard** – `model-00001-of-00002.gguf`, `model-00002-of-00002.gguf`;
  only the first part is listed, and llama.cpp finds the rest itself.
- **Part suffix** – `model-part1.gguf`, `model-part2.gguf` (also `-part-1`,
  `_part1`, or `part1`). The manager creates hard links with the standard
  numbered names inside `<MODELS_DIR>\.split-aliases` and passes the first link
  to llama-server. If hard links are unavailable, it falls back to symbolic
  links. The alias folder is not scanned as a model.

The card's size is the sum of all parts, and the companions (`mmproj`, MTP
draft) are looked up from the base name without the part suffix and with or
without the quantization token. For example, for
`qwen4-35b-a3b-q4-part1.gguf` + `qwen4-35b-a3b-q4-part2.gguf`, the manager
attaches:

```text
qwen4-35b-a3b-mmproj.gguf       (or qwen4-35b-a3b-q4-mmproj.gguf)
qwen4-35b-a3b-mtp.gguf          (or qwen4-35b-a3b-q4-mtp.gguf)
```

The `mmproj` file enables the vision toggle and is passed as `--mmproj`; the
MTP file is hidden from the model list, enables the MTP toggle, and is passed
as `--model-draft` with `--spec-type draft-mtp`.

### MTP (multi-token prediction)

MTP can come from two sources:

- **Single file** – the main GGUF itself contains the MTP head and no matching
  draft exists (a name like `model-name-q4-mtp.gguf` on its own). The manager
  launches it with `--spec-type draft-mtp --spec-draft-n-max`.
- **Separate draft file** – the draft shares the same base name as the main
  model, with or without the quantization token, e.g. main `model-name-q4.gguf`
  paired with `model-name-mtp.gguf` or `model-name-q4-mtp.gguf`. The `-mtp`
  file is recognized as a draft, hidden from the model list, and the main card
  launches with `--model-draft ...` followed by the same `--spec-type` flags.

In both cases the model card shows the `MTP` feature badge. MTP is enabled by
default for models that support it. Use the `MTP` toggle on the model card (or
pass `"use_mtp": false` in the API) to disable speculative decoding and launch
without the `--model-draft` / `--spec-type` flags.

## Web search and research agent

When web search is enabled for a session, the management UI adds an
agentic-search chat. llama-server receives an MCP server configuration
(`web_search.py`) that:

- runs searches through DuckDuckGo (via the `ddgs` package),
- fetches and extracts readable text and links from public URLs,
- blocks access to localhost/private addresses and validates all redirects,
- caps fetched content (`WEB_FETCH_MAX_CHARS`) and search turns
  (`WEB_SEARCH_MAX_TURNS`).

Enable it per session from the UI, or pass `"web_search": true` in the API.
Web search uses DuckDuckGo (`ddgs`) by default, so no separate search engine
needs to be installed or configured.

## Configuration reference

`app.py` reads these values from `.env`. Settings without a "default" are
required and will fail startup if missing.

| Variable | Default | Purpose |
|---|---|---|
| `FRONTEND_DIR` | `<project>/frontend` | Static frontend directory |
| `MODELS_DIR` | `<project>/models` | Directory scanned for GGUF models |
| `LLAMA_SERVER_PATH` | `<project>/llama-server.exe` | llama-server executable |
| `LLAMA_HOST` | `0.0.0.0` | llama-server bind host |
| `LLAMA_PORT` | `8080` | llama-server bind port |
| `LLAMA_DEFAULT_CONTEXT_SIZE` | – | Default context size shown in the UI |
| `LLAMA_MIN_CONTEXT_SIZE` | `16384` | Smallest selectable context size |
| `LLAMA_MAX_CONTEXT_SIZE` | `131072` | Largest selectable context size |
| `LLAMA_DEFAULT_REASONING_BUDGET` | `8192` | Default reasoning budget shown in the UI |
| `LLAMA_MIN_REASONING_BUDGET` | `1024` | Smallest selectable reasoning budget |
| `LLAMA_MAX_REASONING_BUDGET` | `16384` | Largest selectable reasoning budget |
| `LLAMA_ALIAS` | – | Model alias passed as `--alias` |
| `LLAMA_LOAD_MMPROJ_BY_DEFAULT` | `true` | Load MMPROJ by default in the UI |
| `LLAMA_WEB_SEARCH_BY_DEFAULT` | `true` | Enable Web Search by default in the UI |
| `LLAMA_MTP_BY_DEFAULT` | `true` | Enable MTP by default in the UI |
| `LLAMA_MTP_SPEC_TYPE` | – | Spec type for MTP, e.g. `draft-mtp` |
| `LLAMA_MTP_DRAFT_N_MAX` | – | `--spec-draft-n-max` value |
| `LLAMA_NO_MMPROJ_OFFLOAD` | – | Adds `--no-mmproj-offload` when `true` |
| `LLAMA_FLASH_ATTN` | `false` | Adds `--flash-attn on` when `true` |
| `LLAMA_KV_CACHE_TYPE_K` | `off` | Key cache type `4`, `8`, or `off`; maps to `--cache-type-k` |
| `LLAMA_KV_CACHE_TYPE_V` | `off` | Value cache type `4`, `8`, or `off`; maps to `--cache-type-v` |
| `LLAMA_CACHE_REUSE` | `0` | Adds `--cache-reuse N`; `0` omits the flag |
| `LLAMA_GPU_LAYERS` | `auto` | Adds `-ngl auto`, `-ngl all`, or `-ngl N` (0–999); `auto` lets llama.cpp fit layers to free VRAM |
| `LLAMA_BATCH_SIZE` | `0` | Adds `-b N`; `0` omits the flag |
| `LLAMA_UBATCH_SIZE` | `0` | Adds `-ub N`; `0` omits the flag |
| `LLAMA_PARALLEL` | `0` | Adds `-np N` (0–8192); `0` omits the flag |
| `LLAMA_CORS_ORIGINS` | *(empty)* | Adds `--cors-origins <value>`; empty keeps llama-server's default |
| `LLAMA_ALLOW_UNAUTHENTICATED_TOOLS` | `true` | Adds `--allow-unauthenticated-tools` when web search/MCP tools are enabled |
| `WEB_LOG_LINES` | – | Max in-memory console lines kept for the website |
| `TRAY_ENABLED` | – | Show the notification-area icon when `true` |
| `TRAY_TOOLTIP` | – | Tray icon tooltip text |
| `FLASK_HOST` | – | Management UI bind host |
| `FLASK_PORT` | – | Management UI bind port |
| `CADDY_PATH` | `<project>/caddy.exe` | Caddy executable |
| `CADDYFILE_PATH` | `<project>/Caddyfile` | Caddy configuration |
| `CADDY_PORT` | `8082` | Caddy bind port |
| `ENABLE_TAILSCALE` | `false` | Start `tailscale serve`/`funnel` when `true` |
| `TAILSCALE_PATH` | `C:\Program Files\Tailscale\tailscale.exe` | Path to `tailscale.exe`; falls back to `PATH` and the project folder |
| `TAILSCALE_MODE` | `serve` | `serve` (tailnet-only) or `funnel` (public) |
| `TAILSCALE_HTTPS_PORT` | `443` | HTTPS port exposed by Tailscale |
| `LOAD_COMFY_UI` | `false` | Start and show the ComfyUI integration when `true` |
| `COMFY_UI_DIR` | `%LOCALAPPDATA%\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI` | ComfyUI installation folder |
| `COMFY_UI_PYTHON` | `<COMFY_UI_DIR>\.venv\Scripts\python.exe` | Python executable used to run ComfyUI |
| `COMFY_UI_MAIN` | `<COMFY_UI_DIR>\main.py` | ComfyUI entry script |
| `COMFY_UI_HOST` | `0.0.0.0` | ComfyUI bind host |
| `COMFY_UI_PORT` | `8188` | ComfyUI bind port |
| `COMFY_UI_ENABLE_MANAGER` | `true` | Adds `--enable-manager` when `true` |
| `COMFY_UI_EXTRA_MODEL_PATHS_CONFIG` | *(empty)* | Adds `--extra-model-paths-config <yaml>` |
| `COMFY_UI_INPUT_DIRECTORY` | *(empty)* | Adds `--input-directory <path>` |
| `COMFY_UI_OUTPUT_DIRECTORY` | *(empty)* | Adds `--output-directory <path>` |
| `WHISPER_DIR` | `C:\whisper.cpp` | whisper.cpp installation folder |
| `WHISPER_SERVER_PATH` | `<WHISPER_DIR>\whisper-server.exe` | whisper-server executable |
| `WHISPER_MODELS_DIR` | `<WHISPER_DIR>\models` | Folder where the whisper model is looked up |
| `WHISPER_MODEL` | *(empty)* | Explicit model path; empty auto-detects `model.bin` or the only `.bin`/`.gguf` |
| `WHISPER_HOST` | `0.0.0.0` | whisper-server bind host |
| `WHISPER_PORT` | `8189` | whisper-server bind port |
| `WHISPER_LANGUAGE` | *(empty)* | Optional `-l` value, for example `auto` or `en` |
| `WEB_SEARCH_MAX_RESULTS` | `5` | Max results per search (1–20) |
| `WEB_SEARCH_TIMEOUT` | `15` | Per-request timeout in seconds (1–120) |
| `WEB_FETCH_MAX_CHARS` | `30000` | Max characters extracted per URL (2000–100000) |
| `WEB_SEARCH_MAX_TURNS` | `15` | Max agentic search turns (2–50) |

Caddy also reads the host and port variables (`LLAMA_*`, `FLASK_*`, and
`COMFY_UI_*`) from the environment passed by `app.py`, so ports must match
between the Caddyfile and `.env`. The ComfyUI route falls back to
`127.0.0.1:8188` when `COMFY_UI_HOST`/`COMFY_UI_PORT` are unset.

### How the llama-server command is built

`app.py` builds an argument list (never a shell string) from the selected model
plus these settings:

```text
llama-server -m <model> [-c <context>]
  [--flash-attn on]                  when LLAMA_FLASH_ATTN=true
  [-ngl auto|all|N]                 from LLAMA_GPU_LAYERS (auto by default)
  [--cache-type-k q4_0|q8_0]         when LLAMA_KV_CACHE_TYPE_K is 4/8
  [--cache-type-v q4_0|q8_0]         when LLAMA_KV_CACHE_TYPE_V is 4/8
  --reasoning-budget N
  [-b N]                             when LLAMA_BATCH_SIZE>0
  [-ub N]                            when LLAMA_UBATCH_SIZE>0
  [-np N]                            when LLAMA_PARALLEL>0 (0–8192)
  [--cache-reuse N]                  when LLAMA_CACHE_REUSE>0
  --alias <alias>
  [--cors-origins <origins>]         when LLAMA_CORS_ORIGINS is set
  --host 0.0.0.0 --port 8080
  [--model-draft <draft>]            when MTP enabled and a draft file exists
  [--spec-type draft-mtp --spec-draft-n-max N]  when MTP enabled and the model supports it
  [--jinja --ui-mcp-proxy --mcp-servers-json ... --ui-config ...]  when web search enabled
  [--allow-unauthenticated-tools]    when web search is enabled and LLAMA_ALLOW_UNAUTHENTICATED_TOOLS=true
```

## API

All requests and responses are JSON. Status codes: `200` on success, `400` for
bad input, `409` for runtime conflicts, `413` for oversized bodies, `500` for
unexpected errors.

| Method | Route | Purpose |
|---|---|---|
| `GET` | `/health` | Liveness probe |
| `GET` | `/api/models` | List loadable models |
| `GET` | `/api/status` | Current model process state |
| `POST` | `/api/start` | Load or reload with `model`, optional `context_size`, `load_mmproj`, `web_search`, `use_mtp` |
| `POST` | `/api/stop` | Unload the current model |
| `POST` | `/api/unload-all` | Stop every llama-server process and unload ComfyUI models |
| `POST` | `/api/restart` | Restart with optional `context_size`, `load_mmproj`, `web_search`, `use_mtp` |
| `GET` | `/api/command?model=name.gguf&context_size=16384&load_mmproj=true&web_search=false&use_mtp=false` | Safe command preview |
| `GET` | `/api/metrics` | CPU, RAM, GPU, and VRAM sample |
| `GET` | `/api/logs?limit=120` | Recent in-memory llama-server and ComfyUI output |
| `POST` | `/api/logs/clear` | Clear the website console |
| `GET` | `/api/comfy/status` | ComfyUI process state |
| `POST` | `/api/comfy/start` | Start ComfyUI |
| `POST` | `/api/comfy/stop` | Stop the detected ComfyUI process |
| `GET` | `/api/whisper/status` | whisper-server process state |
| `POST` | `/api/whisper/start` | Start whisper-server on port 8189 |
| `POST` | `/api/whisper/stop` | Stop the detected whisper-server process |
| `POST` | `/api/whisper/restart` | Restart whisper-server |

All process commands use argument lists, `shell=False`, validated model
filenames, and absolute paths.

## Troubleshooting

- **The app does not start automatically at login** – open
  `logs\manager.log`; startup errors, service exits, and retries are written
  there. Caddy and Tailscale are retried up to 10 times instead of stopping the
  whole app, so a slow Tailscale service no longer prevents startup. Also check
  **Task Manager → Startup apps** to confirm the Startup-folder shortcut is
  enabled, and run `python app.py --no-tray` from a console to see live errors.
- **`(CORS) skip non-localhost origin: http://192.168.x.x:8080`** – llama-server
  is rejecting browser origins that are not `localhost`. Set
  `LLAMA_CORS_ORIGINS` to the exact origin, e.g.
  `http://192.168.100.9:8080`, or to `*` to allow any origin. Prefer a specific
  origin on untrusted networks.
- **`server tools, MCP servers or MCP proxy are enabled on a non-loopback address without an API key`** – newer llama.cpp builds refuse to start in this configuration. Keep
  `LLAMA_ALLOW_UNAUTHENTICATED_TOOLS=true` (the default) to pass
  `--allow-unauthenticated-tools`, or bind llama-server to `127.0.0.1` with
  `LLAMA_HOST=127.0.0.1`. Only allow unauthenticated tools on a trusted network.
- **`--cors-origins *` security warning** – llama-server warns when CORS allows
  all origins without an API key. For LAN or public use, either restrict
  `LLAMA_CORS_ORIGINS` to a specific origin or set an API key on llama-server.
- **Tailscale URL not shown** – make sure the Tailscale client is installed and
  signed in, HTTPS certificates are enabled for the tailnet, and
  `tailscale status` reports `Running`.
- **Tailscale Serve/Funnel does not start** – run `tailscale serve status` (or
  `tailscale funnel status`) to inspect existing configuration, confirm
  `TAILSCALE_MODE`, and for Funnel use port 443, 8443, or 10000.
- **Port conflicts** – llama-server, Flask, and Caddy use 8080, 8081, and 8082;
  ComfyUI uses 8188. Change them together in `.env`; Caddy reads the same
  variables, and Tailscale always targets `CADDY_PORT`.
- **Large MoE model generates only a few tokens/s** – newer llama.cpp builds
  auto-fit layers to free VRAM (`--fit on`). Setting `LLAMA_GPU_LAYERS=999`
  disables that fitting and can force most of the model onto the CPU. Keep
  `LLAMA_GPU_LAYERS=auto` so llama.cpp distributes the model itself.
- **ComfyUI does not start** – confirm `LOAD_COMFY_UI=true`, `COMFY_UI_DIR`
  contains `main.py` and `.venv\Scripts\python.exe`, the optional
  `COMFY_UI_EXTRA_MODEL_PATHS_CONFIG` file exists, and port `COMFY_UI_PORT` is
  free. Startup errors also appear in the website console.
- **Model not listed** – verify the file is a `.gguf` under `MODELS_DIR` and is
  not a `-mtp` draft or `-mmproj` projection file (those are intentionally
  hidden and attached to their main model).

## Security notes

- Never publish credentials stored in `.env`.
- Tailscale Funnel exposes llama.cpp and the management UI to the entire
  internet. Prefer `TAILSCALE_MODE=serve` for tailnet-only access, and consider
  restricting `LLAMA_CORS_ORIGINS` and enabling an API key.
- `fetch_url` blocks local and private-network addresses by design.
- Responses include `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`,
  `X-Frame-Options: DENY`, and `Referrer-Policy: same-origin`.
- When exposing llama-server publicly, consider restricting
  `LLAMA_CORS_ORIGINS` and enabling an API key.
