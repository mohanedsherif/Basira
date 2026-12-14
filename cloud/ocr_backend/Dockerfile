# Small image for any HTTPS container host (Cloud Run, Render, Fly.io...). TLS is terminated by the host.
FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY basira_cloud_ocr ./basira_cloud_ocr
COPY main.py .
RUN useradd --system --no-create-home basira
USER basira
EXPOSE 8080
# One worker: the rate limiter and duplicate guard are per process.
CMD ["sh", "-c", "uvicorn main:app --host 0.0.0.0 --port ${PORT:-8080} --workers 1 --proxy-headers"]
