FROM python:3.12-slim-bookworm AS base
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app

FROM base AS model
COPY shopfast/__init__.py shopfast/model.py ./shopfast/
COPY model_server.py .
COPY artifacts/model.json ./artifacts/model.json
ENV SHOPFAST_MODEL_PATH=/app/artifacts/model.json
USER 10001:10001
EXPOSE 8080
CMD ["python", "model_server.py"]

FROM base AS app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY shopfast/ ./shopfast/
COPY dashboard/ ./dashboard/
COPY artifacts/model.json ./artifacts/model.json
COPY deploy/certificates.py ./deploy/certificates.py
USER 10001:10001
EXPOSE 8000
CMD ["gunicorn", "--bind", "0.0.0.0:8000", "--workers", "1", "--threads", "8", "shopfast.api:create_app()"]
