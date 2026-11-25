# CCE 2 Test Series

A local, responsive Flask test website built from GSSSB CBRT Adv 378 CCE 2026 papers. The database in `data/papers.json` contains 40 paper-wise tests and 6,000 questions.

## Setup & Run with `uv`

1. Sync the virtual environment and dependencies:

```powershell
uv sync
```

2. Start the server:

```powershell
uv run app.py
```

3. Open `http://127.0.0.1:5000` in your browser. Press `Ctrl+C` in the terminal to stop the server.

## Use on a phone

Connect your phone and PC to the same Wi-Fi, find your PC's IPv4 address using `ipconfig`, and open `http://YOUR-PC-IP:5000` on the phone (allow Python through Windows Firewall on private networks if prompted).

## Project contents

- `app.py` — Flask app and scoring endpoints.
- `pyproject.toml` & `uv.lock` — `uv` project configuration and locked dependencies.
- `data/papers.json` — questions and answer keys for all 40 papers.
- `templates/` — HTML templates (`index.html`, `test.html`).
- `static/` — CSS, JavaScript, and question image assets.
