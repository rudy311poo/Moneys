#!/usr/bin/env bash
# Run this on the Proxmox host shell (proxmoxl), from a copy of this folder.
#
#   scp -r /path/to/Moneys root@proxmoxl:/root/moneys
#   ssh root@proxmoxl
#   bash /root/moneys/proxmox-setup.sh
#
# Optional overrides: VMID=210 BRIDGE=vmbr0 ROOT_STORAGE=local-lvm bash proxmox-setup.sh
#
# The container listens on port 8501 for your LAN. Do not forward that port to the internet.

set -euo pipefail

# Do not use HOSTNAME; the Proxmox host already sets that to its own name.
CT_HOSTNAME="${CT_HOSTNAME:-moneys}"
BRIDGE="${BRIDGE:-vmbr0}"
DISK_GB="${DISK_GB:-8}"
MEMORY_MB="${MEMORY_MB:-2048}"
CORES="${CORES:-2}"
SWAP_MB="${SWAP_MB:-512}"
TEMPLATE_STORAGE="${TEMPLATE_STORAGE:-local}"
ROOT_STORAGE="${ROOT_STORAGE:-}"
VMID="${VMID:-}"

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

die() { echo "error: $*" >&2; exit 1; }

[[ "$(id -u)" -eq 0 ]] || die "run this as root on the Proxmox host"
command -v pct >/dev/null || die "pct not found; this script runs on the Proxmox host, not inside a guest"
[[ -f "$SRC/app.py" && -f "$SRC/claim.py" && -f "$SRC/.streamlit/config.toml" ]] || die "app.py, claim.py, and .streamlit/config.toml must sit next to this script"

if [[ -z "$VMID" ]]; then
  for id in $(seq 200 299); do
    if ! pct list | awk 'NR>1 {print $1}' | grep -qx "$id"; then
      VMID="$id"
      break
    fi
  done
  [[ -n "$VMID" ]] || die "no free container id between 200 and 299; set VMID= explicitly"
fi

if pct list | awk 'NR>1 {print $1}' | grep -qx "$VMID"; then
  die "container $VMID already exists. Pick another with VMID=... or remove it with: pct stop $VMID && pct destroy $VMID"
fi

ip link show "$BRIDGE" >/dev/null 2>&1 || die "bridge $BRIDGE does not exist. Set BRIDGE= to your LAN bridge"

if [[ -z "$ROOT_STORAGE" ]]; then
  if pvesm status | awk 'NR>1 {print $1}' | grep -qx "local-lvm"; then
    ROOT_STORAGE="local-lvm"
  else
    ROOT_STORAGE="$(pvesm status -content rootdir | awk 'NR>1 {print $1; exit}')"
  fi
fi
[[ -n "$ROOT_STORAGE" ]] || die "could not find storage for the container disk. Set ROOT_STORAGE="

echo "Looking for a Debian 12 template on storage '$TEMPLATE_STORAGE'..."
if ! pveam list "$TEMPLATE_STORAGE" | awk 'NR>1 {print $1}' | grep -q "debian-12-standard"; then
  pveam update
  template_name="$(pveam available --section system | awk '/debian-12-standard/ {print $2}' | sort | tail -1)"
  [[ -n "$template_name" ]] || die "no debian-12-standard template listed. Run: pveam update && pveam available --section system"
  echo "Downloading $template_name ..."
  pveam download "$TEMPLATE_STORAGE" "$template_name"
fi
template_vol="$(pveam list "$TEMPLATE_STORAGE" | awk '/debian-12-standard/ {print $1}' | sort | tail -1)"
[[ -n "$template_vol" ]] || die "Debian 12 template still missing from $TEMPLATE_STORAGE"

echo "Creating container $VMID ($CT_HOSTNAME) on $ROOT_STORAGE, ${DISK_GB}G, ${MEMORY_MB}MB, bridge $BRIDGE"
pct create "$VMID" "$template_vol" \
  --hostname "$CT_HOSTNAME" \
  --unprivileged 1 \
  --ostype debian \
  --memory "$MEMORY_MB" \
  --swap "$SWAP_MB" \
  --cores "$CORES" \
  --rootfs "${ROOT_STORAGE}:${DISK_GB}" \
  --net0 "name=eth0,bridge=${BRIDGE},ip=dhcp" \
  --onboot 1 \
  --start 0

