FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    MULTI_USER_SESSIONS=true \
    PORT=7860

# hugging face spaces runs containers as non-root uid 1000
RUN useradd -m -u 1000 appuser

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt

COPY --chown=appuser:appuser agent_core.py cli.py pyproject.toml .env.example ./
COPY --chown=appuser:appuser services ./services
COPY --chown=appuser:appuser gui ./gui
COPY --chown=appuser:appuser demos ./demos

RUN mkdir -p /app/runtime_data/uploads /app/runtime_data/converted /app/runtime_data/exports /app/runtime_data/sessions \
    && chown -R appuser:appuser /app/runtime_data

USER appuser

EXPOSE 7860

CMD ["sh", "-c", "uvicorn gui.server:app --host 0.0.0.0 --port ${PORT:-7860} --proxy-headers --forwarded-allow-ips='*'"]
