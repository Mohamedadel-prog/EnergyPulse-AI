"""EnergyPulse AI - the model behind the API.

Everything here follows the two notebooks:
  * the same 7 features as Notebook 1 (all of them use data that is at least 24 hours old),
  * the same scaling (consumption divided by the meter's average),
  * the trained XGBoost model saved by Notebook 2,
  * the same alert rule as Notebook 2: |actual - forecast| > 3 x the meter's usual error (std).
"""
import html
import io
import json
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
from dateutil.easter import easter
import xgboost
from xgboost import XGBRegressor

ROOT = Path(__file__).resolve().parents[1]
MODEL_DIR = ROOT / "ml" / "outputs" / "models"
DEMO_FILE = ROOT / "ml" / "data" / "hourly_kwh_20_meters.csv"

DEMO_METER = "MT_155"                      # the example meter of the notebooks
DEMO_NOW = pd.Timestamp("2014-06-19 10:00")  # the demo shows the meter as it was on this day (inside the test year)
TEST_START, TRAIN_END, VAL_END = "2014-01-01", "2013-06-30 23:00", "2013-12-31 23:00"
KWH_COLUMNS = ["y", "lag_24", "lag_48", "lag_168", "mean_prev_day"]
ALERT_DAYS = 60                            # the alerts screen lists the last 60 days
MAX_GAP_HOURS = 1                          # flagged hours with <= 1 normal hour between them = one alert
MIN_DAYS, MAX_MISSING = 28, 0.05           # upload rules


# --------------------------------------------------------------------------- model
class Model:
    def __init__(self):
        self.meta = json.loads((MODEL_DIR / "model_meta.json").read_text())
        saved = ".".join(map(str, json.loads((MODEL_DIR / "xgb_forecaster.json").read_text())["version"]))
        if not xgboost.__version__.startswith(saved.rsplit(".", 1)[0]):
            print(f"WARNING: the model was saved with xgboost {saved} but {xgboost.__version__} is installed. "
                  f"Install xgboost=={saved} (pip install -r api/requirements.txt), or the forecasts can be wrong.")
        self.features = self.meta["features"]
        self.xgb = XGBRegressor(n_jobs=2)
        self.xgb.load_model(MODEL_DIR / "xgb_forecaster.json")
        self.meters = pd.read_csv(DEMO_FILE, index_col=0, parse_dates=True)
        # each known meter's training-period average, exactly as Notebook 1 computes it
        self.scales = self.meters.loc[:TRAIN_END].mean().to_dict()
        self.all_meters = self._evaluate_all_meters()

    def predict(self, feats, scale):
        """features in kWh -> forecast in kWh (same steps as Notebook 2)."""
        X = feats[self.features].copy()
        for col in ["lag_24", "lag_48", "lag_168", "mean_prev_day"]:
            X[col] = X[col] / scale
        return np.maximum(self.xgb.predict(X) * scale, 0)

    def _evaluate_all_meters(self):
        """Test-year (2014) results of the 20 meters, recomputed with the saved model."""
        rows, flagged, hours = [], 0, 0
        for m in self.meters.columns:
            f = build_features(self.meters[m]).dropna()
            f = f.loc[TEST_START:]
            f["xgb"] = self.predict(f, self.scales[m])
            rows.append({"baseline": metrics(f.y, f.lag_24), "xgb": metrics(f.y, f.xgb)})
            flagged += int(((f.y - f.xgb).abs() > self.meta["alert_threshold_kwh_per_meter"][m]).sum())
            hours += len(f)
        avg = {k: {c: float(np.mean([r[k][c] for r in rows])) for c in ("mae", "rmse", "wape")} for k in ("baseline", "xgb")}
        wins = sum(r["xgb"]["wape"] < r["baseline"]["wape"] for r in rows)
        return {"avg": avg, "wins": int(wins), "meters": len(rows),
                "flagged_pct": flagged / hours * 100, "flagged_per_meter_month": flagged / len(rows) / 12}


