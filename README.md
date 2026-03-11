# llm-down

English | [中文](./README.zh.md)

![Python](https://img.shields.io/badge/Python-3.10%2B-blue)
![Platform](https://img.shields.io/badge/Platform-Windows%20%7C%20Linux%20%7C%20macOS-green)
![Status](https://img.shields.io/badge/Status-Active-success)

llm-down is an LLM availability probe tool for OpenAI-compatible APIs, designed for model health checks, gateway validation, scheduled monitoring, and result archiving.

- Web console: configuration, manual runs, scheduler, result browsing & download
- CLI batch probing: automation-friendly for scripts and CI jobs
- Local persistence: SQLite stores job history and probe results

## Table of Contents

- [Screenshots](#screenshots)
- [Features](#features)
- [Project Structure](#project-structure)
- [Requirements](#requirements)
- [Quick Start](#quick-start)
- [Configuration](#configuration)
- [CLI Usage](#cli-usage)
- [Output](#output)
- [Build EXE (Windows)](#build-exe-windows)
- [Contributing](#contributing)
- [Security Notes](#security-notes)
- [Roadmap](#roadmap)
- [License](#license)

## Screenshots

![Web Console](images/Snipaste_2026-03-10_18-25-40.png)
![Jobs and Results](images/Snipaste_2026-03-10_18-25-27.png)

## Features

- Supports `chat` / `responses` / `embeddings` probe methods
- Supports manual model list and automatic model discovery
- Supports tuning: concurrency, timeout, retries
- Supports minute-level scheduling and history tracking
- Supports JSON / CSV export for analysis and archiving

## Project Structure

```text
.
├─ llm_probe_web.py         # Web server entry (scheduler + APIs)
├─ llm_model_probe.py       # CLI probe entry
├─ llm_probe_webui/         # Static frontend assets
├─ llm_probe_config.json    # Runtime config (auto-generated when missing)
├─ llm_probe_data.sqlite3   # Runtime database (generated after startup)
├─ build_exe.ps1            # Windows PowerShell build script
└─ llm-probe.spec           # PyInstaller spec
```

## Requirements

- Python 3.10+
- Windows / Linux / macOS
- Network access to your target LLM gateway (OpenAI-compatible API)

## Quick Start

### 1) Set API Key (recommended: environment variable)

```powershell
$env:OPENAI_API_KEY = "your_api_key"
```

### 2) Start the Web console

```powershell
python .\llm_probe_web.py --host 0.0.0.0 --port 8008
```

### 3) Open in browser

```text
http://127.0.0.1:8008/
```

## Configuration

The app reads `llm_probe_config.json` from the runtime directory and auto-creates it when missing.

```json
{
  "base_url": "http://127.0.0.1:3000",
  "api_key": "",
  "api_key_env": "OPENAI_API_KEY",
  "methods": ["chat", "responses", "embeddings"],
  "models": "",
  "concurrency": 32,
  "timeout_s": 10,
  "retries": 1,
  "schedule_enabled": true,
  "schedule_every_min": 10
}
```

Key fields:

- `api_key`: direct secret value, do not commit to Git
- `api_key_env`: environment variable name for the secret (recommended: `OPENAI_API_KEY`)
- `models`: empty means auto-discovery; otherwise a comma-separated model list
- `schedule_enabled` / `schedule_every_min`: scheduled probing settings

## CLI Usage

```powershell
python .\llm_model_probe.py `
  --base-url "http://127.0.0.1:3000" `
  --api-key-env OPENAI_API_KEY `
  --methods "chat,responses,embeddings" `
  -j 16 `
  --timeout 25 `
  --retries 1 `
  --out ".\probe_result"
```

Common options:

- `--models "gpt-4o-mini,text-embedding-3-large"`: probe specific models
- `--models-file .\models.txt`: read models from file (one per line)
- `--out`: output prefix, generates both `.json` and `.csv`

## Output

- Web console shows per-job summary, per-model details, and supports download
- CLI output:
  - `xxx.json`: full job metadata and results
  - `xxx.csv`: flattened model-level results for spreadsheet analysis

## Build EXE (Windows)

```powershell
.\build_exe.ps1
```

Default output:

```text
dist\llm-probe.exe
```

## Contributing

Issues and PRs are welcome:

1. Fork this repo
2. Create a branch (for example `feat/xxx`)
3. Commit changes with clear context
4. Open a Pull Request

Before submitting:

- Do not commit real API keys or sensitive configs
- Include repro steps or usage examples when applicable
- Keep docs and code in sync

## Security Notes

- Prefer environment variables for API keys; avoid hard-coding secrets
- Consider ignoring local DB/log/result files via `.gitignore`
- If a secret is leaked, rotate it immediately and scrub Git history if necessary

## Roadmap

- More compatibility strategies and probe templates
- Aggregated reports and trend views
- Containerized deployment option
- Test suite and CI workflows

## License

MIT License. See [LICENSE](./LICENSE).
