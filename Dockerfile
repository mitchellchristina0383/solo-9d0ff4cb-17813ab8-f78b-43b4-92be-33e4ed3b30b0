FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TAPE_DATA_DIR=/data \
    TAPE_DEMO_MODE=1 \
    PORT=5000

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY tape_library ./tape_library
COPY run.py ./

RUN mkdir -p /data
VOLUME ["/data"]

EXPOSE 5000
CMD ["python", "run.py"]
