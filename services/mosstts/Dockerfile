FROM xavatar-studio/studio:0.1.1
WORKDIR /opt/moss
COPY requirements.txt .
RUN --mount=type=bind,source=wheels,target=/wheels,ro \
    pip install --no-cache-dir --no-index --find-links=/wheels --require-hashes -r requirements.txt
COPY runtime/ /opt/moss/runtime/
COPY server.py .
COPY --from=tts_common /tts_common.py .
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
EXPOSE 50000
ENTRYPOINT ["python", "/opt/moss/server.py"]
