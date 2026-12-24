FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    TZ=CST-8

WORKDIR /app
COPY src/ ./src/

CMD ["python", "-m", "action5_backup"]
