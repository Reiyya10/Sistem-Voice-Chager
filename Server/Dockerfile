FROM python:3.10-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app/Server

RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential ffmpeg libgomp1 libsndfile1 \
    && rm -rf /var/lib/apt/lists/*

COPY Server/requirements.txt ./requirements.txt
RUN python -m pip install --no-cache-dir "pip>=24" "setuptools<=80.6.0" \
    && python -m pip install --no-cache-dir -r requirements.txt

COPY Server/ ./

EXPOSE 8000
CMD ["sh", "-c", "uvicorn main:app --host 0.0.0.0 --port ${PORT:-8000}"]
