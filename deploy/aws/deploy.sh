#!/usr/bin/env bash
# One command to put committed code on the servers. Run it from Git Bash on your PC:
#
#   deploy/aws/deploy.sh landing            # or: dashboard aurora bazaar fashion-classic
#   deploy/aws/deploy.sh frontends          # landing + dashboard + the three templates
#   deploy/aws/deploy.sh backend            # api + worker on the VPS
#   deploy/aws/deploy.sh status             # what is deployed vs what you have locally
#   add --yes to skip the "are you sure" question
#
# WHAT IT DEPLOYS: the last COMMIT of that repo (git archive HEAD), never your
# half-edited working files. Commit first; it warns if you forgot.
#
# FRONTENDS (AWS Lightsail): upload the commit, mirror it into the server's
# source folder with rsync --delete (so files you deleted are really gone; a
# plain copy left deleted pages behind and broke two builds), build the image
# as :next, then swap it in as :latest. The old image is kept as :previous. If
# the new container does not answer after the swap, it swaps back by itself.
#
# BACKEND (GCP VPS): the VPS pulls from GitHub, so the commit must be pushed
# first. This script refuses to run otherwise. No automatic rollback here: the
# image is rebuilt in place. To go back, `git revert` and run it again.
#
# Secrets are never touched. NEXT_PUBLIC_* build values live in .build-args on
# the server (dashboard/.build-args is also what the three templates borrow).

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
AWS_HOST="${AWS_HOST:-ubuntu@52.74.180.187}"
AWS_KEY="${AWS_KEY:-$HOME/.ssh/softune_aws.pem}"
VPS_HOST="${VPS_HOST:-kallolmadara@34.142.233.190}"
VPS_KEY="${VPS_KEY:-$HOME/.ssh/softune_vps}"

on_aws() { ssh -i "$AWS_KEY" -o ServerAliveInterval=30 "$AWS_HOST" "$@"; }
on_vps() { ssh -i "$VPS_KEY" -o ServerAliveInterval=30 "$VPS_HOST" "$@"; }

die() { echo "ERROR: $*" >&2; exit 1; }
say() { printf '\n== %s\n' "$*"; }

# name | local repo | folder on the server | image | compose service | probe
# probe is "host:PORT" (curl from the server) or "exec:" (ask from inside the container)
frontend_info() {
  case "$1" in
    landing)         REPO="$ROOT/landing";                   DIR=landing;                    IMAGE=softune-landing;                    SERVICE=landing;                    PROBE=host:3060; ARGS=landing/.build-args;  FILTER="" ;;
    dashboard)       REPO="$ROOT/dashboard";                 DIR=dashboard;                  IMAGE=softune-dashboard;                  SERVICE=dashboard;                  PROBE=host:3070; ARGS=dashboard/.build-args; FILTER="" ;;
    aurora)          REPO="$ROOT/templates/aurora";          DIR=storefront-aurora;          IMAGE=softune-storefront-aurora;          SERVICE=storefront-aurora;          PROBE=exec:;     ARGS=dashboard/.build-args; FILTER="^NEXT_PUBLIC_(API_URL|RECAPTCHA_SITE_KEY|RECAPTCHA_V2_SITE_KEY)=" ;;
    bazaar)          REPO="$ROOT/templates/bazaar";          DIR=storefront-bazaar;          IMAGE=softune-storefront-bazaar;          SERVICE=storefront-bazaar;          PROBE=exec:;     ARGS=dashboard/.build-args; FILTER="^NEXT_PUBLIC_(API_URL|RECAPTCHA_SITE_KEY|RECAPTCHA_V2_SITE_KEY)=" ;;
    fashion-classic) REPO="$ROOT/templates/fashion-classic"; DIR=storefront-fashion-classic; IMAGE=softune-storefront-fashion-classic; SERVICE=storefront-fashion-classic; PROBE=exec:;     ARGS=dashboard/.build-args; FILTER="^NEXT_PUBLIC_(API_URL|RECAPTCHA_SITE_KEY|RECAPTCHA_V2_SITE_KEY)=" ;;
    *) die "unknown frontend '$1' (landing, dashboard, aurora, bazaar, fashion-classic)" ;;
  esac
}

confirm() {
  [ "$YES" = 1 ] && return 0
  read -r -p "$1 [y/N] " answer
  [ "$answer" = y ] || [ "$answer" = Y ] || die "cancelled"
}

check_repo() { # warns about uncommitted and unpushed work in a repo
  local repo="$1"
  [ -d "$repo/.git" ] || [ -f "$repo/.git" ] || die "$repo is not a git repo"
  local branch sha dirty ahead
  branch="$(git -C "$repo" branch --show-current)"
  sha="$(git -C "$repo" rev-parse --short HEAD)"
  dirty="$(git -C "$repo" status --porcelain --untracked-files=no | wc -l | tr -d ' ')"
  echo "   $(basename "$repo"): branch $branch at $sha"
  [ "$dirty" = 0 ] || echo "   WARNING: $dirty uncommitted change(s) in tracked files. They are NOT deployed."
  if git -C "$repo" rev-parse '@{u}' >/dev/null 2>&1; then
    ahead="$(git -C "$repo" rev-list '@{u}..HEAD' --count)"
    [ "$ahead" = 0 ] || echo "   note: $ahead commit(s) not pushed to GitHub yet."
  else
    echo "   note: this branch has no upstream on GitHub."
  fi
}