# --------------------------------------------------------------------------- features (Notebook 1, step 7)
def build_features(y):
    df = pd.DataFrame({"y": y})
    df["lag_24"] = y.shift(24)
    df["lag_48"] = y.shift(48)
    df["lag_168"] = y.shift(168)
    df["mean_prev_day"] = y.shift(24).rolling(24).mean()
    df["hour"] = df.index.hour
    df["dayofweek"] = df.index.dayofweek
    df["month"] = df.index.month
    return df


def metrics(actual, pred):
    err = actual - pred
    total = actual.sum()
    return {"mae": float(err.abs().mean()), "rmse": float(np.sqrt((err ** 2).mean())),
            "wape": float(err.abs().sum() / total * 100) if total else None}


def portugal_holidays(years):
    """Public holidays in Portugal (the UCI meters) - shown on an alert as context only."""
    days = set()
    for y in years:
        e = easter(y)
        days |= {date(y, 1, 1), e - timedelta(days=2), e, date(y, 4, 25), date(y, 5, 1),
                 date(y, 6, 10), date(y, 8, 15), date(y, 12, 8), date(y, 12, 25)}
        if not 2013 <= y <= 2015:
            days |= {e + timedelta(days=60), date(y, 10, 5), date(y, 11, 1), date(y, 12, 1)}
    return days


