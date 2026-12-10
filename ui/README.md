# EnergyPulse AI - interface

Plain HTML, CSS and JavaScript. No framework, no build step, **no Streamlit**.
The FastAPI server (`api/`) serves these pages at http://localhost:8000 and the screens read the
model's answers from `/api/...`. See the main README to start it.

| File | Screen |
|----|----|
| `index.html` | Start with an empty workspace, add readings or open the historical demo. Once a meter is loaded, see actuals, forecasts and alerts. |
| `upload.html` | Add readings: choose a CSV, check it, confirm |
| `alerts.html` | Alerts list with status filter |
| `alert.html` | Alert review and decision |
| `model.html` | Model report: accuracy against the baseline, alert rule |
| `settings.html` | Meter name, tariff, alert sensitivity |
| `states.html` | Index of every screen and every state (loading, empty, errors) |

- `design/EnergyPulse_UI_Design.pdf` is the design board for the evaluation.
- `screenshots/` has every screen at desktop (1440), tablet (820) and phone (390) width.
- `assets/app.js` holds the API calls (`EP.load`, `EP.decide`, `EP.undo`); `assets/pages.js` draws each screen.
- The upload screen checks the CSV in the browser, then sends it to `/api/upload`, which checks it
  again and runs the model on it.
- The server saves the active meter and review decisions in a cookie-scoped workspace. Tariff,
  meter display name overrides and sensitivity preferences are kept in the browser.
- `assets/data.js` is a saved snapshot of the model's output (made by `ml/export_ui_data.py`). It is
  used only when a page is opened as a plain file without the server.

Use `states.html` in the plain-file preview to inspect the design states.
