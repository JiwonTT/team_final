#!/usr/bin/env bash
# 에이전트 모델 비교 (Nova Lite vs Sonnet 4.6)를 EC2에서 돌리고 결과를 experiments/ 로 가져옵니다.
# 사용: bash run_agent_compare.sh      (몇 분 걸립니다)
set -u
cd "$(dirname "$0")"
[ -f "$(dirname "$0")/deploy.env" ] && source "$(dirname "$0")/deploy.env"   # EC2_HOST, KEY (깃에 올리지 않음)
HOST="ec2-user@${EC2_HOST:?deploy.env 에 EC2_HOST=<EC2 퍼블릭 IP> 를 적어 주세요 (deploy.env.example 참고)}"
KEY="${KEY:-$HOME/.ssh/ec2-key.pem}"
SSH_OPTS=(-i "$KEY" -o StrictHostKeyChecking=accept-new -o ConnectTimeout=10)
echo "\$ ssh $HOST 'cd ~/app && .venv/bin/python -u evaluate.py compare'"
ssh "${SSH_OPTS[@]}" "$HOST" "cd ~/app && .venv/bin/python -u evaluate.py compare" 2>&1 | grep -v -E 'post-quantum|store now|server may need'
mkdir -p experiments && scp -q "${SSH_OPTS[@]}" "$HOST:~/app/experiments/agent_compare.*" experiments/ && echo "→ experiments/agent_compare.md 를 내 폴더로 가져왔습니다"
