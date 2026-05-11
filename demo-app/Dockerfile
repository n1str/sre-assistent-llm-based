FROM python:3.12-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py .

# Порт приложения
EXPOSE 8080
# Порт Prometheus metrics
EXPOSE 9090

ENV SERVICE_NAME=order-service
ENV APP_PORT=8080
ENV METRICS_PORT=9090
ENV FAILURE_RATE=0.05
ENV SLOW_RATE=0.10
ENV CHAOS_MODE=false

CMD ["python", "app.py"]
