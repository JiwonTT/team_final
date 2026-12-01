#!/usr/bin/env bash
# team_final 폴더(바로버림 앱)를 EC2 ~/app 에 올리고 clean-and-where 서비스로 시작합니다.
# Mac 터미널에서 이 폴더 안에서 실행:   bash deploy.sh
# 모든 명령은 ssh/rsync로 하나씩 실행하고, EC2 안의 파일을 직접 고치지 않습니다.
# 출력은 deploy_log.txt 에도 남습니다.
set -u
cd "$(dirname "$0")"
exec > >(tee deploy_log.txt) 2>&1

[ -f "$(dirname "$0")/deploy.env" ] && source "$(dirname "$0")/deploy.env"   # EC2_HOST, KEY (깃에 올리지 않음)
HOST="ec2-user@${EC2_HOST:?deploy.env 에 EC2_HOST=<EC2 퍼블릭 IP> 를 적어 주세요 (deploy.env.example 참고)}"
KEY="${KEY:-$HOME/.ssh/ec2-key.pem}"
if [ ! -f "$KEY" ]; then
  echo "키 파일이 없습니다: $KEY"
  echo "찾은 후보:"; find "$HOME" -maxdepth 4 -name '*.pem' 2>/dev/null
  echo "→ KEY=<위 경로> bash deploy.sh 로 다시 실행하세요"; exit 1
fi
chmod 400 "$KEY" 2>/dev/null
SSH_OPTS=(-i "$KEY" -o StrictHostKeyChecking=accept-new -o ConnectTimeout=10)
run() { echo "\$ ssh $HOST '$1'"; ssh "${SSH_OPTS[@]}" "$HOST" "$1"; }

echo "===== 1) 접속 확인 ====="
run 'echo 접속 OK; hostname; uptime; ls -A ~/app' || { echo "접속 실패 — 키 경로·보안그룹 22번 포트를 확인하세요"; exit 1; }

echo; echo "===== 2) ~/app 에서 .venv 만 남기고 지우기 ====="
run 'cd ~/app && find . -mindepth 1 -maxdepth 1 ! -name .venv -exec rm -rf {} + && ls -A ~/app'

echo; echo "===== 3) 파일 올리기 (.venv, __pycache__, 로그 제외) ====="
echo "\$ rsync -av ./ $HOST:~/app/"
rsync -av --exclude '.venv' --exclude 'venv' --exclude '__pycache__' --exclude 'deploy_log.txt' \
      --exclude 'eval_results' --exclude 'places_성동구.csv' --exclude '_ocr' --exclude 'experiments' --exclude '.DS_Store' --exclude 'deploy.env' --exclude 'docs' --exclude '.git' \
      -e "ssh ${SSH_OPTS[*]}" ./ "$HOST:~/app/"
run 'ls -A ~/app'

echo; echo "===== 4) 패키지 설치 (requirements.txt) ====="
run 'cd ~/app && .venv/bin/python --version && .venv/bin/pip install -q -r requirements.txt && echo 설치 OK'

echo; echo "===== 5) 장소 데이터: data/raw → 좌표 정리 → places 표 ====="
run 'cd ~/app && .venv/bin/python load_places.py --init'
echo "(주소→좌표 변환: AWS Location → 무료 지오코더 순. 처음 한 번은 2~5분 걸립니다. 결과는 EC2 ~/clean_where_cache 에 저장돼 다음부터 빠릅니다)"
run 'cd ~/app && .venv/bin/python prepare_places.py --district 성동구 && .venv/bin/python load_places.py data/places_성동구.csv --replace'
echo "\$ scp (정리된 표를 내 폴더 data/ 로 가져오기)"
scp "${SSH_OPTS[@]}" "$HOST:~/app/data/places_성동구.csv" data/ && echo "data/places_성동구.csv 저장"

echo; echo "===== 5-2) 분리배출 안내 자료 → recycle_guide (이미지·스캔 PDF는 Nova Lite로 글로 옮김) ====="
echo "(자료가 바뀌었을 때만 다시 만듭니다. 처음 한 번은 5~10분 걸릴 수 있습니다)"
run 'cd ~/app && .venv/bin/python load_docs.py'
echo "\$ scp (Nova Lite가 읽어 낸 글을 내 폴더 data/_ocr 로 가져오기 — 내용 확인용)"
mkdir -p data/_ocr && scp -q "${SSH_OPTS[@]}" "$HOST:~/clean_where_cache/ocr_by_file/*.txt" data/_ocr/ 2>/dev/null && ls data/_ocr | sed 's/^/  /'

echo; echo "===== 6) 바로버림 서비스로 시작 (campus-app 은 끄기) ====="
run 'if systemctl list-unit-files campus-app.service | grep -q campus-app; then sudo systemctl disable --now campus-app.service && echo "campus-app 중지·비활성화"; else echo "campus-app 없음"; fi'
run 'sudo cp ~/app/deploy/clean-and-where.service /etc/systemd/system/clean-and-where.service && sudo systemctl daemon-reload && sudo systemctl enable clean-and-where.service && sudo systemctl restart clean-and-where.service && sleep 6 && systemctl is-active clean-and-where.service && sudo journalctl -u clean-and-where.service -n 8 --no-pager'
run 'curl -s -o /dev/null -w "앱 응답 HTTP %{http_code}\n" http://localhost:8501/'

echo; echo "===== 6-2) HTTPS 주소 (Cloudflare 임시 터널) ====="
run 'mkdir -p ~/bin && if [ ! -x ~/bin/cloudflared ]; then A=$(uname -m); [ "$A" = aarch64 ] && A=arm64 || A=amd64; curl -fsSL -o ~/bin/cloudflared https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-$A && chmod +x ~/bin/cloudflared; fi; ~/bin/cloudflared --version'
run 'sudo cp ~/app/deploy/clean-and-where-tunnel.service /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl enable --now clean-and-where-tunnel.service && systemctl is-active clean-and-where-tunnel.service'
echo "(터널은 이미 켜져 있으면 다시 시작하지 않으므로 주소가 그대로 유지됩니다)"
URL=""
for i in 1 2 3 4 5 6; do
  URL=$(ssh "${SSH_OPTS[@]}" "$HOST" "sudo journalctl -u clean-and-where-tunnel.service --no-pager | grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' | tail -1")
  [ -n "$URL" ] && break; sleep 5
done
echo "HTTPS 주소: ${URL:-아직 없음 (잠시 후 bash tunnel_url.sh)}"

echo; echo "===== 7) checkdb.py ====="
run 'cd ~/app && .venv/bin/python checkdb.py'

echo; echo "끝. 바로버림"
echo "  휴대폰·위치 사용: ${URL:-bash tunnel_url.sh 로 확인}"
echo "  (위치 없이) http://${HOST#*@}:8501"
