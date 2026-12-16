#!/usr/bin/env bash
# Carga el artefacto oficial nominado antes de las pruebas MySQL de GitHub.
set -euo pipefail

digest=sha256:2eefa37102820b382a2655dd5f0d3c237dc9e7101881cf8606f0552b134676ac
reference="public.ecr.aws/docker/library/mysql@$digest"
platform=linux/amd64
alias=mysql:8.4

docker pull --platform "$platform" "$reference"
docker image tag "$reference" "$alias"

image_id=$(docker image inspect --format '{{.Id}}' "$reference")
if [[ "$(docker image inspect --format '{{.Id}}' "$alias")" != "$image_id" ||
      "$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$alias")" != "$platform" ]] ||
   ! docker image inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' "$alias" |
      grep -Fx -- "$reference" >/dev/null; then
  printf 'La imagen mysql:8.4 de CI difiere del digest o plataforma nominados.\n' >&2
  exit 1
fi

printf 'MySQL de CI verificado: %s (%s, %s)\n' "$reference" "$platform" "$image_id"
printf 'WAITER_QA_CI_MYSQL_DIGEST=mysql@%s\n' "$digest" >> "$GITHUB_ENV"
