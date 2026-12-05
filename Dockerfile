FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080

WORKDIR /app

# Install lean cloud dependencies (Gemini Audio handles STT on Cloud Run)
COPY requirements-cloud.txt .
RUN pip install --no-cache-dir -r requirements-cloud.txt

# Copy application source
COPY app.py planner.py storage.py transcriber.py ./
COPY static/ ./static/

# Create runtime directories for ephemeral container storage
RUN mkdir -p /app/data /app/recordings

EXPOSE 8080

# Cloud Run injects $PORT (defaults to 8080)
CMD ["sh", "-c", "uvicorn app:app --host 0.0.0.0 --port ${PORT:-8080}"]
