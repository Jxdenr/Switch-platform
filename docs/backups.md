# Backups

The `backup` service (docker-compose.yml, `scripts/backup.sh`) saves the whole database every night.

| What | Where | Kept |
|---|---|---|
| Nightly backup | the server's `~/backups/production-nightly-YYYYMMDD-HHMM.sql.gz` | 14 days (`BACKUP_KEEP_DAYS`) |
| Off-server copy | your storage (`BACKUP_REMOTE`) | 60 days (`BACKUP_REMOTE_KEEP_DAYS`) |
| Before each redeploy | `~/backups/production-predeploy-*.sql.gz` (scripts/deploy.sh) | until you delete them |

Every night at `BACKUP_HOUR` (UTC, default 3) it saves the database, checks the file is complete,
copies it off the server if `BACKUP_REMOTE` is set, and deletes old ones. Every Sunday it also loads
that night's backup into a scratch database and checks every table came back, so we know backups
really restore, then deletes the scratch copy.

The master admin Overview shows **Nightly backups** with when it last ran and what it did. A failed
backup is listed under Errors. No backup for 26 hours counts as "Not responding" and the alert checker
emails the platform admin. The Overview also warns while backups are kept only on the server.

## Copy backups off the server (do this)

A backup on the same server is no help if the server is lost. Any storage rclone supports works.
OVH Object Storage is the simplest since the server is already at OVH:

1. OVH Control Panel > Public Cloud > Object Storage > create a container (S3 API, region BHS, private).
2. Users & Roles > create a user with the "ObjectStore operator" role and generate S3 credentials.
3. Add to `/opt/switch/.env` (live only; the test copy holds fake data):

```
BACKUP_REMOTE=offsite:CONTAINER-NAME
RCLONE_CONFIG_OFFSITE_TYPE=s3
RCLONE_CONFIG_OFFSITE_PROVIDER=Other
RCLONE_CONFIG_OFFSITE_ENDPOINT=https://s3.bhs.io.cloud.ovh.net
RCLONE_CONFIG_OFFSITE_REGION=bhs
RCLONE_CONFIG_OFFSITE_ACCESS_KEY_ID=...
RCLONE_CONFIG_OFFSITE_SECRET_ACCESS_KEY=...
```

4. `docker compose up -d backup`, then run one now and check the note on the Overview says "and off-server":
   `docker compose exec backup bash /usr/local/bin/backup.sh --now`

Backblaze B2, Amazon S3, Cloudflare R2 or an SFTP box work the same way with their own
`RCLONE_CONFIG_OFFSITE_*` settings (see rclone.org/docs).

## Restore

Runbook section "Restore a backup" (master admin > Runbook). Restoring from the off-server copy:
download it first with `docker compose exec backup rclone copy offsite:CONTAINER-NAME/FILE /backups/`.
