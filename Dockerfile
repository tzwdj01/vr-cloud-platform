FROM python:3.12-slim

WORKDIR /app
RUN pip install --no-cache-dir Pillow

COPY db.py edgeone_client.py importer_720.py export_seed.py tiler.py server.py migrate_737ng.py ./
COPY static/ ./static/
COPY templates/ ./templates/
COPY data/seed_737ng.json ./data/seed_737ng.json

ENV VRCLOUD_HOST=0.0.0.0
ENV VRCLOUD_PORT=8800
ENV VRCLOUD_DATA_DIR=/data
ENV VRCLOUD_STORAGE_DIR=/storage

VOLUME ["/data", "/storage"]
EXPOSE 8800

CMD ["python", "server.py"]
