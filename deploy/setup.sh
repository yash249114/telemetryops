#!/bin/sh
# Sets up a fresh Ubuntu server: sudo deploy/setup.sh ops.example.com
# Safe to run again. It keeps an existing .env.
set -eu
domain=${1:-}
case $domain in
  "" | *[!a-zA-Z0-9.-]*) echo "Usage: sudo deploy/setup.sh <domain>, for example ops.example.com" >&2; exit 2 ;;
esac
[ "$(id -u)" = 0 ] || { echo "Run it with sudo." >&2; exit 2; }
cd "$(dirname "$0")/.."

if ! command -v docker >/dev/null; then
  # https://docs.docker.com/engine/install/ubuntu/
  apt-get update -q
  apt-get install -yq ca-certificates curl openssl
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  . /etc/os-release
  cat > /etc/apt/sources.list.d/docker.sources <<END
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: ${UBUNTU_CODENAME:-$VERSION_CODENAME}
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
END
  # The "local" driver rotates logs, so they cannot fill the disk.
  mkdir -p /etc/docker
  [ -e /etc/docker/daemon.json ] || echo '{"log-driver": "local"}' > /etc/docker/daemon.json
  apt-get update -q
  apt-get install -yq docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi
major=$(docker version --format '{{.Server.Version}}' | cut -d. -f1)
[ "$major" -ge 28 ] || { echo "Docker Engine 28 or newer is needed, this is $major." >&2; exit 1; }

if [ ! -e .env ]; then
  # 2 GB for each agent, 3 GB for everything else.
  agents=$(awk '/MemTotal/ {n = int(($2 / 1048576 - 3) / 2); print (n < 1 ? 1 : (n > 4 ? 4 : n))}' /proc/meminfo)
  umask 077
  sed -e "s|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=$(openssl rand -hex 32)|" \
      -e "s|^ADMIN_API_KEY=.*|ADMIN_API_KEY=$(openssl rand -hex 32)|" \
      -e "s|^GITHUB_WEBHOOK_SECRET=.*|GITHUB_WEBHOOK_SECRET=$(openssl rand -hex 32)|" \
      -e "s|^MAX_AGENTS=.*|MAX_AGENTS=$agents|" .env.example > .env
  cat >> .env <<END

# Public server
COMPOSE_FILE=docker-compose.yml:deploy/compose.yml
SITE_ADDRESS=$domain
GATEWAY_PUBLIC_URL=https://$domain
END
  chown "${SUDO_UID:-0}:${SUDO_GID:-0}" .env
fi

docker compose up -d --build --wait
echo "Running. Open https://$domain, then finish the keys in $(pwd)/.env (docs/hosting.md)."