# --------------------------------------------------------------------------- upload checks
def read_upload(raw_bytes, filename):
    """Check an uploaded CSV with the same rules as the upload screen.
    Returns (hourly kWh series or None, errors, warnings, summary)."""
    esc = html.escape
    if not filename.lower().endswith(".csv"):
        return None, [f"<b>{esc(filename)} is not a CSV file.</b> Export the readings as a .csv file."], [], None
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None, ["<b>The file could not be read as text.</b> Save it as CSV (UTF-8) and try again."], [], None
    first = text.splitlines()[0] if text.strip() else ""
    sep = ";" if (";" in first and "," not in first) else ","
    try:
        df = pd.read_csv(io.StringIO(text), sep=sep, dtype=str)
    except Exception:
        return None, ["<b>The file is not a valid CSV table.</b>"], [], None
    df.columns = [c.strip().lower() for c in df.columns]
    missing = [c for c in ("timestamp", "kwh") if c not in df.columns]
    if missing:
        what = f"Columns {missing[0]} and {missing[1]} are" if len(missing) == 2 else f"Column {missing[0]} is"
        return None, [f"<b>{what} missing.</b> The first row must name the columns "
                      f"timestamp and kwh. This file has: {esc(', '.join(df.columns)) or 'no names'}."], [], None
    if df.empty:
        return None, ["<b>The file is empty.</b> It needs a header row and at least four weeks of readings."], [], None

    errors, warnings = [], []
    where = lambda rows: f"line{'s' if len(rows) > 1 else ''} {', '.join(map(str, rows[:3]))}" + (f" and {len(rows) - 3} more" if len(rows) > 3 else "")
    stamps = df["timestamp"].str.strip().str.replace("T", " ", regex=False)
    t = pd.to_datetime(stamps, format="%Y-%m-%d %H:%M", errors="coerce")          # same format as the upload screen
    t = t.fillna(pd.to_datetime(stamps, format="%Y-%m-%d %H:%M:%S", errors="coerce"))
    raw_kwh = df["kwh"].str.strip()
    if sep == ";":
        raw_kwh = raw_kwh.str.replace(",", ".", regex=False)
    v = pd.to_numeric(raw_kwh, errors="coerce").replace([np.inf, -np.inf], np.nan)
    lines = df.index + 2                                    # +1 header, +1 because lines start at 1
    bad_date = list(lines[t.isna()])
    bad_num = list(lines[t.notna() & v.isna()])
    negative = list(lines[t.notna() & (v < 0)])
    if bad_date:
        errors.append(f"<b>{len(bad_date)} date{'s are' if len(bad_date) > 1 else ' is'} not readable</b> ({where(bad_date)}). Write dates as 2014-06-19 07:00.")
    if bad_num:
        errors.append(f"<b>{len(bad_num)} reading{'s are' if len(bad_num) > 1 else ' is'} not a number</b> ({where(bad_num)}). Leave out the row if the reading is unknown.")
    if negative:
        errors.append(f"<b>{len(negative)} reading{'s are' if len(negative) > 1 else ' is'} below zero</b> ({where(negative)}). Consumption cannot be negative.")
    s = pd.Series(v.values, index=t).loc[lambda x: x.index.notna() & x.notna() & (x >= 0)]
    if s.empty:
        return None, errors or ["<b>No usable readings were found.</b>"], warnings, None

    s = s.sort_index()
    dup = int(s.index.duplicated().sum())
    s = s[~s.index.duplicated()]
    every = float(pd.Series(s.index).diff().dt.total_seconds().div(60).median()) if len(s) > 1 else 60.0
    if every not in (15.0, 60.0):
        errors.append(f"<b>Readings must be every 15 minutes or every hour.</b> This file has one about every {round(every)} minutes.")
        return None, errors, warnings, None
    days = (s.index[-1] - s.index[0]).total_seconds() / 86400 + every / 1440
    if days < MIN_DAYS:
        errors.append(f"<b>Not enough history.</b> The forecast needs at least {MIN_DAYS} days of readings; this file covers {int(days)}.")
    if every == 15:
        hourly = s.resample("1h").sum(min_count=4)          # 4 quarters of kWh -> kWh in the hour
        warnings.append("Readings are every 15 minutes. They are added up to hourly totals.")
    else:
        hourly = s.resample("1h").mean()
    gaps = int(hourly.isna().sum())
    if gaps / len(hourly) > MAX_MISSING:
        errors.append(f"<b>Too many readings are missing</b> ({gaps:,} of {len(hourly):,} hours). Export the file again for a period without long gaps.")
    elif gaps:
        hourly = hourly.fillna(hourly.shift(24)).fillna(hourly.shift(168)).ffill()   # past values only
        warnings.append(f"{gaps:,} hour{'s are' if gaps > 1 else ' is'} missing. Each gap is filled with the same hour of the previous day.")
    if dup:
        warnings.append(f"{dup:,} repeated timestamp{'s were' if dup > 1 else ' was'} found. Only the first reading is kept.")
    if errors:
        return None, errors, warnings, None
    summary = {"rows": int(len(s)), "hours": int(len(hourly)), "every": int(every), "days": int(days),
               "from": s.index[0].strftime("%Y-%m-%d %H:%M"), "to": s.index[-1].strftime("%Y-%m-%d %H:%M"),
               "totalKwh": round(float(s.sum()), 1)}
    return hourly.astype(float), [], warnings, summary


# --------------------------------------------------------------------------- one meter -> everything the screens show
def day(t, month="%b"):
    """'19 Jun 2014' (built by hand: the short day format is not the same on Windows and Linux)."""
    return f"{t.day} {t.strftime(month)} {t.year}"


def r(x, n=1):
    return None if x is None or pd.isna(x) else round(float(x), n)


def group_alerts(d, std):
    rows = []
    f = d[d.flag].assign(direction=lambda x: np.where(x.y > x.xgb, "spike", "drop"))
    for direction, g in f.groupby("direction"):
        new_event = g.index.to_series().diff() > pd.Timedelta(hours=MAX_GAP_HOURS + 1)
        for _, ev in g.groupby(new_event.cumsum()):
            excess = float((ev.y - ev.xgb).sum())
            ratio = float(((ev.y - ev.xgb).abs() / std).max())
            rows.append({"start": ev.index[0], "end": ev.index[-1] + pd.Timedelta(hours=1), "hours": len(ev),
                         "direction": direction, "actual": float(ev.y.sum()), "expected": float(ev.xgb.sum()),
                         "excess": excess, "pct": excess / max(float(ev.xgb.sum()), 1e-9) * 100,
                         "severity": "high" if ratio >= 6 else "medium" if ratio >= 4 else "low"})
    return pd.DataFrame(rows).sort_values("start").reset_index(drop=True) if rows else pd.DataFrame()