deploy_frontend() {
  frontend_info "$1"
  local name="$1" sha
  say "$name"
  check_repo "$REPO"
  sha="$(git -C "$REPO" rev-parse --short HEAD)"
  confirm "Deploy $name ($sha) to production?"

  echo "-- uploading"
  # Land the commit in a scratch folder, then mirror it. Server-only files
  # (.build-args, the sha stamp) are excluded so --delete cannot remove them.
  on_aws "rm -rf ~/$DIR.incoming && mkdir -p ~/$DIR.incoming ~/$DIR"
  git -C "$REPO" archive HEAD | on_aws "tar -x -C ~/$DIR.incoming --no-same-owner"
  on_aws "rsync -a --delete --exclude=.build-args --exclude=.deployed-sha --exclude=node_modules --exclude=.next ~/$DIR.incoming/ ~/$DIR/ && rm -rf ~/$DIR.incoming && echo $sha > ~/$DIR/.deployed-sha"

  echo "-- building (a few minutes)"
  # ssh re-joins its arguments into one remote command line, so the storefront
  # filter's ( ) | characters must be shell-escaped (printf %q) or the remote
  # shell chokes on them before the build even starts.
  on_aws bash -s -- "$DIR" "$IMAGE" "$ARGS" "$(printf '%q' "$FILTER")" <<'REMOTE' || { echo; die "build failed; nothing was swapped. Log: ~/deploy-$DIR.log on the server"; }
set -e
dir="$1"; image="$2"; argsfile="$3"; filter="$4"
if [ -n "$filter" ]; then lines=$(grep -E "$filter" ~/"$argsfile"); else lines=$(cat ~/"$argsfile"); fi
args=$(printf '%s\n' "$lines" | sed 's/^/--build-arg /' | tr '\n' ' ')
cd ~/"$dir"
sudo docker build $args -t "$image:next" . > ~/deploy-"$dir".log 2>&1 || { tail -25 ~/deploy-"$dir".log; exit 1; }
REMOTE

  echo "-- swapping in"
  on_aws bash -s -- "$IMAGE" "$SERVICE" "$PROBE" <<'REMOTE'
set -u
image="$1"; service="$2"; probe="$3"
sudo docker tag "$image:latest" "$image:previous" 2>/dev/null || true
sudo docker tag "$image:next" "$image:latest"
cd ~/frontends && sudo docker compose up -d "$service" 2>&1 | tail -1
sleep 12
healthy() {
  case "$probe" in
    host:*) code=$(curl -s -o /dev/null -m 10 -w '%{http_code}' "http://127.0.0.1:${probe#host:}/") ; [ "$code" -ge 200 ] && [ "$code" -lt 400 ] ;;
    exec:*) sudo docker exec "frontends-$service-1" node -e 'fetch("http://127.0.0.1:"+process.env.PORT+"/").then(r=>process.exit(r.status<500?0:1)).catch(()=>process.exit(1))' ;;
  esac
}
for try in 1 2 3; do healthy && { echo "healthy"; exit 0; }; sleep 6; done
echo "NOT healthy, rolling back to the previous image"
sudo docker tag "$image:previous" "$image:latest"
sudo docker compose -f ~/frontends/docker-compose.yml up -d "$service" 2>&1 | tail -1
exit 1
REMOTE
  echo "   $name is live."
}

deploy_backend() {
  say "backend"
  check_repo "$ROOT"
  git -C "$ROOT" rev-parse '@{u}' >/dev/null 2>&1 || die "this branch has no upstream; push it first"
  [ "$(git -C "$ROOT" rev-list '@{u}..HEAD' --count)" = 0 ] || die "unpushed commits: run 'git push' first, the VPS pulls from GitHub"
  confirm "Rebuild and restart api + worker on the VPS?"
  on_vps "cd ~/saas-backend && git pull --ff-only 2>&1 | tail -2 && docker compose -f docker-compose.prod.yml up -d --build api worker 2>&1 | tail -4"
  echo "-- waiting for the API"
  for try in 1 2 3 4 5 6; do
    code="$(curl -s -o /dev/null -m 10 -w '%{http_code}' https://api.softunebd.com/health || true)"
    [ "$code" = 200 ] && { echo "   backend is live (health 200)."; return 0; }
    sleep 8
  done
  die "API health did not return 200 (last: $code). Check: docker compose -f docker-compose.prod.yml logs --tail 50 api"
}

status() {
  say "deployed vs local"
  printf '%-16s %-10s %-10s\n' target deployed local
  for n in landing dashboard aurora bazaar fashion-classic; do
    frontend_info "$n"
    dep="$(on_aws "cat ~/$DIR/.deployed-sha 2>/dev/null" || true)"
    printf '%-16s %-10s %-10s\n' "$n" "${dep:-unknown}" "$(git -C "$REPO" rev-parse --short HEAD)"
  done
  printf '%-16s %-10s %-10s\n' backend "$(on_vps 'cd ~/saas-backend && git rev-parse --short HEAD')" "$(git -C "$ROOT" rev-parse --short HEAD)"
  say "containers"
  on_aws "sudo docker ps --format '{{.Names}}  {{.Status}}'"
}

YES=0
TARGETS=()
for arg in "$@"; do
  case "$arg" in
    --yes|-y) YES=1 ;;
    *) TARGETS+=("$arg") ;;
  esac
done
[ "${#TARGETS[@]}" -gt 0 ] || { sed -n '2,12p' "${BASH_SOURCE[0]}"; exit 1; }

for target in "${TARGETS[@]}"; do
  case "$target" in
    backend) deploy_backend ;;
    status) status ;;
    frontends) for n in landing dashboard aurora bazaar fashion-classic; do deploy_frontend "$n"; done ;;
    *) deploy_frontend "$target" ;;
  esac
done
