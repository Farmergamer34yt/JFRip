#!/usr/bin/env bash
# Installs or updates JFRip on ZimaOS or CasaOS.
# Running it again updates the app and keeps your settings and data.
set -euo pipefail

APP=jfrip
NAME=JFRip
IMAGE=ghcr.io/farmergamer34yt/jfrip:latest
SCHEME=http
DATA=/DATA/AppData/jfrip

MEDIA="${MEDIA:-}"

say()  { printf '\n==> %s\n' "$*"; }
stop() { printf '\nStopped: %s\n' "$*" >&2; exit 1; }

write_compose() {
  cat <<'COMPOSE'
name: jfrip
services:
  jfrip:
    image: ghcr.io/farmergamer34yt/jfrip:latest
    container_name: jfrip
    restart: unless-stopped
    init: true
    ports:
      - "8490:8490"
    environment:
      TZ: America/Denver
    volumes:
      - type: bind
        source: /DATA/AppData/jfrip
        target: /config
      - type: bind
        source: /DATA/Media
        target: /media
      - type: bind
        source: /dev
        target: /host/dev
        read_only: true
    device_cgroup_rules:
      - "b 11:* rmw"
    security_opt:
      - no-new-privileges:true

x-casaos:
  id: com.farmergamer34yt.jfrip
  main: jfrip
  architectures:
    - amd64
  title:
    en_us: JFRip
  tagline:
    en_us: Copies your DVDs into Jellyfin
  description:
    en_us: Put a DVD in and JFRip copies it, works out what it is and files it in your library, following the way your folders are already organised.
  category: Media
  author: Farmergamer34yt
  developer: Farmergamer34yt
  icon: https://raw.githubusercontent.com/Farmergamer34yt/JFRip/main/static/icon.png
  scheme: http
  port_map: "8490"
  index: /
COMPOSE
}

wait_ready() {
  local i=0
  until curl -ksSf --max-time 3 "$1/api/health" >/dev/null 2>&1; do
    i=$((i + 1)); [ "$i" -lt 60 ] || return 1
    sleep 2
  done
}

container_port() {
  local p; p=$(docker port "$APP" 2>/dev/null | sed -n 's/.*://p' | head -1)
  [ -n "$p" ] || p=$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$APP" | sed -n 's/^PORT=//p' | head -1)
  printf '%s' "${p:-$1}"
}

update() {
  local file project
  project=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' "$APP")
  file=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project.config_files"}}' "$APP")
  file=${file%%,*}
  if [ -n "$project" ] && [ -f "$file" ]; then
    say "Updating $NAME and keeping your settings"
    docker compose -p "$project" -f "$file" up -d
    return 0
  fi
  return 1
}

choose_media() {
  local answer=""
  if [ -z "$MEDIA" ]; then
    MEDIA=/DATA/Media
    if { : </dev/tty; } 2>/dev/null; then
      printf '\nWhich folder holds your movies and TV shows? Press Enter for %s: ' "$MEDIA"
      IFS= read -r answer </dev/tty || true
      MEDIA=${answer:-$MEDIA}
    fi
  fi
  case "$MEDIA" in
    /|/DATA|/DATA/AppData*|/etc*|/dev*|/sys*|/proc*|/usr*) stop "Choose a media folder, for example /DATA/Media." ;;
    *[\"\'\#\&\\]*) stop "That folder name has a character this installer cannot use." ;;
    /*) ;;
    *) stop "Type the full path, for example /DATA/Media." ;;
  esac
  mkdir -p "$MEDIA"
}

install_app() {
  local port="$1" ip="$2" file="/DATA/AppData/$APP/docker-compose.yml" i=0
  mkdir -p "$DATA" "${file%/*}"
  write_compose > "$file"

  sed -i "s/8490:8490/$port:8490/; s/port_map: .*/port_map: \"$port\"/; s#source: /DATA/Media#source: $MEDIA#" "$file"
  docker compose -f "$file" config -q || stop "The app definition did not pass Docker's check."

  if command -v casaos-cli >/dev/null 2>&1; then
    say "Adding $NAME to the dashboard"
    if casaos-cli app-management install -f "$file"; then
      until docker container inspect "$APP" >/dev/null 2>&1 || [ "$i" -ge 45 ]; do i=$((i + 1)); sleep 2; done
    fi
  fi
  if ! docker container inspect "$APP" >/dev/null 2>&1; then
    say "Starting $NAME with Docker directly"
    docker compose -f "$file" up -d
  fi
}

main() {
  [ "$(id -u)" = 0 ] || stop "Run this with sudo."
  command -v docker >/dev/null 2>&1 || stop "Docker was not found. This script is for ZimaOS and CasaOS."
  docker info >/dev/null 2>&1 || stop "Docker is not running."
  export DOCKER_CONFIG="${DOCKER_CONFIG:-$([ -f /DATA/.docker/config.json ] && echo /DATA/.docker || echo "${HOME:-/root}/.docker")}"
  local port="${PORT:-8490}" ip old="" base
  unset PORT
  ip=$(ip route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p' | head -1) || true
  [ -n "$ip" ] || ip=$(hostname -I 2>/dev/null | awk '{print $1}') || true

  say "Loading the DVD drive drivers"
  for module in cdrom sr_mod usb_storage uas; do modprobe "$module" 2>/dev/null || true; done
  if [ -d /etc/modules-load.d ]; then printf 'cdrom\nsr_mod\n' 2>/dev/null > /etc/modules-load.d/jfrip.conf || true; fi
  for host in /sys/class/scsi_host/host*/scan; do echo "- - -" 2>/dev/null > "$host" || true; done
  sleep 2
  if [ ! -d /sys/bus/scsi/drivers/sr ]; then echo "    This system does not seem to have a DVD driver. JFRip will install, but may not see a drive."; fi

  say "Downloading $NAME"
  docker pull "$IMAGE" || {
    stop "The image could not be downloaded. Check this server's internet connection."
  }

  if docker container inspect "$APP" >/dev/null 2>&1; then
    port=$(container_port "$port")
    if ! update; then
      MEDIA=$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/media"}}{{.Source}}{{end}}{{end}}' "$APP")
      choose_media
      say "Replacing the old container. Your data in $DATA stays where it is"
      old="$APP-old-$(date +%Y%m%d%H%M%S)"
      docker rename "$APP" "$old"
      docker stop "$old" >/dev/null
      if ! (install_app "$port" "$ip") || ! wait_ready "$SCHEME://localhost:$port"; then
        docker rm -f "$APP" >/dev/null 2>&1 || true
        docker rename "$old" "$APP"
        docker start "$APP" >/dev/null
        stop "The new version did not start, so the old one was put back."
      fi
    fi
  else
    if (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null; then
      stop "Port $port is already in use. Choose another by adding PORT=12345 after sudo."
    fi
    choose_media
    install_app "$port" "$ip"
  fi

  base="$SCHEME://localhost:$port"
  wait_ready "$base" || stop "$NAME did not answer. Look at the log with: sudo docker logs $APP"
  say "$NAME is running at $SCHEME://${ip:-localhost}:$port"
  if ls /dev/sr* >/dev/null 2>&1; then echo "    DVD drives found: $(ls /dev/sr* | tr '\n' ' ')"
  else echo "    No DVD drive is connected yet. Plug one in at any time and JFRip will find it."; fi
  if [ -n "$old" ]; then echo "    The old container is stopped. Once you are happy, remove it with: sudo docker rm $old"; fi
}

main
exit 0
