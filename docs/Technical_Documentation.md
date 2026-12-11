# EnergyPulse AI — Technical Documentation

**Version:** 1.0  
**Status:** Research prototype / single-meter pilot  
**Project:** [EnergyPulse AI](../README.md) · Faculty of Computers and Information Sciences, Mansoura University · 2026/2027

## Contents

- [1. Project overview](#1-project-overview)
- [2. System architecture](#2-system-architecture)
- [3. Dataset and preprocessing](#3-dataset-and-preprocessing)
- [4. Feature engineering and model training](#4-feature-engineering-and-model-training)
- [5. Evaluation and results](#5-evaluation-and-results)
- [6. Runtime forecasting and anomaly detection](#6-runtime-forecasting-and-anomaly-detection)
- [7. API reference](#7-api-reference)
- [8. Database and workspace lifecycle](#8-database-and-workspace-lifecycle)
- [9. Frontend and user workflow](#9-frontend-and-user-workflow)
- [10. Installation and deployment](#10-installation-and-deployment)
- [11. Testing and acceptance checks](#11-testing-and-acceptance-checks)
- [12. Security, limitations and roadmap](#12-security-limitations-and-roadmap)
- [13. Repository reference and team](#13-repository-reference-and-team)

## 1. Project overview

EnergyPulse AI forecasts electricity consumption for the next 24 hours and flags historical readings that deviate substantially from their expected values. Its purpose is to help facility operators prioritize investigation of unusual consumption, rather than to automatically diagnose equipment faults or control equipment.

A user can upload an existing meter export, view the next 24 hourly predictions, inspect deviations and save review decisions. A bundled historical demonstration enables evaluation without an external meter or raw dataset download. The application uses a pretrained model; uploading data does not retrain it.

**Intended users:** facility managers, operations teams and operators who have access to electricity meter exports.

**Core requirements:** hourly kWh forecasts, retrospective deviation detection, human review with a saved note, reproducible model evaluation, input validation and a deployable web application.

## 2. System architecture

The application separates offline model development from runtime inference. FastAPI serves both the API and the static frontend in a single process.

```mermaid
flowchart LR
    subgraph Offline[Offline ML pipeline]
        R[UCI raw meter readings] --> P[Preprocessing notebook]
        P --> F[Feature dataset]
        P --> H[Hourly meter data]
        F --> T[Training and evaluation notebook]
        T --> M[Saved model and metadata]
        T --> E[Evaluation reports]
    end
    subgraph Runtime[FastAPI application]
        A[API routes] --> S[Inference and alert service]
        S --> O[Forecasts and alert events]
        O --> A
        A <--> D[(SQLite workspaces)]
        M --> S
        H --> S
    end
    C[CSV export] --> B[Browser UI]
    B <-->|HTTP and JSON| A
```

| Layer | Technology | Responsibility |
|---|---|---|
| Presentation | HTML, CSS, vanilla JavaScript | Dashboard, uploads, alert review, settings and model report |
| Application | Python, FastAPI, Uvicorn | API routing, validation, workspace lifecycle and static file hosting |
| Inference | XGBoost, pandas, NumPy | Feature generation, prediction, evaluation and alert grouping |
| Persistence | SQLite | Active meter history and review decisions scoped to a browser |
| Research | Jupyter notebooks, matplotlib | Dataset preparation, tuning and held-out evaluation |
| Deployment | Docker, Docker Compose | Single-container runtime, dependencies and health checks |

The same-origin architecture avoids a separate frontend server. There is no frontend compilation step, external database server, live meter ingestion service or message queue in the current implementation.

**Source:** [`api/main.py`](../api/main.py), [`api/service.py`](../api/service.py), [`ui/README.md`](../ui/README.md).

## 3. Dataset and preprocessing

### 3.1 Source data

The public [UCI ElectricityLoadDiagrams20112014 dataset](https://archive.ics.uci.edu/dataset/321/electricityloaddiagrams20112014) contains real electricity readings for 370 Portuguese clients at 15-minute intervals from 2011 to 2014. The original values are in kW. No synthetic or AI-generated data is used for the reported evaluation.

### 3.2 Cleaning and hourly aggregation

[`01_preprocessing.ipynb`](../ml/notebooks/01_preprocessing.ipynb) implements the following procedure:

1. Read the semicolon-separated file with decimal commas and parse its timestamp index.
2. Inspect missing values, negative values, duplicate timestamps, missing intervals and the prevalence of zero readings. Some meters have long zero periods before activity begins.
3. Correct the dataset-specific daylight saving convention: the March transition's affected hour is treated as missing; the aggregated October transition hour is divided by two.
4. Convert every 15-minute kW reading to kWh by multiplying by 0.25, then sum four quarters per hour. An incomplete hour is initially treated as missing.
5. Restrict the analysis window to 2012–2014 and fill missing hours with the same hour of the previous day.
6. Select 20 meters using the training period only. A meter is eligible when its zero-reading share is at most 0.5% and its longest consecutive zero run is at most three hours. Divide eligible meters into 20 consumption quantile groups and select one from each with random seed 42.
7. Export hourly readings and build features for training.

This conversion is specific to the UCI source, whose values are power in kW. The application upload format instead expects **energy in kWh per interval**; it sums four 15-minute energy readings without dividing by four.

### 3.3 Chronological split

| Partition | Dates (inclusive) | Purpose |
|---|---|---|
| Training | 2012-01-01 to 2013-06-30 | Fit model and determine meter scales and selection |
| Validation | 2013-07-01 to 2013-12-31 | Choose model settings and calculate alert thresholds |
| Test | 2014-01-01 to 2014-12-31 | Final held-out evaluation |

Rows without a complete feature history are excluded from the feature dataset. The split is chronological, not random, and test data is not used to choose the model or thresholds.

## 4. Feature engineering and model training

### 4.1 Features

Let `y(t)` denote hourly electricity consumption in kWh at timestamp `t`.

| Feature | Definition |
|---|---|
| `lag_24` | Consumption 24 hours earlier |
| `lag_48` | Consumption 48 hours earlier |
| `lag_168` | Consumption 168 hours (one week) earlier |
| `mean_prev_day` | Mean of the 24 hourly values from `t-47` through `t-24` |
| `hour` | Hour of day (0–23) |
| `dayofweek` | Day of week (Monday = 0) |
| `month` | Calendar month (1–12) |

For each meter, the training-period mean hourly consumption is its scale. The four consumption-derived features and the target are divided by that scale before training. Predictions are multiplied by the relevant scale to recover kWh. Calendar features are not scaled. Runtime predictions are clipped at zero.

### 4.2 Preventing look-ahead leakage

All consumption-derived features for target hour `t` use readings no later than `t-24`. The next 24 forecasts can therefore be generated from readings available at the forecast origin without feeding predicted values back recursively. Meter selection and scaling use training data only; model selection and alert calibration use validation data only.

Notebook 1 checks that the time partitions do not overlap and that changing recent observations (`t-23` through `t`) does not change the features at a selected timestamp. These checks cover important leakage risks but are not a formal proof of every possible data-quality issue.

### 4.3 Model selection

[`02_model_training_evaluation.ipynb`](../ml/notebooks/02_model_training_evaluation.ipynb) trains a shared XGBoost regressor across the 20 selected meters. The reference baseline predicts the same hour's consumption on the previous day (`lag_24`).

| Setting | Value |
|---|---|
| Candidate maximum depths | 4, 6, 8 |
| Maximum boosting iterations | 2,000 |
| Learning rate | 0.05 |
| Early stopping patience | 50 rounds |
| Random seed | 42 |
| Model selection criterion | Lowest mean per-meter validation WAPE |
| Selected maximum depth | 4 |
| Best iteration count recorded in metadata | 85 trees |

The early-stopped estimator is saved as JSON. The metadata records the selected settings, feature order, per-meter scales and calibrated alert thresholds. The runtime loads both artifacts at startup; it does not use the notebooks to respond to requests.

## 5. Evaluation and results

For actual values `y` and predicted values `p`, evaluated per meter:

- **MAE** = mean of `abs(y - p)`, in kWh.
- **RMSE** = square root of mean squared error, in kWh; it penalizes larger errors.
- **WAPE** = `100 × sum(abs(y - p)) / sum(y)`, when total actual consumption is nonzero.

The table reports the arithmetic mean of the individual meter metrics on the held-out 2014 test year.

| Method | MAE (kWh) | RMSE (kWh) | WAPE |
|---|---:|---:|---:|
| Same hour yesterday | 31.95 | 53.28 | 12.12% |
| XGBoost | **29.07** | **43.33** | **10.57%** |

- WAPE decreased by 1.55 percentage points, or approximately 12.8% relative to the baseline.
- XGBoost had lower test WAPE on 16 of the 20 meters.
- Validation WAPE was 10.61%; test WAPE was 10.57%.
- Approximately 1.4% of test hours exceeded the standard alert threshold.

The flagged-hour proportion is not a detection accuracy, precision, recall or false-positive rate. Ground-truth fault labels are not available. Forecast error reduction is not equivalent to measured electricity or cost savings.

**Reproducible outputs:** [`test_results_per_meter.csv`](../ml/outputs/test_results_per_meter.csv), [`flagged_hours_2014.csv`](../ml/outputs/flagged_hours_2014.csv), [`model_meta.json`](../ml/outputs/models/model_meta.json).

## 6. Runtime forecasting and anomaly detection

### 6.1 Inference flow

The runtime loads the serialized model and bundled hourly meter data, then recomputes the 20-meter test summary at startup. For a workspace it:

1. Reads historical readings from the bundled demo or validated CSV stored in SQLite.
2. Sets the forecast origin to one hour after the last available timestamp.
3. Appends 24 future hourly timestamps and constructs the seven model features.
4. Predicts consumption, restores the original kWh scale and clips negative predictions.
5. Computes residuals for usable historical hours, flags unusual deviations and groups them into review events.
6. Returns historical points, 24 future forecasts, alerts and model report metrics as JSON. Stored operator decisions are merged into the returned alert list.

For a known historical meter, scaling uses its training-period average. For a new uploaded meter, the scale is its uploaded-history average. Its residual standard deviation and retrospective report are computed on that uploaded history. This is local calibration and retrospective analysis, not a separately held-out evaluation for the new meter.

### 6.2 Alert rule

Let `sigma` be the standard deviation of forecast residuals for a meter. Known-meter thresholds are calibrated on the validation period. A historical hour is flagged when:

```text
abs(actual_kwh - forecast_kwh) > sensitivity × sigma
```

| Setting | Multiplier | Interpretation |
|---|---:|---|
| More alerts | 2.5 | Lower threshold |
| Standard | 3.0 | Default |
| Fewer alerts | 4.0 | Higher threshold |

The displayed normal band is `[max(0, forecast - threshold), forecast + threshold]`. It is a heuristic residual band, not a statistically calibrated prediction interval. Future readings have no actual values yet and are not flagged until observations are available.

### 6.3 Event aggregation and review

Flagged hours are grouped by direction (spike or drop); up to one intervening non-flagged hour is allowed between same-direction flagged hours. Aggregation totals only flagged hours. Severity uses the largest absolute residual divided by `sigma`: high at 6 or above, medium at 4 or above, low otherwise. The alerts screen covers the latest 60 days relative to the available history.

Each event includes start/end timestamps, flagged-hour count, actual and expected totals, signed excess, percentage deviation, severity and contextual readings. Portuguese holidays are shown as context for the historical dataset only; they are not model features.

Operators can leave an event as `needs_review`, mark it `expected`, or mark it `investigate` with a note. This is a human decision-support workflow, not automatic fault classification.

### 6.4 Historical demonstration

The demo uses meter `MT_155` and sets the forecast origin to **2014-06-19 10:00**. A review example begins on 17 June 2014 at 13:00, with approximately 1,198.5 kWh above forecast across eight flagged hours. This excess is a candidate for investigation, not confirmed waste. Any cost estimate depends on the tariff and is illustrative.

## 7. API reference

Base URL for local use: `http://localhost:8000`. Interactive OpenAPI documentation: `/docs`; schema: `/openapi.json`.

| Method | Route | Request / result |
|---|---|---|
| GET | `/api/health` | Status, model name, metadata tree count, features |
| GET | `/api/dashboard?sensitivity=3` | Current workspace analysis; `dataset: null` for an empty workspace |
| POST | `/api/demo` | Select historical demo and reset its review queue |
| POST | `/api/upload` | Multipart form: `file`, optional `meter_name`; returns summary and warnings |
| POST | `/api/alerts/{alert_id}/decision?sensitivity=3` | JSON decision with status and note |
| DELETE | `/api/alerts/{alert_id}/decision?sensitivity=3` | Undo a saved decision |
| DELETE | `/api/decisions` | Clear all decisions in the current workspace |

`POST /api/reset` is a compatibility alias for the demo route and is excluded from the OpenAPI schema. The API sends `Cache-Control: no-store` for `/api/` responses.

### 7.1 CSV upload contract

```csv
timestamp,kwh
2026-01-01 00:00,12.5
2026-01-01 01:00,11.8
2026-01-01 02:00,11.4
```

The excerpt above illustrates the format only; it is too short to satisfy the minimum history requirement.

| Constraint | Behavior |
|---|---|
| File type and encoding | `.csv`, UTF-8 (BOM accepted) |
| Required columns | `timestamp`, `kwh`; header names are normalized |
| Delimiter | Comma or semicolon; decimal commas accepted with semicolon delimiter |
| Timestamp format | `YYYY-MM-DD HH:MM` or `YYYY-MM-DD HH:MM:SS` (also accepts `T` separator) |
| Readings | Finite, nonnegative interval energy in kWh |
| Sampling interval | Median timestamp spacing of 15 or 60 minutes |
| Minimum history | 28 days |
| Upload size | Up to 20 MB |
| Missing hours | Reject if more than 5%; otherwise use prior-day, prior-week or forward-fill values |
| Duplicate timestamps | Keep the first reading and return a warning |
| Meter name | Trimmed to 40 characters; default if empty |

The frontend performs preliminary checks; the backend validates independently. Fifteen-minute energy values are summed into complete hourly totals. Hourly readings are resampled to hourly means. Leading gaps or gaps that cannot be filled may require the user to re-export a cleaner history; the pilot does not guarantee successful inference for every irregular time series.

### 7.2 Review decision example

```json
{
  "status": "investigate",
  "note": "Check the equipment operating schedule for this period."
}
```

Valid submitted statuses are `expected` and `investigate`. The note is limited to 280 characters. An investigation requires at least three non-whitespace characters. An unknown or unavailable alert returns HTTP 404; invalid sensitivity or decision data returns HTTP 422. Uploads are disabled with HTTP 403 in public demo-only mode.

### 7.3 Example requests

```bash
curl http://localhost:8000/api/health
curl -c ep.cookies -X POST http://localhost:8000/api/demo
curl -b ep.cookies 'http://localhost:8000/api/dashboard?sensitivity=3'
```

Use the alert ID returned by the dashboard when saving or undoing a decision. Preserve the workspace cookie across requests. The public demo sets a Secure cookie and should be accessed over HTTPS.

## 8. Database and workspace lifecycle

The application initializes `data/workspaces.sqlite3` on startup. It has one application table and an expiry index.

```sql
CREATE TABLE IF NOT EXISTS workspaces (
    id TEXT PRIMARY KEY,
    dataset TEXT NOT NULL,
    meter_name TEXT NOT NULL,
    readings TEXT,
    decisions TEXT NOT NULL,
    expires INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS workspace_expiry ON workspaces (expires);
```

| Field | Meaning |
|---|---|
| `id` | Random UUID hex string stored in the browser cookie |
| `dataset` | `demo` or generated identifier for an uploaded meter |
| `meter_name` | Workspace meter label |
| `readings` | Serialized hourly pandas Series in JSON; null for bundled demo |
| `decisions` | JSON mapping event IDs to status and note |
| `expires` | Unix timestamp marking workspace expiration |

The `ep_workspace` cookie is HttpOnly, SameSite=Lax and expires seven days after meter selection. Secure mode is enabled in demo-only mode or with `ENERGYPULSE_SECURE_COOKIE=1`. The database query rejects expired workspaces. Expired records are deleted when a meter is next selected; there is no scheduled purge, so seven-day access expiry is not a guaranteed physical deletion deadline. Selecting a new meter replaces the active dataset and resets decisions. Review decisions persist across refreshes while the workspace is valid.

SQLite access uses parameterized queries and a process-local lock. Inference results are cached in memory with an LRU cache of up to eight entries. The pilot is designed for **one server process**. There are no user accounts, roles, team workspaces or distributed cache. The SQLite file may contain private meter readings and should not be committed or exposed publicly.

## 9. Frontend and user workflow

| Screen | Purpose |
|---|---|
| `index.html` | Empty workspace, historical demo, actual history and next 24 forecasts |
| `upload.html` | Select CSV, validate, inspect summary and submit |
| `alerts.html` | Review queue and status filtering |
| `alert.html` | Event detail, actual vs expected consumption and review decisions |
| `model.html` | Benchmark metrics, error thresholds and sensitivity |
| `settings.html` | Display name, tariff and alert sensitivity |
| `states.html` | Design preview of loading, empty and error states |

The interface uses [`assets/app.js`](../ui/assets/app.js) for API interactions and [`assets/pages.js`](../ui/assets/pages.js) for rendering. Tariff, display-name overrides and sensitivity preferences are held in the browser. The API supplies a default illustrative tariff of EUR 0.15/kWh. A served workspace uses API results; standalone HTML previews use [`assets/data.js`](../ui/assets/data.js), a saved snapshot generated by [`ml/export_ui_data.py`](../ml/export_ui_data.py).

Design references: [UI design PDF](../ui/design/EnergyPulse_UI_Design.pdf), [desktop/tablet/mobile screenshots](../ui/screenshots/), [UI guide](../ui/README.md).

## 10. Installation and deployment

### 10.1 Local Docker deployment

Prerequisites: Docker Engine or Docker Desktop with Compose support, Git, and access to the repository.

```bash
git clone https://github.com/Mohamedadel-prog/EnergyPulse-AI.git
cd EnergyPulse-AI
docker compose up --build
```

Open `http://localhost:8000`. Check status with:

```bash
docker compose ps
curl http://localhost:8000/api/health
```

The Compose configuration publishes port 8000 to `127.0.0.1` only and mounts `./data` at `/app/data` for persistence. The image uses Python 3.12 slim, installs OpenMP support for XGBoost, and includes the model artifacts and bundled historical readings. Health checks use `/api/health`. Stop with `docker compose down`.

### 10.2 Run without Docker

From the repository root using Python 3.12 (a virtual environment is recommended):

```bash
python -m venv .venv
```

Activate the environment (`source .venv/bin/activate` on Linux/macOS, or `.venv\Scripts\Activate.ps1` in Windows PowerShell), then:

```bash
python -m pip install -r api/requirements.txt
python -m uvicorn api.main:app --port 8000
```

The pinned XGBoost version is 3.4.1, with the CPU package used on supported Linux architectures. Keep runtime compatibility with the saved model.

### 10.3 Public demonstration

The repository includes [`render.yaml`](../render.yaml), configured for a Docker web service in demo-only mode. The Docker image supports the host's `PORT` variable and defaults to 8000.

| Variable | Purpose |
|---|---|
| `PORT` | HTTP listening port (default 8000) |
| `ENERGYPULSE_DEMO_ONLY=1` | Disable user CSV uploads and require a Secure cookie |
| `ENERGYPULSE_SECURE_COOKIE=1` | Enable Secure cookies outside demo-only mode (requires HTTPS) |

For an HTTPS public demo, enable demo-only mode, configure `/api/health` as the health endpoint and use persistent storage at `/app/data` if decisions must survive container replacement. The free-service configuration does not establish that a public instance is currently deployed or that its disk is persistent. See the [README](../README.md#public-demo-deployment) for the optional Cloudflare Quick Tunnel procedure.

### 10.4 Reproduce offline training

```bash
python -m pip install -r requirements.txt
```

Download `LD2011_2014.txt` from UCI and place it next to the repository directory. Open and execute the preprocessing notebook, followed by the model training notebook, from `ml/notebooks/`. Notebook 2 can also run directly against the included `ml/data/features.csv.gz` without the raw source file. Optionally regenerate the static UI snapshot with `python ml/export_ui_data.py` from the root. If deploying updated artifacts, rebuild the container.

## 11. Testing and acceptance checks

### 11.1 Existing verification

The repository provides notebook assertions for chronological split separation and feature look-ahead behavior, per-meter held-out evaluation results, a model report, responsive UI screenshots, a runtime health endpoint and server-side input checks. These are distinct from automated end-to-end tests. A dedicated automated API/unit test suite or CI test workflow is not present in the inspected repository tree.

### 11.2 Recommended acceptance checklist

The following checks are intended to be run against a local deployment before delivery. They are expected behaviors derived from the implementation, not a record of newly executed tests.

| ID | Test | Expected outcome |
|---|---|---|
| T01 | Start app; request `/api/health` | HTTP 200 with XGBoost metadata |
| T02 | Open a fresh browser session | Empty workspace and option to add readings or run demo |
| T03 | Select demo; inspect forecast | Meter MT_155; exactly 24 hourly predictions, future actual values null |
| T04 | Inspect demo alert; mark `investigate` with valid note | Decision is saved and persists after refresh |
| T05 | Undo decision | Event returns to `needs_review` |
| T06 | Open another isolated browser session | No access to the first session's active meter or review decisions via normal UI |
| T07 | Upload bundled [sample CSV](../ui/sample/meter_MT_155_sample.csv) locally | Validated history and a generated forecast |
| T08 | Upload CSV missing `kwh` or with negative readings | HTTP 422 and meaningful validation error |
| T09 | Upload history shorter than 28 days or larger than 20 MB | HTTP 422 |
| T10 | Query dashboard with `sensitivity=1` | HTTP 422 |
| T11 | Submit `investigate` with empty note | HTTP 422 |
| T12 | Save or undo a nonexistent alert | HTTP 404 |
| T13 | Attempt upload in public demo-only mode | HTTP 403 |
| T14 | Run notebooks in sequence | Artifacts and held-out metrics reproduced, subject to compatible dependencies |
| T15 | Restart local Docker container with valid existing workspace | Saved decisions remain available with original cookie and bind mount |

Recommended future automation: pytest for feature generation, upload parsing, zero/missing-history edge cases and event grouping; FastAPI integration tests with an isolated SQLite file; browser smoke tests for review workflows; CI with deterministic model artifacts.

## 12. Security, limitations and roadmap

### 12.1 Current security and operational considerations

The app implements server-side upload validation, cookie-scoped access, parameterized SQL, bounded upload size and a public demo-only switch. It is not a production multi-tenant security architecture. Before accepting customer data, add authenticated accounts, authorization, CSRF defenses as appropriate, rate limiting, request limits at the proxy, protected storage, explicit deletion procedures and operational monitoring. Use HTTPS outside localhost. Review cache behavior and storage retention for sensitive customer histories.

### 12.2 Known limitations

| Limitation | Implication |
|---|---|
| One meter per workspace; manual uploads | Not continuous monitoring or fleet management |
| Model evaluated on 20 Portuguese meters in 2014 | Generalization to modern sites and other countries must be validated |
| Features use historical consumption and calendar only | Weather, occupancy, equipment schedule and tariffs are not predictive inputs |
| Uploaded-history scaling and residual calibration | New-site retrospective metrics are not independent held-out validation |
| Alert rule is heuristic, with no labeled fault dataset | Cannot claim diagnostic accuracy or validated fault detection |
| Residual band is not a calibrated prediction interval | Uncertainty coverage is not guaranteed |
| Missing, degenerate or irregular readings | Additional robustness and edge-case tests are required |
| SQLite, local cache and one server process | Scaling and concurrent production workloads require further engineering |
| No field-validated savings | Excess consumption is a review signal; financial and sustainability benefits require measurement |

### 12.3 Proposed roadmap and business validation

1. Validate a real-site pilot with a facility team, using a chronological holdout on the site's data.
2. Capture operator feedback on events and distinguish expected activity from actionable deviations.
3. Measure energy savings after interventions using comparable weather, occupancy and operating conditions; do not count every flagged kWh as wasted energy.
4. Add automated meter ingestion, multiple meters, authenticated team accounts and durable audit history.
5. Improve observability, test coverage, data quality checks, deployment security and model monitoring.

The proposed commercial model is a paid single-building pilot followed by a monthly per-meter subscription. Pricing, customer demand, operating costs and savings are not yet commercially validated. EnergyPulse is positioned as a CSV-first pilot rather than a replacement for full device-integrated energy management platforms. See the [market readiness section](../README.md#market-readiness) for the value proposition, competitive comparison and sustainability idea.

## 13. Repository reference and team

| Resource | Location |
|---|---|
| Setup, overview and business model | [README.md](../README.md) |
| Arabic team guide | [Team_Guide_AR.html](Team_Guide_AR.html) |
| Preprocessing notebook | [01_preprocessing.ipynb](../ml/notebooks/01_preprocessing.ipynb) |
| Training and evaluation notebook | [02_model_training_evaluation.ipynb](../ml/notebooks/02_model_training_evaluation.ipynb) |
| Model metadata | [model_meta.json](../ml/outputs/models/model_meta.json) |
| API routes | [api/main.py](../api/main.py) |
| Inference service | [api/service.py](../api/service.py) |
| Container configuration | [Dockerfile](../Dockerfile), [docker-compose.yml](../docker-compose.yml) |
| UI documentation | [ui/README.md](../ui/README.md) |

**Project team:**

- Mohamed Adel Salah
- Mohamed Diaa El-Sayed
- Sara Ahmed Nabih
- Reham Reda Abdallah
- Abdelbaset Mohamed Abdelbaset

Faculty of Computers and Information Sciences, Mansoura University — Academic Year 2026/2027.
