FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    FORWARDED_ALLOW_IPS=127.0.0.1

# Word/Excel/PPT 转 PDF 及中英文字体；无界面运行，临时文件仅进入独立临时目录。
RUN apt-get update \
    && apt-get install -y --no-install-recommends libreoffice-writer libreoffice-calc libreoffice-impress fonts-noto-cjk fonts-liberation tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /workspace

COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt \
    && python -m pip check

RUN useradd --uid 10001 --create-home app \
    && mkdir -p /workspace/data \
    && chown app:app /workspace/data

COPY --chown=app:app app ./app
COPY --chown=app:app assets ./assets

USER app
EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=5 \
    CMD python -c "import os, urllib.request; p = os.environ.get('APP_PATH_PREFIX', '').strip().rstrip('/'); urllib.request.build_opener(urllib.request.ProxyHandler({})).open(f'http://127.0.0.1:8000{p}/health', timeout=3).close()"

CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
