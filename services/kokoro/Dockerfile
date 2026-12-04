FROM python:3.12-slim-bookworm
WORKDIR /opt/kokoro
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends \
    libgomp1 espeak-ng libsndfile1 \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu torch==2.7.0+cpu \
    && pip install --no-cache-dir \
      aiohttp==3.14.3 av==15.1.0 numpy==2.2.6 kokoro==0.9.4 "misaki[zh]==0.9.4" \
      sentencepiece==0.2.1 soundfile==0.13.1
COPY server.py .
COPY --from=tts_common /tts_common.py .
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HF_HUB_OFFLINE=1
EXPOSE 50000
ENTRYPOINT ["python", "/opt/kokoro/server.py"]
