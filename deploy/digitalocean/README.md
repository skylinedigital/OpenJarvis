# OpenJarvis on a DigitalOcean droplet

The app runs from the GHCR image `ghcr.io/skylinedigital/openjarvis`. The droplet pulls that image. It does not compile Rust or build the web UI.

GitHub Actions (`.github/workflows/docker-publish.yml`) builds the image with the `server`, `inference-cloud`, and `inference-google` extras and pushes it on `main`, on `v*` tags, and on manual dispatch.

## One-time droplet setup

1. Create a droplet in `sfo3` (2 GB is enough for this image) and a 10 GiB block volume. Mount the volume at `/mnt/openjarvis`.
2. Point a DNS name at the droplet. Cloud Firewall: allow TCP 22 from your IP, and TCP 80 and 443 from the internet. Do not open 8000 or 11434.
3. Install Docker Engine and the Compose plugin.
4. Give the volume to the container user:

```bash
sudo mkdir -p /mnt/openjarvis
sudo chown 10001:10001 /mnt/openjarvis
```

5. Copy this directory to the droplet, then:

```bash
cp .env.example .env
# fill OPENJARVIS_API_KEY, OPENJARVIS_OWNER_PASSPHRASE, provider keys, SITE_ADDRESS
docker compose pull
docker image inspect --format '{{index .RepoDigests 0}}' \
  ghcr.io/skylinedigital/openjarvis:latest
```

6. Set `OPENJARVIS_IMAGE` in `.env` to the `ghcr.io/skylinedigital/openjarvis@sha256:...` digest from that inspect, then:

```bash
docker compose up -d
docker compose ps
```

Caddy obtains a certificate for `SITE_ADDRESS` and reverse-proxies to `jarvis:8000` with `flush_interval -1` so chat streams are not buffered. Jarvis stores SQLite threads and other state in `/mnt/openjarvis` (`OPENJARVIS_HOME`).

Schedule volume snapshots in the DigitalOcean control panel.

## Day-2

- Browser: open `https://SITE_ADDRESS/login` and sign in with `OPENJARVIS_OWNER_PASSPHRASE`. The session cookie is `HttpOnly`, `Secure`, and `SameSite=Lax`.
- Scripts: send `Authorization: Bearer $OPENJARVIS_API_KEY`. Either credential is accepted.
- Upgrade: run the publish workflow, pull the new digest, update `OPENJARVIS_IMAGE`, then `docker compose up -d`.
- Logs: `docker compose logs -f jarvis`.
- Health: `docker compose exec jarvis python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/health').read())"`.

`/v1/cloud/reload` returns 403 while `OPENJARVIS_HOSTED_MODE=true`. Change provider keys in `.env` and recreate the container. Do not put `OPENJARVIS_API_KEY` in the frontend build.
