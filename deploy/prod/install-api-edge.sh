#!/bin/bash
# 在已授权的 Vultr 主机上执行一次。仅变更 API 站点，不修改系统网络。
set -euo pipefail
umask 077
host=api.gateway.example
site=/etc/nginx/sites-available/api-gateway
link=/etc/nginx/sites-enabled/api-gateway
fallback=/etc/nginx/conf.d/00-reject-ip.conf
default=/etc/nginx/sites-enabled/default
ip link show wg0 >/dev/null
ping -c 2 -W 3 192.0.2.2 >/dev/null
out=$(curl -4fsS --max-time 8 https://api.ipify.org)
addr=$(getent ahostsv4 "$host" | cut -d' ' -f1 | sort -u)
[[ -n $addr && $addr == "$out" ]] || { echo DNS_MISMATCH; exit 1; }
[[ -L $default && $(readlink -f "$default") == /etc/nginx/sites-available/default ]]
for file in "$site" "$link" "$fallback"; do [[ ! -e $file && ! -L $file ]]; done
work=$(mktemp -d /var/backups/demo-gateway-edge.XXXXXXXX)
echo "backup=$work"
export DEBIAN_FRONTEND=noninteractive
apt update >"$work/apt.log" 2>&1
apt install -y nginx certbot python3-certbot-nginx >>"$work/apt.log" 2>&1
nginx -t >"$work/check.log" 2>&1
cp -a "$default" "$work/default"
cp -p /etc/nginx/sites-available/default "$work/default.conf"
rollback() {
  trap - ERR
  for file in "$link" "$site" "$fallback"; do
    if [[ -L $file || -e $file ]]; then mv "$file" "$work/$(basename "$(dirname "$file")")-$(basename "$file")"; fi
  done
  if [[ ! -L $default && ! -e $default ]]; then cp -a "$work/default" "$default"; fi
  nginx -t >>"$work/check.log" 2>&1 && systemctl reload nginx && echo RESTORED
}
trap rollback ERR
cat >"$site" <<'NGINX'
server {
    listen 80;
    listen [::]:80;
    server_name api.gateway.example;
    client_max_body_size 50m;
    location / {
        proxy_pass http://192.0.2.2:3000;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_buffering off;
        proxy_cache off;
        chunked_transfer_encoding on;
        proxy_read_timeout 600s;
        proxy_send_timeout 600s;
        proxy_connect_timeout 30s;
    }
}
NGINX
ln -s "$site" "$link"
unlink "$default"
nginx -t >>"$work/check.log" 2>&1
systemctl reload nginx
echo HTTP_READY
certbot --nginx -d "$host" --register-unsafely-without-email --agree-tos --redirect --non-interactive >"$work/issue.log" 2>&1
echo TLS_ISSUED
cat >"$fallback" <<'NGINX'
server {
    listen 80 default_server;
    listen [::]:80 default_server;
    server_name _;
    return 444;
}
server {
    listen 443 ssl default_server;
    listen [::]:443 ssl default_server;
    server_name _;
    ssl_reject_handshake on;
    return 444;
}
NGINX
nginx -t >>"$work/check.log" 2>&1
systemctl reload nginx
trap - ERR
echo HTTPS_READY
certbot renew --dry-run --cert-name "$host" --non-interactive --no-random-sleep-on-renew >"$work/renew.log" 2>&1
echo RENEW_OK
