#!/bin/bash

#
# Usage
#
usage() {
BANNER="NGINX Declarative API - https://github.com/f5devcentral/NGINX-Declarative-API/\n\n
This script is used to deploy/undeploy NGINX Declarative API using docker-compose\n\n
=== Usage:\n\n
$0 [options]\n\n
=== Options:\n\n
-h\t\t\t\t- This help\n
-c [start|stop|build]\t\t- Deployment command\n
-m [full|dev]\t\t\t- Deployment mode: full (with webui container) or dev (backend only for local webui development) (default: full)\n
-a <port>\t\t\t- Custom port for NGINX Declarative API (default: 5000)\n
-w <port>\t\t\t- Custom port for Web UI (default: 3000, only for full mode)\n
-d <port>\t\t\t- Custom port for Developer Portal (default: 5001)\n
-r <port>\t\t\t- Custom port for Redis (default: 6379)\n
-M <port>\t\t\t- Custom port for MCP Server (default: 8800)\n\n
=== Examples:\n\n
Deploy NGINX Declarative API (full):\t\t$0 -c start\n
Deploy in dev mode (no webui container):\t$0 -c start -m dev\n
Deploy with custom Declarative API port:\t$0 -c start -a 8080\n
Deploy dev mode with custom ports:\t\t$0 -c start -m dev -a 8080 -d 8081 -r 6380\n
Deploy with custom Web UI port:\t\t$0 -c start -w 8080\n
Deploy with custom DevPortal port:\t\t$0 -c start -d 8081\n
Deploy with custom MCP Server port:\t\t$0 -c start -M 8090\n
Deploy with all custom ports:\t\t\t$0 -c start -a 8080 -w 8081 -d 8082 -r 6380 -M 8090\n
Remove NGINX Declarative API:\t\t\t$0 -c stop\n
Build docker images:\t\t\t\t$0 -c build\n
"

echo -e $BANNER 2>&1
exit 1
}

#
# NGINX Declarative API deployment
#
ensure_webui_image() {
  local webui_image="ghcr.io/f5devcentral/nginx-declarative-api-webui"
  local webui_cmd
  webui_cmd=$(docker image inspect --format '{{join .Config.Cmd " "}}' "$webui_image" 2>/dev/null || true)
  if [[ "$webui_cmd" != *"app.main:app"* ]]; then
    echo "-> Building Web UI image ($webui_image) from contrib/webui/Dockerfile..."
    docker build -t "$webui_image" -f "$REPO_ROOT/contrib/webui/Dockerfile" "$REPO_ROOT/contrib/webui"
  fi
}

nginx_dapi_start() {

# Docker compose variables
export USERID=${USERID:-$(id -u 2>/dev/null || echo 1000)}
export USERGROUP=${USERGROUP:-$(id -g 2>/dev/null || echo 1000)}
export DAPI_PORT=${DAPI_PORT:-5000}
export WEBUI_PORT=${WEBUI_PORT:-3000}
export DEVPORTAL_PORT=${DEVPORTAL_PORT:-5001}
export REDIS_PORT=${REDIS_PORT:-6379}
export MCP_PORT=${MCP_PORT:-8800}

if [ "$DEPLOY_MODE" = "full" ]; then
  ensure_webui_image
fi

echo "-> Deploying NGINX Declarative API ($DEPLOY_MODE mode)"
echo "   NGINX Declarative API port: $DAPI_PORT"
if [ "$DEPLOY_MODE" = "full" ]; then
  echo "   Web UI port: $WEBUI_PORT"
else
  echo "   Web UI: Run locally with 'cd ../webui && uvicorn app.main:app --host 0.0.0.0 --port 3000 --reload'"
fi
echo "   Developer Portal port: $DEVPORTAL_PORT"
echo "   Redis port: $REDIS_PORT"
echo "   MCP port: $MCP_PORT"
COMPOSE_BAKE=false COMPOSE_HTTP_TIMEOUT=240 $COMPOSE_CMD -p "$PROJECT_NAME" -f "$SCRIPT_DIR/$DOCKER_COMPOSE_YAML" up -d --remove-orphans
}

#
# NGINX Declarative API removal
#
nginx_dapi_stop() {

# Docker compose variables
export USERID=${USERID:-$(id -u 2>/dev/null || echo 1000)}
export USERGROUP=${USERGROUP:-$(id -g 2>/dev/null || echo 1000)}

echo "-> Undeploying NGINX Declarative API"
COMPOSE_BAKE=false COMPOSE_HTTP_TIMEOUT=240 $COMPOSE_CMD -p "$PROJECT_NAME" -f "$SCRIPT_DIR/$DOCKER_COMPOSE_YAML" down
}

#
# NGINX Declarative API image build
#
nginx_dapi_build() {

# Docker compose variables
export USERID=${USERID:-$(id -u 2>/dev/null || echo 1000)}
export USERGROUP=${USERGROUP:-$(id -g 2>/dev/null || echo 1000)}

echo "-> Building NGINX Declarative API Docker images"

docker build -t ghcr.io/f5devcentral/nginx-declarative-api -f "$REPO_ROOT/Dockerfile" "$REPO_ROOT"
docker build -t ghcr.io/f5devcentral/nginx-declarative-api-devportal -f "$REPO_ROOT/contrib/devportal/redocly/Dockerfile" "$REPO_ROOT/contrib/devportal/redocly"
if [ "$DEPLOY_MODE" = "full" ]; then
  docker build -t ghcr.io/f5devcentral/nginx-declarative-api-webui -f "$REPO_ROOT/contrib/webui/Dockerfile" "$REPO_ROOT/contrib/webui"
  docker build -t ghcr.io/f5devcentral/nginx-declarative-api-mcp -f "$REPO_ROOT/contrib/mcp/Dockerfile" "$REPO_ROOT/contrib/mcp"
fi
}

#
# Main
#

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
PROJECT_NAME="nginx-dapi"
DEPLOY_MODE="full"

if docker compose version &> /dev/null; then
  COMPOSE_CMD="docker compose"
elif command -v docker-compose &> /dev/null; then
  COMPOSE_CMD="docker-compose"
else
  COMPOSE_CMD="docker compose"
fi

while getopts 'hc:m:a:w:d:r:M:' OPTION
do
  case "$OPTION" in
    h)
      usage
    ;;
    c)
      ACTION=$OPTARG
    ;;
    m)
      DEPLOY_MODE=$OPTARG
    ;;
    a)
      DAPI_PORT=$OPTARG
    ;;
    w)
      WEBUI_PORT=$OPTARG
    ;;
    d)
      DEVPORTAL_PORT=$OPTARG
    ;;
    r)
      REDIS_PORT=$OPTARG
    ;;
    M)
      MCP_PORT=$OPTARG
    ;;
  esac
done

# Set docker-compose file based on mode
if [ "$DEPLOY_MODE" = "dev" ]; then
  DOCKER_COMPOSE_YAML="docker-compose.dev.yaml"
else
  DOCKER_COMPOSE_YAML="docker-compose.yaml"
fi

if [ -z "${ACTION}" ] || [[ ! "${ACTION}" =~ ^(start|stop|build)$ ]]
then
  usage
fi

if [[ ! "${DEPLOY_MODE}" =~ ^(full|dev)$ ]]
then
  echo "Error: Invalid mode '${DEPLOY_MODE}'. Must be 'full' or 'dev'"
  usage
fi

case "$ACTION" in
  start)
    nginx_dapi_start
  ;;
  stop)
    nginx_dapi_stop
  ;;
  build)
    nginx_dapi_build
  ;;
esac
