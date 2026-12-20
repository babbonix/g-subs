# whisper.cpp built with Vulkan (AMD/Intel GPUs), plus ffmpeg, plus the Python service.
FROM ghcr.io/ggml-org/whisper.cpp:main-vulkan@sha256:dab96b625a851141d33be28b528e0790dc142cf16df977ffbceaac05058c5334

RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 python3-venv tini \
 && rm -rf /var/lib/apt/lists/*

COPY service/requirements.txt /tmp/requirements.txt
RUN python3 -m venv /opt/venv && /opt/venv/bin/pip install --no-cache-dir -r /tmp/requirements.txt

WORKDIR /app
COPY gsubs /app/gsubs
COPY service/__init__.py service/app.py service/config.py service/store.py service/worker.py /app/service/
COPY service/web /app/service/web

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 WHISPER_CLI=whisper-cli
EXPOSE 8000
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["/opt/venv/bin/uvicorn", "service.app:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*", "--no-server-header"]
