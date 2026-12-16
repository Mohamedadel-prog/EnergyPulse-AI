# EnergyPulse AI

Forecast the electricity consumption of a meter for every hour, 24 hours in advance, flag hours that
are far from the forecast, and let a person review each alert.

FastAPI serves the dashboard and runs the trained model. A new workspace starts without a meter.
Add a CSV export or open the historical demo to generate forecasts and alerts.

| Evaluation item | Where to look |
|---|---|
| Data and preprocessing | `ml/notebooks/01_preprocessing.ipynb` |
| Model training and evaluation | `ml/notebooks/02_model_training_evaluation.ipynb` |
| The app (model + UI) | `docker compose up`, then open http://localhost:8000 (see **Run the app**) |
| API code | `api/main.py` (routes), `api/service.py` (features, model, alerts) |
| UI screens | `ui/design/EnergyPulse_UI_Design.pdf`, `ui/screenshots/`, `ui/figma/` |
| Technical Documentation | [View documentation](docs/Technical_Documentation.md) |

## Results (test year 2014, never used for training or for choosing settings)

20 meters, day-ahead forecast, average over the meters:

| Method | MAE (kWh) | RMSE (kWh) | WAPE |
|---|---|---|---|
| Baseline: same hour yesterday | 31.95 | 53.28 | 12.12 % |
| **XGBoost** | **29.07** | **43.33** | **10.57 %** |

XGBoost has lower WAPE than the baseline on 16 of the 20 meters. Validation WAPE was 10.61%
and test WAPE was 10.57%.
Alerts: an hour is flagged when the error is larger than 3 x the normal error of that meter
(measured on the validation period). About 1.4 % of the hours in 2014 are flagged.

The 20 meters are chosen with the training period only (2012-01-01 to 2013-06-30), so no information
from the validation or test period is used before the final evaluation.
**Forecast Accuracy: 89.43%**

## Data

UCI *ElectricityLoadDiagrams20112014*: 370 real meters in Portugal, one reading every
15 minutes, 2011-2014. https://archive.ics.uci.edu/dataset/321/electricityloaddiagrams20112014

No synthetic or AI-generated data is used.

## Folder map

```
ml/notebooks/01_preprocessing.ipynb              dataset, quality checks, cleaning, split, features, scaling
ml/notebooks/02_model_training_evaluation.ipynb  baseline, XGBoost, evaluation, alerts
ml/data/hourly_kwh_20_meters.csv                 clean hourly kWh of the 20 meters
ml/data/features.csv.gz                          features ready for the model (output of notebook 1)
ml/outputs/models/xgb_forecaster.json            the trained model
ml/outputs/models/model_meta.json                features, scale per meter, alert thresholds
ml/outputs/test_results_per_meter.csv            test WAPE per meter
ml/outputs/flagged_hours_2014.csv                flagged hours in the test year
ml/export_ui_data.py                             writes the model's output for the UI (ui/assets/data.js)
api/main.py                                      FastAPI server: API routes + serves the UI
api/service.py                                   same features as notebook 1, the saved model, the alert rule of notebook 2
api/requirements.txt                             packages of the server (xgboost pinned to the version that saved the model)
Dockerfile, docker-compose.yml                   run the app in a container
ui/                                              the interface (HTML, CSS, JavaScript; no Streamlit)
```

## Run it again

```
pip install -r requirements.txt
```

1. Download `LD2011_2014.txt` from the UCI page and put it next to the `EnergyPulse-AI` folder.
2. Open `ml/notebooks/01_preprocessing.ipynb` and run all cells (a few minutes).
3. Open `ml/notebooks/02_model_training_evaluation.ipynb` and run all cells.
4. Optional: `python ml/export_ui_data.py` refreshes the numbers shown in the UI.

Notebook 2 also runs without the raw file, because `ml/data/features.csv.gz` is already included.

## Run the app

**With Docker** (Docker Desktop must be running), from the `EnergyPulse-AI` folder:

```
docker compose up --build
```

