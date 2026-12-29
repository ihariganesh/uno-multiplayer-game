FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UNO_HOST=0.0.0.0 \
    PORT=8000

WORKDIR /app

COPY pyproject.toml ./
COPY uno_game ./uno_game

RUN useradd --create-home --shell /bin/sh appuser
USER appuser

EXPOSE 8000

CMD ["python", "-m", "uno_game"]
