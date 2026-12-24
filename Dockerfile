FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN sed '/^# tests/,$d' requirements.txt > run.txt && pip install --no-cache-dir -r run.txt
COPY kit ./kit
COPY config ./config
RUN useradd -m app && mkdir data && chown app data
USER app
EXPOSE 8020
HEALTHCHECK CMD python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8020/healthz', timeout=4)"
CMD ["uvicorn", "kit.service:create_app", "--factory", "--host", "0.0.0.0", "--port", "8020"]
