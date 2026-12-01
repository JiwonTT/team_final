# 바로버림 (Barobeorim)

버릴 쓰레기를 말하면, **어떻게 버리는지**와 **내 위치에서 가장 가까운 배출 장소**를 글과 지도로 알려 주는 성동구 쓰레기 배출 안내 AI 에이전트입니다.

> 한양대학교 인공지능학과 · Vibe to Production 팀 프로젝트

- 예: "다 마신 테이크아웃 컵 어디다 버려?" → "깨끗한가요?" 되묻기 → 배출 방법 + 가까운 장소 ①②③ 지도 표시
- 배출 분류는 **일반쓰레기(종량제)** 또는 **재활용(종류)** 두 가지로만 안내
- 위치 권한을 허용하지 않으면 한양대학교를 기본 위치로 사용

## 시연

<p align="center">
  <img src="docs/demo.gif" alt="바로버림 시연: 질문 → 되묻기 → 배출 방법과 가까운 장소 지도" width="420">
</p>

<p align="center"><sub>1.5배속</sub></p>

## 구조

```
질문 ─▶ LangGraph 에이전트 (Claude Sonnet 4.6)
          ├─ find_rule(item)      : 배출 방법 검색 (RAG: 질문 재작성 → PGVector)
          └─ nearest_place(kind)  : 내 위치에서 가까운 장소 3곳 (RDS places 표, 거리 계산)
       ─▶ 답변 + folium 지도 (번호 ①②③ 일치)
```

| 구성 | 사용한 것 |
|---|---|
| 에이전트 | LangGraph (model ↔ tools), Claude Sonnet 4.6 (`jp.` 리전 간 추론 프로필) |
| 질문 재작성 | Amazon Nova Lite (`apac.`) |
| OCR | Claude Sonnet 4.6 (PDF·이미지 안내문 글자 읽기) |
| 임베딩 / 벡터 DB | Amazon Titan Embeddings v2 / RDS PostgreSQL + PGVector |
| 화면 | Streamlit, folium (OpenFreeMap 벡터 지도), 브라우저 위치 (`streamlit_js_eval`) |
| 배포 | EC2 + systemd, Cloudflare 터널 (위치 권한용 HTTPS) |
| 평가 | Bedrock RAG 평가 작업 (S3 jsonl), 에이전트 도구 선택 평가 |

## 파일

| 파일 | 내용 |
|---|---|
| `app.py` | Streamlit 앱 (지도 고정 + 채팅) |
| `agent.py` | LangGraph 그래프, 도구 `find_rule` · `nearest_place`, 프롬프트, 검색 설정 |
| `db.py`, `checkdb.py` | PGVector 연결, DB 상태 확인 |
| `load_docs.py` | 안내문 읽기(OCR) → 청킹 → 임베딩 → PGVector 저장 |
| `prepare_places.py`, `load_places.py` | 공공데이터 → 좌표 정리 → places 표 |
| `experiment.py`, `run_experiment.sh` | RAG·청킹 전략 v1~v5 실험, Bedrock 평가용 jsonl |
| `evaluate.py`, `run_agent_compare.sh` | 에이전트 모델 비교 (Nova Lite vs Sonnet 4.6) |
| `eval_questions.csv` | 평가 질문 14개 |
| `deploy.sh`, `deploy/`, `tunnel_url.sh`, `deploy.env.example` | EC2 배포, systemd 서비스, HTTPS 주소 확인, 접속 정보 견본 |
| `data/` | 공공데이터·안내문 원본, OCR 결과 ([data/README.md](data/README.md)) |
| `docs/` | 시연 영상 (`demo.gif`) |
| `experiments/` | 실험 결과 (`results.md`, `agent_compare.md`) |

## 실행

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env              # AWS 리전, 모델 ID, RDS 접속 정보 입력

python load_places.py --init
python prepare_places.py --district 성동구
python load_places.py data/places_성동구.csv --replace
python load_docs.py               # data/ 안내문 → PGVector
streamlit run app.py
```

EC2 배포: `cp deploy.env.example deploy.env` 로 EC2 주소와 키 경로를 적은 뒤 `bash deploy.sh`

## 결과

### RAG · 청킹 전략 (Bedrock RAG 평가, 채점 모델 Sonnet 4.6, 0~1점)

| 전략 | 문서 읽기 | 청킹 | 검색 | 정확성 | 완전성 | 충실도 | 유용성 |
|---|---|---|---|---|---|---|---|
| v1 | PDF 글자만 (이미지 못 읽음) | 500자 / 겹침 100 | 벡터 상위 3개 | 0.14 | 0.12 | 0.43 | 0.39 |
| v2 | + Nova Lite OCR | md는 제목 단위, 나머지 700자 / 100 | v1과 같음 | 0.18 | 0.16 | 0.52 | 0.51 |
| v3 | OCR을 Sonnet 4.6으로 교체 | v2와 같음 | v1과 같음 | 0.46 | 0.48 | 0.68 | 0.61 |
| **v4 (앱)** | + 품목별 배출 기준 문서 | v2와 같음 | 질문 재작성 + 유사도 거리 0.6 이내 상위 4개 | **0.68** | **0.70** | **0.98** | **0.73** |

- v4의 "거리 0.6 이내"는 지도 거리가 아니라 질문과 문서 조각의 뜻 차이입니다. 관련 없는 조각을 빼서 충실도가 올랐습니다.
- v5(하이브리드 검색)도 시도했지만 충실도가 0.91로 떨어져 앱에는 v4를 씁니다. 자세한 내용: [experiments/results.md](experiments/results.md)

### 에이전트 모델 (질문 14개, 필요한 도구를 제대로 불렀는지)

| 모델 | 도구 선택 | 장소 종류 | 되묻기 | 지도 표시 | 평균 응답 |
|---|---|---|---|---|---|
| Nova Lite | 7/14 | 9/14 | 14/14 | 10/14 | 2.6초 |
| **Sonnet 4.6** | **14/14** | **13/14** | **14/14** | **14/14** | 5.1초 |

자세한 내용: [experiments/agent_compare.md](experiments/agent_compare.md)

## 데이터 출처
- 서울 열린데이터광장 / 공공데이터포털: 서울시 가로쓰레기통 설치정보, 성동구 재활용정거장 현황, 서울시 버스정류소 위치정보
- 성동구청 분리배출 안내문 (직접 수집), 한양대학교 학생 자치 공간 청결 관리 안내
