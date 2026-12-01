"""RAG·청킹 전략 비교 실험 (발표 자료용). EC2에서 실행.

같은 질문 세트(eval_questions.csv)로 전략마다 컬렉션을 따로 만들고 점수를 비교합니다.
  v1_처음      : PDF 글자만 읽기(이미지 PDF·사진은 못 읽음), 글자 수 500/100 청킹, 기본 검색 k=3, 질문 그대로
  v2_NovaOCR   : + Nova Lite OCR, md 제목 단위 청킹, 700/100 청킹            (검색은 v1과 같음)
  v3_SonnetOCR : OCR만 Sonnet 4.6 + 그대로 옮기기 프롬프트 + 반복 제거로 교체 (Nova OCR의 반복·지어내기 문제 해결)
  v4_최종      : + 품목별 배출 기준 문서, 질문 재작성, 거리 임계값 검색 k=4
  v5_하이브리드: 검색을 하이브리드(벡터+키워드 재정렬, 최소 2개)로, 재작성 v2(장소·상태 유지)  (앱에서 쓰는 설정)

점수
  1) 검색 적중률 (step06 '검색 비교' 채점과 같음): 찾은 조각에 answer_keyword가 있으면 O
  2) 답 키워드 포함률: 생성한 답에 answer_keyword가 있으면 O
  3) Bedrock RAG 평가 (step06과 같음): --bucket 을 주면 전략마다 s3://버킷/input/rag-v1.jsonl … 을 올림 (S3 경로는 영문만)
     → Bedrock 콘솔에서 RAG 평가 작업을 전략마다 만든 뒤:  experiment.py report --bucket <버킷>

사용:  .venv/bin/python experiment.py run [--bucket <S3 버킷>]
       .venv/bin/python experiment.py report --bucket <S3 버킷>     # Bedrock 점수까지 합쳐 표 다시 만들기
결과:  experiments/results.md, experiments/results.json
"""
import argparse
import csv
import json
import os
import re
import time

from dotenv import load_dotenv

from agent import chat_model, clean_text, rewrite_query, search_rules
from load_docs import OCR_PROMPT, OCR_PROMPT_V1, build_collection, doc_files

load_dotenv()
RULES_DOC = "바로버림_품목별_배출기준.md"
NOVA = os.getenv("LIGHT_MODEL_ID")
SONNET = os.getenv("OCR_MODEL_ID") or NOVA
CONFIGS = {
    "v1_처음": {"desc": "PDF 글자만(OCR 없음) · 글자 수 500/100 · 기본 검색 k=3 · 질문 그대로",
              "ocr": False, "ocr_model": None, "md_headers": False, "chunk": 500, "overlap": 100, "rules_doc": False,
              "search": {"mode": "basic", "k": 3, "rewrite": False, "max_distance": 0.6}},
    "v2_NovaOCR": {"desc": "+ Nova Lite OCR(형식 지정 프롬프트) · md 제목 단위 · 700/100 · 검색은 v1과 같음",
                   "ocr": True, "ocr_model": NOVA, "md_headers": True, "chunk": 700, "overlap": 100, "rules_doc": False,
                   "search": {"mode": "basic", "k": 3, "rewrite": False, "max_distance": 0.6}},
    "v3_SonnetOCR": {"desc": "OCR을 Sonnet 4.6 + 그대로 옮기기 프롬프트 + 반복 제거로 교체 · 나머지는 v2와 같음",
                     "ocr": True, "ocr_model": SONNET, "md_headers": True, "chunk": 700, "overlap": 100,
                     "rules_doc": False, "search": {"mode": "basic", "k": 3, "rewrite": False, "max_distance": 0.6}},
    "v4_최종": {"desc": "+ 품목별 배출 기준 문서 · 질문 재작성 · 거리 임계값(0.6) k=4 (앱 설정)",
              "ocr": True, "ocr_model": SONNET, "md_headers": True, "chunk": 700, "overlap": 100, "rules_doc": True,
              "search": {"mode": "threshold", "k": 4, "rewrite": True, "rewrite_v": 1, "max_distance": 0.6}},
    "v5_하이브리드": {"desc": "검색을 하이브리드(벡터 15개 → 키워드 재정렬, 최소 2개 보장) k=5로 · 질문 재작성 v2(장소·상태 유지)",
                 "ocr": True, "ocr_model": SONNET, "md_headers": True, "chunk": 700, "overlap": 100, "rules_doc": True,
                 "search": {"mode": "hybrid", "k": 5, "rewrite": True, "rewrite_v": 2, "max_distance": 0.6}},
}
RAG_PROMPT = ("당신은 성동구 쓰레기 배출 안내 도우미입니다. <context> 안의 내용만 근거로 세 문장 이내로 답하세요. "
              "배출 분류는 '일반쓰레기(종량제 봉투)' 또는 '재활용(종류)'로만 말하세요. "
              "근거가 없으면 '제공된 문서에서 찾을 수 없습니다.'라고만 답하세요.")
