# The nightly backup service: PostgreSQL's own tools (same major version as the database) plus
# rclone for copying backups off the server.
FROM postgres:16
RUN apt-get update && apt-get install -y --no-install-recommends rclone ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY scripts/backup.sh /usr/local/bin/backup.sh
ENTRYPOINT []
CMD ["bash", "/usr/local/bin/backup.sh"]