pct start "$VMID"

echo "Waiting for the container to boot..."
ready=""
for _ in $(seq 1 30); do
  if pct exec "$VMID" -- true 2>/dev/null; then
    ready=1
    break
  fi
  sleep 2
done
[[ -n "$ready" ]] || die "container $VMID did not accept commands. Check: pct status $VMID"

install_tmp="$(mktemp)"
unit_tmp="$(mktemp)"
trap 'rm -f "$install_tmp" "$unit_tmp"' EXIT

cat >"$install_tmp" <<'EOF'
#!/bin/bash
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y python3 python3-venv python3-pip ca-certificates
if ! id moneys >/dev/null 2>&1; then
  useradd --system --create-home --home-dir /opt/moneys --shell /usr/sbin/nologin moneys
fi
mkdir -p /opt/moneys/.streamlit
python3 -m venv /opt/moneys/.venv
/opt/moneys/.venv/bin/pip install --upgrade pip
/opt/moneys/.venv/bin/pip install requests python-dotenv streamlit pandas altair numpy
# This copy is reached from the LAN. The Windows copy stays on localhost.
sed -i 's/address = "127.0.0.1"/address = "0.0.0.0"/' /opt/moneys/.streamlit/config.toml
chown -R moneys:moneys /opt/moneys
systemctl daemon-reload
systemctl enable --now moneys.service
EOF

cat >"$unit_tmp" <<'EOF'
[Unit]
Description=My Finances dashboard
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=moneys
Group=moneys
WorkingDirectory=/opt/moneys
Environment=HOME=/opt/moneys
ExecStart=/opt/moneys/.venv/bin/python -m streamlit run /opt/moneys/app.py --server.address 0.0.0.0 --server.port 8501 --server.headless true
Restart=on-failure
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

echo "Installing Python and the dashboard inside the container..."
pct exec "$VMID" -- mkdir -p /opt/moneys/.streamlit
pct push "$VMID" "$SRC/app.py" /opt/moneys/app.py
pct push "$VMID" "$SRC/claim.py" /opt/moneys/claim.py
pct push "$VMID" "$SRC/.gitignore" /opt/moneys/.gitignore
pct push "$VMID" "$SRC/.streamlit/config.toml" /opt/moneys/.streamlit/config.toml
pct push "$VMID" "$unit_tmp" /etc/systemd/system/moneys.service
pct push "$VMID" "$install_tmp" /root/moneys-install.sh
pct exec "$VMID" -- bash /root/moneys-install.sh
pct exec "$VMID" -- rm -f /root/moneys-install.sh

if [[ -f "$SRC/.env" ]]; then
  pct push "$VMID" "$SRC/.env" /opt/moneys/.env
  pct exec "$VMID" -- chown moneys:moneys /opt/moneys/.env
  pct exec "$VMID" -- chmod 600 /opt/moneys/.env
  pct exec "$VMID" -- systemctl restart moneys.service
  echo "Copied .env into the container. Its contents were not printed."
  echo "You can delete the copy on this host when you are done: $SRC/.env"
else
  echo "No .env was next to this script, so the dashboard has no bank access yet."
  echo "Claim it from a terminal (the prompt hides what you paste):"
  echo "  pct enter $VMID"
  echo "  su -s /bin/bash moneys -c 'cd /opt/moneys && /opt/moneys/.venv/bin/python claim.py'"
  echo "  systemctl restart moneys.service"
fi

ip_addr=""
for _ in $(seq 1 20); do
  ip_addr="$(pct exec "$VMID" -- hostname -I 2>/dev/null | awk '{print $1}' || true)"
  if [[ -n "$ip_addr" ]]; then
    break
  fi
  sleep 2
done

echo
echo "Container $VMID ($CT_HOSTNAME) is up."
if [[ -n "$ip_addr" ]]; then
  echo "Dashboard: http://${ip_addr}:8501"
else
  echo "No address yet. Check with: pct exec $VMID -- hostname -I"
fi
echo "Service: pct exec $VMID -- systemctl status moneys.service"
echo "Leave port 8501 on your LAN only. Do not publish it to the internet."