Open [the local workspace](http://localhost:8000). Stop it with `Ctrl+C`, or `docker compose down`.
Check the Docker health status with `docker compose ps` and the model status at
[`/api/health`](http://localhost:8000/api/health).

**Without Docker**, from the `EnergyPulse-AI` folder:

```
pip install -r api/requirements.txt
uvicorn api.main:app --port 8000
```

### Final demo

1. Open the URL in a fresh browser session and click **Run live demo**. The model uses historical
   readings for meter MT_155 in Portugal up to 19 June 2014.
2. Point out the seven-day history and the next 24 hourly forecasts. Open **Review a consumption spike**
   to inspect the 17 June event at 13:00. Across the eight flagged hours the meter used about
   1,198.5 kWh more than expected. Show the actual and expected readings and the cost estimate.
3. Choose **Flag to investigate** and enter `Check the equipment operating schedule for this period.`
   Refresh to show the saved decision, then open **Model report** for the benchmark against
   the same-hour-yesterday forecast.

For the local upload walkthrough, select **Add readings** → **Use the sample file** or upload a real
CSV export with `timestamp,kwh`, at least 28 days of history, and hourly or 15-minute readings.
The app checks the file on both sides of the connection before showing the forecast.

The active meter and review decisions are scoped to a browser cookie and saved to
`data/workspaces.sqlite3` for up to seven days from meter selection. The local Docker bind mount
keeps workspaces across restarts. Use one server process for this pilot.

### Public demo deployment

Build the included Dockerfile on a container host and set `ENERGYPULSE_DEMO_ONLY=1` for an HTTPS
demo. It accepts only the bundled historical scenario. The image listens on port 8000 by default
and honors the host's `PORT` setting. Configure the host to check `GET /api/health` and attach a
volume at `/app/data` if demo reviews should survive a container replacement.

For a temporary presentation URL from Docker Desktop, run the public demo in a separate
container and point a Cloudflare Quick Tunnel at it.

```sh
docker build -t energypulse-ai .
docker run -d --name energypulse-demo -e ENERGYPULSE_DEMO_ONLY=1 energypulse-ai
docker run -d --name energypulse-demo-tunnel --network container:energypulse-demo cloudflare/cloudflared:latest tunnel --no-autoupdate --protocol http2 --url http://127.0.0.1:8000
docker logs energypulse-demo-tunnel
```

The HTTPS link stays available while Docker Desktop and both containers are running.
[Cloudflare Quick Tunnel documentation](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/)

### Market readiness

**Value proposition** — Facilities teams can turn an electricity meter export into the next 24
hourly forecasts and a review queue. An operator can see which deviations to investigate and save
a follow-up note with the alert.

| Alternative | What it offers | Where EnergyPulse fits |
|---|---|---|
| Manual spreadsheet and same-hour-yesterday forecast | Familiar workflow for reviewing past consumption and a simple baseline | The model builds 24 hourly predictions and flags deviations. On the 20-meter test, WAPE was 10.57% versus 12.12% for the baseline. |
| Schneider Electric EcoStruxure Power Monitoring Expert | Device-integrated power monitoring with dashboards, alarms and reporting | EnergyPulse offers a CSV-first, single-meter pilot focused on hourly forecasts and operator follow-up. [Schneider Electric product overview](https://www.se.com/in/en/product-range/61280-power-monitoring-expert/) |

**Business and sustainability idea** — Offer facilities managers a paid single-building pilot, then
a monthly subscription priced per monitored meter. Use off-hours spikes to identify candidate
waste. After an operator adjusts a schedule, compare kWh across periods with similar occupancy
and weather to estimate savings.

**Limitations** — The app analyzes one meter per workspace using uploaded history. Automatic
meter ingestion and team accounts are future work. The evaluation used 20 Portuguese meters in
2014. Each new site needs its own accuracy check. An alert identifies a deviation that requires
operator review. Fault detection accuracy and energy savings still need field validation.

### API

| Method | Path | Does |
|---|---|---|
| GET | `/api/health` | model loaded, features |
| GET | `/api/dashboard?sensitivity=3` | current browser workspace, or `dataset: null` for a new visitor |
| POST | `/api/upload` (form fields `file`, `meter_name`) | validate and open a CSV in the local workspace |
| POST | `/api/demo` | open the historical meter and start a fresh review queue |
| POST / DELETE | `/api/alerts/{id}/decision` | save or undo a review decision |
| GET | `/docs` | interactive API documentation (made by FastAPI) |

The plain-file design preview uses the saved snapshot in `ui/assets/data.js`. The served
workspace loads forecasts and alerts through the API.

## Project Team

EnergyPulse AI was developed by:

- Mohamed Adel Salah
- Mohamed Diaa El-Sayed
- Sara Ahmed Nabih
- Reham Reda Abdallah
- Abdelbaset Mohamed Abdelbaset

Faculty of Computers and Information Sciences  
Mansoura University — Academic Year 2026/2027

---

Thank you for exploring EnergyPulse AI!
