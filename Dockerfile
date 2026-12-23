FROM python:3.12-slim AS builder

WORKDIR /build
COPY requirements.txt ./
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir --prefix=/install -r requirements.txt

FROM python:3.12-slim AS runtime

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg aria2 ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY --from=builder /install /usr/local

RUN groupadd -r aiyori \
    && useradd -r -g aiyori -d /app -s /sbin/nologin aiyori \
    && mkdir -p /app /data /media \
    && chown -R aiyori:aiyori /app /data /media

WORKDIR /app
COPY --chown=aiyori:aiyori hub ./hub
COPY --chown=aiyori:aiyori web ./web
COPY --chown=aiyori:aiyori LICENSE ./LICENSE

ENV AIYORI_HUB_DATA=/data \
    AIYORI_HUB_HOST=0.0.0.0 \
    AIYORI_HUB_PORT=18770 \
    AIYORI_HEADLESS=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

EXPOSE 18770
VOLUME ["/data", "/media"]

USER aiyori

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"AIYORI_HUB_PORT\", \"18770\")}/api/health', timeout=3).read()"]

CMD ["python", "-m", "hub.server", "--no-browser"]
