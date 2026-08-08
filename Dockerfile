# 3.11+ is a hard requirement: asyncio.TaskGroup and asyncio.timeout, the two
# primitives this whole project is built on, do not exist before it.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8000

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

RUN useradd --create-home --uid 10001 appuser
USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s \
  CMD python -c "import urllib.request,os;urllib.request.urlopen(f'http://127.0.0.1:{os.getenv(\"PORT\",\"8000\")}/health').read()"

# Shell form so $PORT expands: platforms like Render and Fly inject it.
CMD uvicorn app.main:app --host 0.0.0.0 --port ${PORT}