def analyze(model, y, *, meter_id, meter_name, dataset, multiplier=3.0, decisions=None):
    """y = hourly kWh of one meter (past only). Returns the JSON the UI screens read."""
    decisions = decisions or {}
    known = meter_id in model.scales
    # scale: the training average for the 20 known meters, the average of the uploaded history otherwise
    scale = model.scales[meter_id] if known else float(y.mean())

    now = y.index[-1] + pd.Timedelta(hours=1)
    future_index = pd.date_range(now, periods=24, freq="h")
    ext = pd.concat([y, pd.Series(np.nan, index=future_index)])
    f = build_features(ext)
    f = f[f[["lag_24", "lag_48", "lag_168", "mean_prev_day"]].notna().all(axis=1)].copy()
    f["xgb"] = model.predict(f, scale) if scale > 0 else 0.0
    past, future = f[f.y.notna()].copy(), f.loc[future_index]

    # usual error of the model on this meter (Notebook 2, step 6)
    if known:
        std = model.meta["alert_threshold_kwh_per_meter"][meter_id] / 3       # measured on the validation period
        evaluated = past.loc[TEST_START:]                                     # never seen in training
        eval_label = f"{day(evaluated.index[0])} - {day(evaluated.index[-1])} (test year, never used in training)"
    else:
        std = float((past.y - past.xgb).std())                                # the model never saw this meter
        evaluated = past
        eval_label = f"{day(evaluated.index[0])} - {day(evaluated.index[-1])} (your uploaded readings)"
    thr = multiplier * std
    past["flag"] = (past.y - past.xgb).abs() > thr
    past["lo"] = (past.xgb - thr).clip(lower=0)
    past["hi"] = past.xgb + thr
    future = future.assign(lo=(future.xgb - thr).clip(lower=0), hi=future.xgb + thr, flag=False)
    holidays = portugal_holidays(range(y.index[0].year, now.year + 1)) if known else set()

    def points(d, with_actual=True):
        return [{"t": t.strftime("%Y-%m-%dT%H:%M"), "actual": r(x.y) if with_actual else None, "expected": r(x.xgb),
                 "lo": r(x.lo), "hi": r(x.hi), "flag": bool(x.flag) if with_actual else False} for t, x in d.iterrows()]

    alerts_from = max(past.index[0], now - pd.Timedelta(days=ALERT_DAYS))
    events = group_alerts(past.loc[alerts_from:], std)
    out_alerts = []
    for _, x in (events.sort_values("start", ascending=False).iterrows() if len(events) else []):
        aid = f"{dataset}-{x.start:%Y%m%d%H}"
        d = decisions.get(aid, {})
        win = past.loc[x.start - pd.Timedelta(hours=18):x.end + pd.Timedelta(hours=17)]
        first = past.loc[x.start]
        out_alerts.append({
            "id": aid, "start": x.start.strftime("%Y-%m-%dT%H:%M"), "end": x.end.strftime("%Y-%m-%dT%H:%M"),
            "hours": int(x.hours), "direction": x.direction, "actual": r(x.actual), "expected": r(x.expected),
            "excess": r(x.excess), "pct": r(x.pct), "severity": x.severity, "holiday": x.start.date() in holidays,
            "normalLo": r(first.lo), "normalHi": r(first.hi), "status": d.get("status", "needs_review"),
            "note": d.get("note", ""), "series": points(win)})

    today, day_label = past.loc[now.normalize():], "Today"
    if today.empty:                                   # the readings end at midnight: show the last full day
        today, day_label = past.loc[now.normalize() - pd.Timedelta(days=1):], "Yesterday"
    month_spikes = events[(events.direction == "spike") & (events.start >= now.normalize().replace(day=1))] if len(events) else events
    m_this, m_base = metrics(evaluated.y, evaluated.xgb), metrics(evaluated.y, evaluated.lag_24)
    months = max((evaluated.index[-1] - evaluated.index[0]).days / 30.44, 1)
    year_events = group_alerts(evaluated.assign(flag=(evaluated.y - evaluated.xgb).abs() > thr), std)
    a = model.all_meters
    sample = y.loc[now - pd.Timedelta(weeks=8):].round(2).rename("kwh").rename_axis("timestamp")
    sample.index = sample.index.strftime("%Y-%m-%d %H:%M")

    return {
        "live": True, "dataset": dataset,
        "meter": {"id": meter_id, "name": meter_name, "dataFrom": y.index[0].strftime("%Y-%m-%d"),
                  "dataTo": y.index[-1].strftime("%Y-%m-%dT%H:%M"), "known": known},
        "now": now.strftime("%Y-%m-%dT%H:%M"),
        "tariff": {"value": 0.15, "currency": "EUR"},
        "today": {"actual": r(today.y.sum()), "expected": r(today.xgb.sum()),
                  "pct": r((today.y.sum() / today.xgb.sum() - 1) * 100) if len(today) and today.xgb.sum() > 0 else 0,
                  "hours": len(today), "label": day_label, "date": today.index[0].strftime("%Y-%m-%d") if len(today) else None},
        "month": {"excessKwh": r(month_spikes.excess.sum() if len(month_spikes) else 0), "alerts": int(len(month_spikes))},
        "next24": {"total": r(future.xgb.sum()), "peak": r(future.xgb.max()), "peakAt": future.xgb.idxmax().strftime("%Y-%m-%dT%H:%M"),
                   "low": r(future.xgb.min()), "lowAt": future.xgb.idxmin().strftime("%Y-%m-%dT%H:%M")},
        "accuracy": {"wape": r(m_this["wape"], 2), "baselineWape": r(m_base["wape"], 2)},
        "history": points(past.loc[now - pd.Timedelta(days=7):]),
        "forecast": points(future, with_actual=False),
        "alerts": out_alerts,
        "alertWindow": f"since {day(alerts_from, '%B')}",
        "report": {
            "evaluatedOn": eval_label, "trainedOn": "1 Jan 2012 - 30 Jun 2013", "settingsChosenOn": "1 Jul - 31 Dec 2013",
            "meters": a["meters"], "wins": a["wins"], "meanKwh": r(evaluated.y.mean(), 1),
            "thisMeter": [{"key": "baseline", "label": "Same hour yesterday (baseline)", **{k: r(v, 2) for k, v in m_base.items()}},
                          {"key": "xgb", "label": "XGBoost (in use)", **{k: r(v, 2) for k, v in m_this.items()}}],
            "allMeters": [{"key": k, "label": lab, **{c: r(a["avg"][k][c], 2) for c in ("mae", "rmse", "wape")}}
                          for k, lab in (("baseline", "Same hour yesterday (baseline)"), ("xgb", "XGBoost (in use)"))],
            "stdMultiplier": multiplier, "thresholdKwh": r(thr, 1), "errorStdKwh": r(std, 1),
            "stdMeasuredOn": "the validation period (Jul - Dec 2013)" if known else "your uploaded readings",
            "flaggedHoursPct": r(a["flagged_pct"], 1), "flaggedHoursPerMeterMonth": r(a["flagged_per_meter_month"], 0),
            "alertsEvaluated": {"total": int(len(year_events)), "perMonth": r(len(year_events) / months, 1)},
        },
        "sensitivity": {"multiplier": multiplier, "levels": [
            {"label": lab, "multiplier": k,
             "alertsPerMonth": r(len(group_alerts(evaluated.assign(flag=(evaluated.y - evaluated.xgb).abs() > k * std), std)) / months, 0)}
            for lab, k in (("Fewer alerts", 4), ("Standard", 3), ("More alerts", 2.5))]},
        "sampleCsv": sample.to_csv(), "sampleFile": f"meter_{meter_id}_sample.csv",
    }