OUT = "experiments"
MODEL_TAG = "model"


def has_kw(text, kw):
    text = re.sub(r"\s+", " ", text or "")
    return any(k.strip() and k.strip() in text for k in kw.split("|"))


def run(bucket=None, only=None):
    os.makedirs(OUT, exist_ok=True)
    questions = list(csv.DictReader(open("eval_questions.csv", encoding="utf-8")))
    model_id = os.environ["AGENT_MODEL_ID"]
    model = chat_model(model_id)
    global MODEL_TAG                                   # 콘솔에 넣을 짧은 영문 이름 (step06의 'nova-lite'처럼)
    MODEL_TAG = re.sub(r"[^a-z0-9-]", "", model_id.split(".")[-1].split(":")[0].lower()) or "model"
    old = json.load(open(f"{OUT}/results.json", encoding="utf-8")) if only and os.path.exists(f"{OUT}/results.json") else {}
    results = old.get("results", {})                   # --only 이면 이전 전략 결과는 그대로 두고 합침
    for name, cfg in CONFIGS.items():
        if only and not name.startswith(only):
            continue
        print(f"\n===== {name}: {cfg['desc']}")
        collection = f"exp_{name.split('_')[0]}"
        files = doc_files("data", exclude=() if cfg["rules_doc"] else (RULES_DOC,))
        docs, chunks = build_collection(files, collection, cfg["chunk"], cfg["overlap"], cfg["ocr"], cfg["md_headers"],
                                        cfg["ocr_model"])
        search = {**cfg["search"], "collection": collection}
        short = name.split("_")[0]                     # S3 경로에는 한글을 쓸 수 없음 → rag-v1 처럼 영문만
        rows, lines = [], []
        for q in questions:
            t0 = time.time()
            query = (rewrite_query(q["question"], search.get("rewrite_v", 1))               # 0) 질문 바꾸기
                     if search["rewrite"] else q["question"])
            found = [d for d, _ in search_rules(query, search)]                           # 1) 검색
            context = "\n\n".join(d.page_content for d in found)                          # 2) 증강
            answer = clean_text(model.invoke([("system", RAG_PROMPT), ("human",
                     f"<context>\n{context}\n</context>\n\n질문: {q['question']}")]).text)  # 3) 생성
            hit = any(has_kw(d.page_content, q["answer_keyword"]) for d in found)
            rows.append({"question": q["question"], "hit": hit, "answer_ok": has_kw(answer, q["answer_keyword"]),
                         "chunks": len(found), "seconds": round(time.time() - t0, 2), "query": query,
                         "sources": sorted({d.metadata.get("source", "") for d in found}), "answer": answer})
            print(f"  [{'O' if hit else 'X'}{'O' if rows[-1]['answer_ok'] else 'X'}] {q['question']} → {answer[:50]}")
            lines.append(json.dumps({"conversationTurns": [{
                "prompt": {"content": [{"text": q["question"]}]},
                "referenceResponses": [{"content": [{"text": q["reference"]}]}],
                "output": {"text": answer, "modelIdentifier": MODEL_TAG, "knowledgeBaseIdentifier": f"rag-{short}",
                           "retrievedPassages": {"retrievalResults": [
                               {"name": f"{d.metadata.get('source')}-p{d.metadata.get('page', 1)}",
                                "content": {"text": d.page_content}} for d in found]
                           # Bedrock 평가는 조각이 1개 이상 필요 → 임계값으로 다 걸러진 경우 '없음' 표시 조각
                           or [{"name": "no-result", "content": {"text": "(검색된 문서 없음)"}}]}}}]},
                          ensure_ascii=False))
        n = len(rows)
        results[name] = {"desc": cfg["desc"], "docs": len(docs), "chunks": len(chunks),
                         "avg_chunk_chars": round(sum(len(c.page_content) for c in chunks) / max(len(chunks), 1)),
                         "hit_rate": f"{sum(r['hit'] for r in rows)}/{n}",
                         "answer_rate": f"{sum(r['answer_ok'] for r in rows)}/{n}",
                         "avg_seconds": round(sum(r["seconds"] for r in rows) / n, 2), "rows": rows}
        open(f"{OUT}/rag-{short}.jsonl", "w", encoding="utf-8").write("\n".join(lines))
        if bucket:
            import boto3
            boto3.client("s3", region_name=os.environ["AWS_REGION"]).put_object(
                Bucket=bucket, Key=f"input/rag-{short}.jsonl", Body="\n".join(lines).encode("utf-8"))
            print(f"  → s3://{bucket}/input/rag-{short}.jsonl")
    json.dump({"model": model_id, "results": results}, open(f"{OUT}/results.json", "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    write_report()


def bedrock_scores(bucket):
    """s3://버킷/output/ 의 Bedrock 평가 결과를 전략별 평균으로 (작업 이름에 v1/v2/v3 를 넣어 두세요)."""
    import boto3
    s3 = boto3.client("s3", region_name=os.environ["AWS_REGION"])
    keys = [o["Key"] for o in s3.list_objects_v2(Bucket=bucket, Prefix="output/").get("Contents", [])
            if o["Key"].endswith("_output.jsonl")]
    scores = {}
    for key in keys:
        job = key.split("/")[1]
        name = next((c for c in CONFIGS if c.split("_")[0] in job.lower()), job)
        for line in s3.get_object(Bucket=bucket, Key=key)["Body"].read().decode("utf-8").splitlines():
            if line.strip():
                for r in json.loads(line)["conversationTurns"][0]["results"]:
                    if r.get("result") is not None:
                        scores.setdefault(name, {}).setdefault(r["metricName"].replace("Builtin.", ""), []).append(r["result"])
    return {n: {m: round(sum(v) / len(v), 2) for m, v in ms.items()} for n, ms in scores.items()}


def write_report(bucket=None):
    data = json.load(open(f"{OUT}/results.json", encoding="utf-8"))
    res, bed = data["results"], (bedrock_scores(bucket) if bucket else {})
    metrics = sorted({m for v in bed.values() for m in v})
    head = "| 전략 | 설명 | 문서 단위 | 조각 수 | 평균 조각 길이 | 검색 적중 | 답 키워드 | 평균 시간(초) |" + \
           "".join(f" {m} |" for m in metrics)
    sep = "|" + "---|" * (8 + len(metrics))
    body = [f"| {n} | {r['desc']} | {r['docs']} | {r['chunks']} | {r['avg_chunk_chars']}자 | {r['hit_rate']} | "
            f"{r['answer_rate']} | {r['avg_seconds']} |" + "".join(f" {bed.get(n, {}).get(m, '-')} |" for m in metrics)
            for n, r in res.items()]
    detail = []
    for n, r in res.items():
        detail.append(f"\n### {n}\n| 질문 | 검색 | 답 | 찾은 문서 |\n|---|---|---|---|")
        detail += [f"| {x['question']} | {'O' if x['hit'] else 'X'} | {'O' if x['answer_ok'] else 'X'} | "
                   f"{', '.join(x['sources'])[:60]} |" for x in r["rows"]]
    from agent import COMMON_RULES, REWRITE_V1, REWRITE_V2, SYSTEM
    md = f"""# 바로버림 RAG·청킹 전략 비교

- 모델: `{data['model']}` · 질문 {len(next(iter(res.values()))['rows'])}개 (eval_questions.csv)
- 검색 적중: 찾은 조각에 정답 키워드가 있는 질문 수 (step06 검색 비교 채점과 같은 방식)
- 답 키워드: 생성한 답에 정답 키워드가 있는 질문 수
- Bedrock 지표: step06과 같은 Bedrock RAG 평가 작업 점수 (작업을 돌린 뒤 `experiment.py report --bucket` 으로 채움)

## 결과
{head}
{sep}
{chr(10).join(body)}

## 사용한 프롬프트 (일부)
**RAG 답 생성 (system)**
> {RAG_PROMPT}

**질문 재작성 v1 (v4, Nova Lite)** — 장소("한양대")가 지워지는 문제
> {REWRITE_V1}

**질문 재작성 v2 (v5, Nova Lite)** — 장소·상태를 남기도록 수정
> {REWRITE_V2}

**OCR v1 프롬프트 (v2, Nova Lite)** — 형식을 강요해 없는 내용을 지어내고 같은 말을 반복함
> {OCR_PROMPT_V1}

**OCR v2 프롬프트 (v3·v4, Sonnet 4.6)** — 보이는 글자만 그대로, 추측 금지, 반복 금지 + 코드로 반복 제거
> {OCR_PROMPT}

**에이전트 SYSTEM (앞부분)**
> {SYSTEM.splitlines()[0]} … {COMMON_RULES.splitlines()[1]}

## 질문별 결과
{chr(10).join(detail)}
"""
    open(f"{OUT}/results.md", "w", encoding="utf-8").write(md)
    print(f"\n→ {OUT}/results.md\n")
    print(head + "\n" + sep + "\n" + "\n".join(body))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=["run", "report"])
    ap.add_argument("--bucket")
    ap.add_argument("--only", help="이 전략만 다시 돌리기 (예: v5)")
    args = ap.parse_args()
    run(args.bucket, args.only) if args.what == "run" else write_report(args.bucket)
