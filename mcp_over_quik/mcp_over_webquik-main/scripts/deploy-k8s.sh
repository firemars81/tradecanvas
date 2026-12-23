#!/usr/bin/env bash
# Build, push, and deploy webquik-mcp.
# Usage: KUBE_CONTEXT=my-cluster MCP_PUBLIC_HOST=mcp.example.com ./scripts/deploy-k8s.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NS="${NAMESPACE:-infra}"
CTX="${KUBE_CONTEXT:?Set KUBE_CONTEXT, see: kubectl config get-contexts}"
REGISTRY_FILE="${REGISTRY_FILE:-$ROOT/registry.selectel}"
PUBLIC_HOST="${MCP_PUBLIC_HOST:?Set MCP_PUBLIC_HOST to the domain of your server, e.g. mcp.example.com}"
default_image() {
  if [[ -f "$REGISTRY_FILE" ]]; then
    grep 'path:' "$REGISTRY_FILE" | awk '{print $2}'
  else
    echo "Set IMAGE or create $REGISTRY_FILE from registry.selectel.example" >&2
    exit 1
  fi
}
IMAGE="${IMAGE:-$(default_image)}"
VERSION="$(grep '^version' "$ROOT/pyproject.toml" | sed 's/.*"\(.*\)".*/\1/')"
TAG="${TAG:-v$VERSION}"
PUSH="${PUSH:-1}"

kubectl_cmd() {
  kubectl --context "$CTX" "$@"
}

registry_value() {
  local section="$1"
  local key="$2"
  awk -v section="$section" -v key="$key" '
    $0 ~ "^  " section ":$" { in_section=1; next }
    in_section && /^  [a-z]+:$/ { in_section=0 }
    in_section && $1 == key ":" { print $2; exit }
  ' "$REGISTRY_FILE"
}

registry_login() {
  if [[ ! -f "$REGISTRY_FILE" ]]; then
    echo "Registry creds not found: $REGISTRY_FILE" >&2
    return 0
  fi
  local url user pass
  url="$(grep '^  url:' "$REGISTRY_FILE" | awk '{print $2}' | sed 's|https://||')"
  user="$(registry_value push username)"
  pass="$(registry_value push password)"
  printf '%s' "$pass" | podman login "$url" -u "$user" --password-stdin
}

sync_pull_secret() {
  if [[ ! -f "$REGISTRY_FILE" ]]; then
    echo "Registry creds not found: $REGISTRY_FILE" >&2
    return 0
  fi
  local url user pass auth
  url="$(grep '^  url:' "$REGISTRY_FILE" | awk '{print $2}' | sed 's|https://||')"
  user="$(registry_value pull username)"
  pass="$(registry_value pull password)"
  # Через stdin: аргументы команды видны другим пользователям компьютера в списке процессов
  auth="$(printf '%s:%s' "$user" "$pass" | base64 | tr -d '\n')"
  printf '{"auths":{"%s":{"auth":"%s"}}}' "$url" "$auth" | kubectl_cmd -n "$NS" create secret generic mcp-over-quik-pull \
    --type=kubernetes.io/dockerconfigjson \
    --from-file=.dockerconfigjson=/dev/stdin \
    --dry-run=client -o yaml | kubectl_cmd -n "$NS" apply -f -
}

build_image() {
  if ! command -v podman >/dev/null 2>&1; then
    echo "podman is required" >&2
    exit 1
  fi
  registry_login
  echo "Building ${IMAGE}:${TAG}..."
  podman build \
    --platform linux/amd64 \
    -t "${IMAGE}:${TAG}" \
    "$ROOT"
  if [[ "$PUSH" == "1" ]]; then
    podman push "${IMAGE}:${TAG}"
  fi
}

apply_manifest() {
  sed -e "s|image: .*mcp-over-quik:.*|image: ${IMAGE}:${TAG}|" \
    -e "s|mcp\.example\.com|${PUBLIC_HOST}|g" \
    -e "s|^  namespace: infra$|  namespace: ${NS}|" \
    "$ROOT/k8s/$1.yaml" | kubectl_cmd -n "$NS" apply -f -
}

check_tokens() {
  if ! kubectl_cmd -n "$NS" get secret webquik-mcp-tokens >/dev/null; then
    echo "Create the secret with user tokens first, see README.md" >&2
    exit 1
  fi
}

deploy_manifests() {
  apply_manifest deployment
  apply_manifest service
  kubectl_cmd -n "$NS" rollout status deploy/webquik-mcp --timeout=180s
}

main() {
  check_tokens
  build_image
  sync_pull_secret
  deploy_manifests
  apply_manifest certificate
  apply_manifest ingress
  echo "Deployed webquik-mcp:"
  echo "  in-cluster: http://webquik-mcp.${NS}.svc.cluster.local:3001/mcp"
  echo "  ingress:    https://${PUBLIC_HOST}/mcp"
}

main "$@"
