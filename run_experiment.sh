#!/usr/bin/env bash
# RAG·청킹 전략 비교 실험을 EC2에서 돌리고 결과(experiments/)를 내 폴더로 가져옵니다.
# 사용: bash run_experiment.sh                  (검색 적중·답 키워드 점수)
#       bash run_experiment.sh <S3 버킷>        (+ Bedrock RAG 평가 입력 jsonl 을 S3에 올림, step06 방식)
#       bash run_experiment.sh report <S3 버킷>  (Bedrock 평가 작업이 끝난 뒤 점수를 표에 합치기)
#       bash run_experiment.sh <S3 버킷> v5     (v5만 돌려 기존 결과에 합치기)
set -u
cd "$(dirname "$0")"
[ -f "$(dirname "$0")/deploy.env" ] && source "$(dirname "$0")/deploy.env"   # EC2_HOST, KEY (깃에 올리지 않음)
HOST="ec2-user@${EC2_HOST:?deploy.env 에 EC2_HOST=<EC2 퍼블릭 IP> 를 적어 주세요 (deploy.env.example 참고)}"
KEY="${KEY:-$HOME/.ssh/ec2-key.pem}"
SSH_OPTS=(-i "$KEY" -o StrictHostKeyChecking=accept-new -o ConnectTimeout=10)
if [ "${1:-}" = "report" ]; then
  CMD="experiment.py report --bucket ${2:?S3 버킷 이름}"
else
  CMD="experiment.py run${1:+ --bucket $1}${2:+ --only $2}"
fi
if [ -n "${2:-}" ] && [ -f experiments/results.json ]; then   # --only: 이전 전략 결과를 서버로 다시 보냄 (배포 때 지워지므로)
  ssh "${SSH_OPTS[@]}" "$HOST" "mkdir -p ~/app/experiments" && scp -q "${SSH_OPTS[@]}" experiments/results.json "$HOST:~/app/experiments/"
fi
echo "\$ ssh $HOST 'cd ~/app && .venv/bin/python $CMD'   (처음엔 10분 넘게 걸릴 수 있습니다. 진행 상황이 바로바로 나옵니다)"
ssh "${SSH_OPTS[@]}" "$HOST" "cd ~/app && .venv/bin/python -u $CMD" 2>&1 | grep -v -E 'post-quantum|store now|server may need'
mkdir -p experiments && scp -q "${SSH_OPTS[@]}" "$HOST:~/app/experiments/*" experiments/ && echo "→ experiments/results.md 를 내 폴더로 가져왔습니다"
