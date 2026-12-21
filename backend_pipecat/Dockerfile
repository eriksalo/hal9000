# HAL 9000 headless brain. Build from backend_pipecat/:  docker build -t hal-headless .
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HAL_HEADLESS=true \
    STATUS_PORT=8080 \
    DEVICE_PORT=8090 \
    MEMORY_DIR=/data/memory \
    QDRANT_PATH=/data/memory/qdrant \
    CLIPS_DIR=/data/clips \
    CAMERA_TYPE=remote \
    FACE_DATABASE=/data/face_database.json \
    HF_HOME=/data/hf

# hal.config resolves PROJECT_ROOT as the parent of backend_pipecat/.
WORKDIR /app/backend_pipecat

# dlib (face recognition for the remote camera) builds from source; it gets its
# own layer so a requirements change does not recompile it.
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential cmake \
    && pip install "setuptools<81" dlib \
    && apt-get purge -y --auto-remove build-essential cmake \
    && rm -rf /var/lib/apt/lists/*

COPY requirements-headless.txt .
RUN pip install --index-url https://download.pytorch.org/whl/cpu torch \
    && pip install -r requirements-headless.txt

COPY . .

RUN useradd --uid 1000 --create-home hal && mkdir -p /data && chown hal:hal /data
USER hal
VOLUME /data
EXPOSE 8080 8090

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/hal/status', timeout=3)"

CMD ["python", "hal_headless.py"]
