FROM python:3.12-slim AS runtime
RUN useradd --create-home --uid 10001 xavatar
WORKDIR /app
COPY src ./src
USER 10001:10001
ENV PYTHONPATH=/app/src
CMD ["python", "-m", "xavatar_orchestrator.server"]

