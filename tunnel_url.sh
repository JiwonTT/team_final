#!/usr/bin/env bash
# 지금 켜져 있는 Clean & Where HTTPS 주소(Cloudflare 임시 터널)를 보여 줍니다.
# 사용: bash tunnel_url.sh          새 주소로 바꾸기: bash tunnel_url.sh --new
[ -f "$(dirname "$0")/deploy.env" ] && source "$(dirname "$0")/deploy.env"   # EC2_HOST, KEY (깃에 올리지 않음)
HOST="ec2-user@${EC2_HOST:?deploy.env 에 EC2_HOST=<EC2 퍼블릭 IP> 를 적어 주세요 (deploy.env.example 참고)}"
KEY="${KEY:-$HOME/.ssh/ec2-key.pem}"
SSH=(ssh -i "$KEY" -o StrictHostKeyChecking=accept-new -o ConnectTimeout=10 "$HOST")
if [ "${1:-}" = "--new" ]; then
  "${SSH[@]}" 'sudo systemctl restart clean-and-where-tunnel.service' && echo "터널 다시 시작 (주소가 바뀝니다)"; sleep 8
fi
"${SSH[@]}" "systemctl is-active clean-and-where-tunnel.service; sudo journalctl -u clean-and-where-tunnel.service --no-pager | grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' | tail -1"
