FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    EMAILPRO_DATA_DIR=/data

WORKDIR /app

RUN adduser --disabled-password --gecos "" --uid 10001 emailpro

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt gunicorn

COPY . .

RUN mkdir -p /data && chown -R emailpro:emailpro /data /app
USER emailpro

EXPOSE 5000
HEALTHCHECK --interval=30s --timeout=3s --start-period=5s \
  CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:5000/healthz')"

# Threads rather than processes: the SSE progress stream holds a connection
# open for the length of a run, and gthread handles that without a worker
# per viewer. The background job worker runs as its own service.
CMD ["gunicorn", "--bind", "0.0.0.0:5000", "--workers", "2", "--threads", "8", \
     "--timeout", "120", "app:app"]
