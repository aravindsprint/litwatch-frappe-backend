# LitWatch on Docker

The litwatch Frappe backend (frappe v15 + litwatch + frappe_assistant_core) as containers on the existing
droplet (165.232.190.80). Everything runs in containers; no nginx, certbot or bench runs on the host. Code
lives in the image; the site, its files and the database live in Docker volumes.

HTTPS (ports 80/443, Let's Encrypt) is the **devops proxy**: Traefik in
`/home/devops/litwatch-devops/docker-compose.yaml`, which also runs the dashboard (`litwatch-fe`). It finds our
`frontend` on its network `litwatch_frontend` (`PROXY_NETWORK`); `frontend` is on our own network too, so it
reaches `backend` and `websocket`. Both compose files use the project name `litwatch`, so every `docker compose`
command warns about "orphan containers" `litwatch-fe` and `litwatch-traefik-1`: expected. **Never add
`--remove-orphans`**: it deletes the dashboard and the proxy.

On the server, `compose.yaml`, `.env` and `backup.sh` live in **`~/frappe-bench`**. The compose project is named
`litwatch`, so the volumes (`litwatch_sites`, `litwatch_db-data`, ...) are the same wherever the folder is.

| File | What it is |
| --- | --- |
| `../.github/workflows/docker-image.yml` | Builds the image on every push to `shahina` and pushes `ghcr.io/sarvesh23923/litwatch:<sha>` and `:shahina` |
| `compose.yaml` | frontend, backend, websocket, queue-short, queue-long, scheduler, MariaDB, two Redis (no published ports) |
| `.env.example` | Settings for `compose.yaml`; copy to `.env` on the server |
| `merge_site_config.py` | Carries the old site_config.json (encryption key, Adaequare, AI Layer) into the new site |
| `backup.sh` | Daily backup: 7 days on the droplet, 30 days off-site with rclone |

```
internet --80/443--> devops Traefik (TLS) --(litwatch_frontend)--> frontend :8080 --> backend :8000 --> db, redis
                                                             +-> websocket :9000
backend / queue-* / scheduler --(network litwatch-ai_default)--> litwatch-api:8000 (AI Layer)
AI Layer --> https://portal.litwatch.in
```

## 1. One-time preparation

1. Merge this into `shahina`. GitHub Actions builds the first image (Actions tab, "Build Docker image",
   about 15 minutes). The package is private: on GitHub, Packages -> litwatch -> Package settings, give
   your account read access if the package belongs to someone else.
2. On the server, log Docker in to GHCR with a classic token that has only `read:packages`:
   ```bash
   echo '<token>' | docker login ghcr.io -u <github-username> --password-stdin
   ```
3. Make the folder and settings:
   ```bash
   mkdir -p ~/frappe-bench && cd ~/frappe-bench
   # copy compose.yaml, .env.example, merge_site_config.py, backup.sh here
   # (a compose.override.yaml from the rehearsal can be deleted: compose.yaml now has the websocket fix)
   cp .env.example .env && chmod 600 .env
   nano .env            # DB_ROOT_PASSWORD (openssl rand -hex 24), MARIADB_VERSION, SITE_DOMAIN, PROXY_NETWORK
   mariadb --version    # use the same major version in MARIADB_VERSION
   docker network ls | grep litwatch-ai   # must show litwatch-ai_default (else set AI_NETWORK)
   docker compose pull
   ```

## 2. Cut-over (about 30 minutes of downtime)

```bash
# 2.1 Stop the old bench so nothing changes during the copy (web is down from here)
sudo supervisorctl stop all

# 2.2 Back up the site with its files
cd ~/frappe-bench
bench --site dev.litwatch.com backup --with-files
BK=sites/dev.litwatch.com/private/backups
P=$(ls -t $BK | head -1 | cut -d- -f1-2)       # newest backup's prefix, e.g. 20261221_101500-dev_litwatch_com
mkdir -p ~/cutover && cp $BK/$P* ~/cutover/
cp sites/dev.litwatch.com/site_config.json ~/cutover/old_site_config.json
ls -lh ~/cutover     # one -database.sql.gz, one -files.tar, one -private-files.tar

# 2.3 Start the containers and create an empty site
cd ~/frappe-bench && set -a && . ./.env && set +a
docker compose up -d
docker compose exec backend bench new-site $SITE_NAME --mariadb-user-host-login-scope='%' \
  --db-root-password "$DB_ROOT_PASSWORD" --admin-password "$(openssl rand -hex 12)"

# 2.4 Restore the backup into it
docker compose cp ~/cutover/. backend:/home/frappe/frappe-bench/sites/$SITE_NAME/private/backups/
B=/home/frappe/frappe-bench/sites/$SITE_NAME/private/backups
docker compose exec backend bash -c "cd $B && bench --site $SITE_NAME restore \$(ls *-database.sql.gz) \
  --with-public-files $B/\$(ls *-files.tar | grep -v private) --with-private-files $B/\$(ls *-private-files.tar) \
  --db-root-password '$DB_ROOT_PASSWORD'"

# 2.5 Bring back the old settings (encryption key, Adaequare, AI Layer) and migrate
docker compose cp merge_site_config.py backend:/home/frappe/frappe-bench/sites/merge_site_config.py
docker compose exec backend env/bin/python sites/merge_site_config.py $SITE_NAME $B/old_site_config.json
docker compose exec backend bench --site $SITE_NAME migrate
docker compose exec backend bench --site $SITE_NAME clear-cache
docker compose restart backend queue-short queue-long scheduler websocket

# 2.6 Hand ports 80/443 to the devops proxy (host nginx stops for good); start it from its own folder
sudo systemctl disable --now nginx
(cd /home/devops/litwatch-devops && docker compose up -d)

# 2.7 Keep the old bench from starting again (rollback below puts it back)
sudo mv /etc/supervisor/conf.d/frappe-bench.conf ~/cutover/frappe-bench-supervisor.conf.bak
sudo supervisorctl reread && sudo supervisorctl update
```

## 3. Checks

```bash
cd ~/frappe-bench
docker compose ps                                     # all Up, configurator Exited (0)
curl -sI https://portal.litwatch.in/api/method/ping | head -1          # HTTP/2 200
docker compose exec backend bench --site $SITE_NAME execute frappe.utils.password.get_decrypted_password \
  --args '["User","test@litwatch.com","api_secret"]' | wc -c          # >1 means the encryption key is right
docker compose exec backend curl -s -o /dev/null -w "%{http_code}\n" http://litwatch-api:8000/docs   # 200
docker compose logs --tail 50 scheduler queue-long
```
Then in the app: log in, open a notice PDF, run Sync on one GSTIN, call `manual-sync/` on one notice,
and load a page that uses the filter APIs.

## 4. Rollback (if a check fails)

```bash
cd ~/frappe-bench && docker compose down             # volumes are kept
sudo mv ~/cutover/frappe-bench-nginx.conf.bak /etc/nginx/conf.d/frappe-bench.conf
sudo mv ~/cutover/frappe-bench-supervisor.conf.bak /etc/supervisor/conf.d/frappe-bench.conf
sudo supervisorctl reread && sudo supervisorctl update && sudo supervisorctl start all
sudo systemctl enable --now nginx
```
The old bench and its MariaDB are untouched, so this returns to the state before 2.1. Anything saved in
Docker after the cut-over is not in the old database. Keep the old bench for a week before removing it.

## 5. Deploying a change

1. PR merged into `shahina` -> the workflow builds and pushes `:shahina` and `:<sha>`.
2. On the server:
   ```bash
   cd ~/frappe-bench
   docker compose pull && docker compose up -d
   docker compose exec backend bench --site dev.litwatch.com migrate
   ```
To pin a release, set `IMAGE=ghcr.io/sarvesh23923/litwatch:<sha>` in `.env`; to roll back a bad release,
set the previous sha and run the same two commands.

## 6. Day to day

| Task | Command (in ~/frappe-bench) |
| --- | --- |
| bench console | `docker compose exec backend bench --site dev.litwatch.com console` |
| Logs | `docker compose logs -f backend` (or queue-long, scheduler) |
| Backup | `docker compose exec backend bench --site dev.litwatch.com backup --with-files` |
| Copy a backup out | `docker compose cp backend:/home/frappe/frappe-bench/sites/dev.litwatch.com/private/backups ./backups` |
| Restart | `docker compose restart` |

Notes
- `developer_mode` is turned off in Docker: a DocType changed in the desk would be written inside the
  container and lost on the next image. Make DocType changes in the code (or as Custom Fields).
- The `proceeding_documents` Custom Field comes across with the database. A brand-new site will not have it
  until it is added to the Notice DocType in the code.
- Schedule a daily backup with the host's cron and copy it off the droplet.
