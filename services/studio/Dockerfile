FROM python:3.12-slim-bookworm
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY *.py ./studio/
COPY assets/ ./studio/assets/
COPY web/ ./studio/web/
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
EXPOSE 29400
ENTRYPOINT ["python", "-m", "studio"]
