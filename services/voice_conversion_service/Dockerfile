FROM python:3.12-slim

WORKDIR /app
COPY src /app/src

RUN useradd --create-home --uid 10001 appuser
USER appuser
ENV PYTHONPATH=/app/src

# The transport adapter is supplied by the deployment image; this image only
# contains the pure mock core and has no network/package installation step.
CMD ["python", "-c", "import voice_conversion_service; print(voice_conversion_service.__name__)"]

