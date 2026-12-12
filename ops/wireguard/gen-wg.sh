#!/usr/bin/env bash
# DRAFT - NOT DEPLOYED. Owner sign-off required before any use on the VMs (only if topology B is chosen).
# Deploy-time WireGuard setup. Keys are generated ON each VM and the private key never leaves it.
#   sudo ./gen-wg.sh keygen                  -> writes /etc/wireguard/private.key (0600), prints the PUBLIC key
#   sudo ./gen-wg.sh render SELF_IP peers.txt -> writes /etc/wireguard/wg0.conf from wg0.conf.tmpl
# peers.txt: one line per other node:  name  mesh_ip  public_ip  public_key   (public keys are safe to paste)
set -euo pipefail
umask 077
DIR=/etc/wireguard
HERE="$(cd "$(dirname "$0")" && pwd)"
cmd="${1:-}"
case "$cmd" in
  keygen)
    command -v wg >/dev/null || { echo "install wireguard-tools first (apt install wireguard-tools)"; exit 1; }
    mkdir -p "$DIR"
    if [ -s "$DIR/private.key" ]; then
      echo "private key already exists, keeping it" >&2
    else
      wg genkey > "$DIR/private.key"
    fi
    chmod 600 "$DIR/private.key"
    wg pubkey < "$DIR/private.key" | tee "$DIR/public.key"
    ;;
  render)
    self_ip="${2:?usage: render SELF_IP peers.txt}"; peers="${3:?usage: render SELF_IP peers.txt}"
    [ -s "$DIR/private.key" ] || { echo "run keygen first"; exit 1; }
    case "$self_ip" in 10.77.0.[1-9]|10.77.0.[1-9][0-9]) ;; *) echo "SELF_IP must be inside 10.77.0.0/24"; exit 1;; esac
    iface="$(sed -n '/^\[Peer\]/q;p' "$HERE/wg0.conf.tmpl" | sed "s|{{SELF_IP}}|$self_ip|; s|{{SELF_PRIVATE_KEY}}|$(cat "$DIR/private.key")|")"
    peer_tmpl="$(sed -n '/^\[Peer\]/,$p' "$HERE/wg0.conf.tmpl")"
    out="$DIR/wg0.conf"
    printf '%s\n' "$iface" > "$out"
    grep -v '^\s*\(#\|$\)' "$peers" | while read -r name mip pip pub; do
      printf '\n%s\n' "$peer_tmpl" | sed "s|{{PEER_NAME}}|$name|; s|{{PEER_PUBLIC_KEY}}|$pub|; s|{{PEER_PUBLIC_IP}}|$pip|; s|{{PEER_IP}}|$mip|" >> "$out"
    done
    chmod 600 "$out"
    echo "wrote $out; start with: systemctl enable --now wg-quick@wg0"
    ;;
  *) echo "usage: $0 keygen | render SELF_IP peers.txt"; exit 2;;
esac
