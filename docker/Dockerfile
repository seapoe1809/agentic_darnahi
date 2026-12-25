FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    DARNAHI_CONTAINER=1 DARNAHI_DATA_DIR=/data \
    DARNAHI_CLAMAV_DATABASE=/data/clamav

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates clamav clamav-freshclam poppler-utils tesseract-ocr \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 darnahi \
    && useradd --uid 10001 --gid darnahi --create-home darnahi \
    && install -d -m 0700 -o darnahi -g darnahi /data

WORKDIR /app
COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt
COPY . .
# A copy made on Windows can have Windows line endings, which stop the script from starting.
RUN sed -i 's/\r$//' docker/entrypoint.sh docker/freshclam.conf && chmod +x docker/entrypoint.sh
USER darnahi
EXPOSE 3001
ENTRYPOINT ["/app/docker/entrypoint.sh"]
