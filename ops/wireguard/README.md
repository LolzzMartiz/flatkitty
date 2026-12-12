> **DRAFT - NOT DEPLOYED. Owner sign-off required before any use on the VMs (only if topology B is chosen).**

# WireGuard mesh (layouts B and C)

One mesh, `10.77.0.0/24`. Only UDP 51820 is opened publicly (OCI security list and ufw). The LLM port (8080), Uptime
Kuma and the backup pull travel over `wg0` only.

| IP | Node | Layout |
|---|---|---|
| 10.77.0.1 | vm-app (web, worker, caddy) | B, C |
| 10.77.0.2 | vm-llm (llama-server) | B |
| 10.77.0.3 | micro-mon (Uptime Kuma) | C |
| 10.77.0.4 | micro-bak (backup pull) | C |

Layout A+ needs none of this.

## Deploy-time steps (on each VM)

1. `sudo apt install -y wireguard-tools`
2. `sudo ./gen-wg.sh keygen` creates the private key on this VM (mode 0600, never copied) and prints the public key.
   Keys are generated at deploy time only; nothing in the repo is a real key.
3. Collect the other nodes' public keys and public IPs into `peers.txt`, one line each:
   `vm-llm 10.77.0.2 203.0.113.10 <public key>`
4. `sudo ./gen-wg.sh render 10.77.0.1 peers.txt` writes `/etc/wireguard/wg0.conf`, then
   `sudo systemctl enable --now wg-quick@wg0`.
5. Open `51820/udp` in the OCI security list and `sudo ufw allow 51820/udp`. Allow `8080` only on `wg0`:
   `sudo ufw allow in on wg0 to any port 8080 proto tcp`.
6. Check: `sudo wg show` shows a recent handshake; from vm-app `curl -fsS http://10.77.0.2:8080/health`.

## Rules

- Never commit `wg0.conf`, `private.key` or `peers.txt` with real endpoints (`.gitignore` covers `ops/wireguard/*.key`).
- To rotate a node: delete its `private.key`, run `keygen`, update the peers' `peers.txt`, re-`render` on each node.
- llama-server also needs `--api-key` (`LLM_API_KEY`) as a second layer; WireGuard is the network boundary.
