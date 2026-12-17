FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg fonts-dejavu-core libraqm0 libfribidi0 tesseract-ocr tesseract-ocr-heb tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app app
COPY web web
# the whole project (without secrets and data, see .dockerignore): the code backup to GitHub reads it from here
COPY . /srv/_source
ENV PYTHONUNBUFFERED=1 WORK_DIR=/tmp/hub-work
# app.boot starts the bot (web mode on $PORT) and installs updates sent to the bot as a zip, with automatic rollback
CMD ["python", "-m", "app.boot"]
