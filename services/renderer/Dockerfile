ARG RENDERER_BASE=xavatar-studio/wav2lip-runtime:licensed
FROM ${RENDERER_BASE}
WORKDIR /srv
COPY service.py .
EXPOSE 8080
ENTRYPOINT ["python", "/srv/service.py"]
