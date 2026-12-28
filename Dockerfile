FROM python:3.14-slim
LABEL org.opencontainers.image.source="https://github.com/kinouzero/wedding-memories"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN apt-get update \
    && apt-get install -y --no-install-recommends libjpeg-turbo-progs \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir --only-binary=:all: -r requirements.txt \
    && install -d -o 10001 -g 10001 -m 0700 /app/instance
COPY admin.py app.py challenges.py challenges.json exports.py gallery.py invitations.py migrate-v*.sql photos.py schema.sql storage.py ./
COPY static/ static/
COPY templates/ templates/
USER 10001:10001
EXPOSE 8766
CMD ["python", "app.py"]
