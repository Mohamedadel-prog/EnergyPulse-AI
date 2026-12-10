# EnergyPulse AI - the model (FastAPI) and the UI in one container
FROM python:3.12-slim

# XGBoost needs the OpenMP library
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY api/requirements.txt api/requirements.txt
RUN pip install --no-cache-dir -r api/requirements.txt

COPY api/ api/
COPY ui/ ui/
COPY ml/outputs/models/ ml/outputs/models/
COPY ml/data/hourly_kwh_20_meters.csv ml/data/hourly_kwh_20_meters.csv

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=45s \
  CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.getenv('PORT', '8000') + '/api/health', timeout=4).close()"]
CMD ["sh", "-c", "exec uvicorn api.main:app --host 0.0.0.0 --port \"${PORT:-8000}\""]
