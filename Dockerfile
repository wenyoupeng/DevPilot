FROM python:3.12-slim-bookworm

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY pyproject.toml LICENSE ./
COPY src/ src/
RUN pip install --no-cache-dir .
COPY scripts/demo.py scripts/demo_smoke.py scripts/

USER 10001:10001
EXPOSE 18765
HEALTHCHECK --interval=5s --timeout=3s --start-period=15s --retries=6 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:18765/healthz', timeout=2).close()"]
CMD ["python", "scripts/demo.py", "--container"]
