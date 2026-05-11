FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY locustfile.py .

# Locust Web UI
EXPOSE 8089

ENV TARGET_HOST=http://order-service
ENV LOCUST_USERS=30
ENV LOCUST_SPAWN_RATE=5

# Shell-форма CMD нужна для раскрытия переменных окружения
CMD locust -f locustfile.py \
    --host "$TARGET_HOST" \
    --web-host 0.0.0.0 \
    --web-port 8089
