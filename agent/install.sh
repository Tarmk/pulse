#!/bin/sh
# Install the Pulse agent on a Debian/Ubuntu-style host with systemd.
#   curl -fsSL https://raw.githubusercontent.com/Tarmk/pulse/main/agent/install.sh -o install.sh
#   less install.sh            # read it first
#   sudo sh install.sh https://pulse.example.com web-1
set -eu
SERVER="${1:?usage: install.sh SERVER_URL HOST_NAME}"
NAME="${2:?usage: install.sh SERVER_URL HOST_NAME}"
BASE="https://raw.githubusercontent.com/Tarmk/pulse/main/agent"

command -v python3 >/dev/null || { echo "python3 (3.11+) is required"; exit 1; }
python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' || { echo "python 3.11+ is required"; exit 1; }

id pulse-agent >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin pulse-agent
install -d -m 755 /etc/pulse
curl -fsSL "$BASE/pulse_agent.py" -o /usr/local/bin/pulse-agent
chmod 755 /usr/local/bin/pulse-agent
curl -fsSL "$BASE/pulse-agent.service" -o /etc/systemd/system/pulse-agent.service

if [ ! -f /etc/pulse/agent.toml ]; then
  cat > /etc/pulse/agent.toml <<CONF
server = "$SERVER"
name = "$NAME"
token_file = "/etc/pulse/agent.token"
interval = 15
mounts = ["/"]
units = []
certs = []
probes = []
CONF
fi

if [ ! -s /etc/pulse/agent.token ]; then
  printf 'Paste the token from `pulse host add %s` and press Enter: ' "$NAME"
  stty -echo 2>/dev/null || true; read -r TOKEN; stty echo 2>/dev/null || true; echo
  umask 077; printf '%s\n' "$TOKEN" > /etc/pulse/agent.token
fi
chown root:pulse-agent /etc/pulse/agent.token && chmod 640 /etc/pulse/agent.token

systemctl daemon-reload
systemctl enable --now pulse-agent
echo "pulse-agent is running. Edit /etc/pulse/agent.toml to watch units, certs and probes, then: systemctl restart pulse-agent"
