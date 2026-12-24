# Host it on a server

One Ubuntu server runs everything. `deploy/setup.sh` installs Docker, creates the passwords, and starts the stack behind [Caddy](https://caddyserver.com), which gets and renews the HTTPS certificate.

Give the server to TelemetryOps alone. The orchestrator controls Docker, which is the same as root on that machine.

## 1. Create the server

You need Ubuntu 24.04, a 50 GB disk and a public IP address. Memory decides how many agents run at once: 2 GB for each, plus 3 GB for the rest.

### Oracle Cloud

Oracle's Always Free offer includes an Arm server with 2 OCPUs and 12 GB of memory, enough for four agents ([limits](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm)).

1. In **Compute**, **Instances**, choose **Create instance**. Pick the image **Canonical Ubuntu 24.04** and the shape **VM.Standard.A1.Flex** with 2 OCPUs and 12 GB.
2. Assign a public IPv4 address and add your SSH key.
3. Open the instance's subnet, then its security list. Add two ingress rules with source `0.0.0.0/0`, protocol TCP and destination ports `80` and `443`.

"Out of host capacity" means the free servers in your region are taken for now. Try another availability domain, or try later.

Oracle may reclaim a free server that stays idle for seven days. TelemetryOps is idle when nobody uses it, so keep [backups](#backups) somewhere else.

### Google Cloud

The free `e2-micro` has 1 GB of memory, which is too little. `e2-standard-2` has 8 GB, enough for two agents. It costs money after the trial credit, so check the [price](https://cloud.google.com/compute/vm-instance-pricing) first.

```sh
gcloud compute instances create telemetryops --machine-type e2-standard-2 \
  --image-family ubuntu-2404-lts-amd64 --image-project ubuntu-os-cloud \
  --boot-disk-size 50GB --tags telemetryops --no-service-account --no-scopes
gcloud compute firewall-rules create telemetryops-web --allow tcp:80,tcp:443 --target-tags telemetryops
```

The server gets no Google credentials, because it needs none. Reserve its IP address as static, or it can change when the server stops.

## 2. Point a domain at it

Create a DNS `A` record, for example `ops.example.com`, with the server's public IP. Wait until `nslookup ops.example.com` shows that IP. The certificate needs it.

## 3. Install

Connect with SSH. The repository is private, so give the server read access first:

```sh
ssh-keygen -t ed25519 -N "" -f ~/.ssh/id_ed25519
cat ~/.ssh/id_ed25519.pub
```

Add the printed line on GitHub under the repository's **Settings**, **Deploy keys**, without write access. Then:

```sh
git clone git@github.com:yash249114/telemetryops.git
cd telemetryops
sudo deploy/setup.sh ops.example.com
sudo usermod -aG docker "$USER"
```

The first build takes several minutes. Sign out and in again, so that `docker` works without `sudo`. Open `https://ops.example.com`: you should see the website.

## 4. Add the keys

The script wrote `.env` with random passwords. Add the rest:

1. [Create the GitHub App](github-app.md) with the webhook URL `https://ops.example.com/webhooks/github` and the `GITHUB_WEBHOOK_SECRET` from `.env`. You do not need smee.
2. Copy the app's key from your computer to the server: `scp app.pem ubuntu@ops.example.com:telemetryops/github-app.pem`. Set `GITHUB_PRIVATE_KEY_PATH=./github-app.pem`.
3. Set `GITHUB_APP_ID`, `GITHUB_ALLOWED_USERS`, `ANTHROPIC_API_KEY` and the three `MODEL_` names.
4. Optional: [Slack](slack-app.md), with `https://ops.example.com` as the address.
5. Run `docker compose up -d --wait`.

## What is public

| Address | Public |
|---|---|
| The website | yes |
| `/webhooks/github`, `/webhooks/slack/...` | yes, signed requests only |
| `/v1/events` | yes, with a project's DSN key |
| The rest of `/v1`: tasks, approvals, projects, keys | no |
| Postgres | no |

To use the private API from your computer, open a tunnel and then call `http://127.0.0.1:8000`:

```sh
ssh -L 8000:127.0.0.1:8000 ubuntu@ops.example.com
```

## Backups

`deploy/backup.sh` saves the database to `backups/` and keeps seven days. To run it every night, open `crontab -e` and add this line:

```
0 3 * * * $HOME/telemetryops/deploy/backup.sh
```

These files are on the same server, so copy them elsewhere too. To restore one:

```sh
docker compose stop api gateway incidents orchestrator llmproxy
docker compose exec -T postgres pg_restore -U telemetryops -d telemetryops --clean --if-exists < backups/FILE.dump
docker compose up -d --wait
```

## Update

```sh
deploy/backup.sh && git pull && docker compose up -d --build --wait && docker image prune -f
```

## When something is wrong

- `docker compose ps` shows which part is unhealthy, and `docker compose logs orchestrator` shows why.
- No certificate: `docker compose logs edge`. The usual causes are DNS that does not point to the server yet, and closed ports 80 and 443.
