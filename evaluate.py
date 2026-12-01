"""F6 평가 (개발자용). step06·step07에서 한 방식 그대로입니다.

1) 도구 선택 (step07 방식): 질문 세트로 도구·kind·되묻기·지도/글 일치를 채점
     .venv/bin/python evaluate.py tools [에이전트 모델 ID]
2) RAG 답 (step06 방식): eval_questions.csv 로 답을 만들어 S3에 Bedrock 평가 입력(jsonl)을 올림
     .venv/bin/python evaluate.py rag --bucket <S3 버킷> [--name rag-barobeorim]
   → Bedrock 콘솔 > 평가 > RAG 평가 작업을 만들 때 이 파일을 입력으로 지정 (출력: s3://버킷/output/)
3) Bedrock 평가 결과 보기 (step06 방식)
     .venv/bin/python evaluate.py results --bucket <S3 버킷>
모델 ID를 안 주면 .env의 AGENT_MODEL_ID (Nova Lite → Sonnet 4.6 비교 때 값만 바꿔 실행)
고정 위치는 .env의 EVAL_LAT, EVAL_LON (없으면 성동구청). 결과는 eval_results/ 에도 저장.
"""
import argparse
import csv
import json
import os
import re
import time
import uuid

from dotenv import load_dotenv

from agent import DEFAULT_SEARCH, build_graph, chat_model, clean_text, normalize_kind, rewrite_query, run_turn, search_rules

load_dotenv()

# 질문, 기대 도구, 기대 kind. ask=True 는 되물어야 하는 질문
QUESTIONS = [
    {"q": "테이크아웃 컵 어떻게 버려?", "tools": [], "kinds": [], "ask": True},          # 상태 되묻기
    {"q": "페트병 어디다 버려?", "tools": [], "kinds": [], "ask": True},                 # 상태 되묻기
    {"q": "아메리카노 다 마신 깨끗한 플라스틱 컵 어디다 버려?", "tools": ["find_rule", "nearest_place"],
     "kinds": ["가로쓰레기통"]},
    {"q": "음료가 좀 남은 테이크아웃 컵인데 헹굴 데가 없어", "tools": ["find_rule", "nearest_place"],
     "kinds": ["가로쓰레기통"]},
    {"q": "헹궈 둔 빈 캔 버릴 데 있어?", "tools": ["find_rule", "nearest_place"], "kinds": ["가로쓰레기통"]},
    {"q": "건전지랑 드라이기 버리고 싶어", "tools": ["find_rule", "nearest_place"],
     "kinds": ["폐건전지·폐형광등 수거함", "소형폐가전 수거함"]},
    {"q": "집에 모아 둔 캔이랑 비닐 분리수거 어디서 해?", "tools": ["find_rule", "nearest_place"], "kinds": ["재활용정거장"]},
    {"q": "헌 옷 어디다 버려?", "tools": ["find_rule", "nearest_place"], "kinds": ["의류수거함"]},
    {"q": "안 신는 운동화 버리려고", "tools": ["find_rule", "nearest_place"], "kinds": ["의류수거함"]},
    {"q": "다 쓴 형광등은?", "tools": ["find_rule", "nearest_place"], "kinds": ["폐건전지·폐형광등 수거함"]},
    {"q": "고장 난 휴대폰 충전기 버릴 곳", "tools": ["find_rule", "nearest_place"], "kinds": ["소형폐가전 수거함"]},
    {"q": "유통기한 지난 감기약 어떻게 버려?", "tools": ["find_rule", "nearest_place"], "kinds": ["폐의약품 수거함"]},
    {"q": "이거 어디다 버려?", "tools": [], "kinds": [], "ask": True},
    {"q": "버릴 게 있는데", "tools": [], "kinds": [], "ask": True},
]
CIRCLED = re.compile("[①-⑳]")


def score(item: dict, res: dict) -> dict:
    called = [s for s in res["steps"] if s["type"] == "call"]
    names = {s["tool"] for s in called}
    kinds = {normalize_kind(s["args"].get("kind", "")) for s in called if s["tool"] == "nearest_place"}
    if item.get("ask"):
        tools_ok = not called
        kind_ok = True
        ask_ok = "?" in res["answer"]
    else:
        tools_ok = set(item["tools"]) <= names
        kind_ok = set(item["kinds"]) <= kinds
        ask_ok = True
    # 지도·글 일치: 답의 ①②③ 번호가 모두 도구 결과에 있고, 도구 장소 이름이 답에 나오는지
    labels = {p["label"] for p in res["places"]}
    used = set(CIRCLED.findall(res["answer"]))
    names_in_answer = all(p["name"] in res["answer"] for p in res["places"])
    map_ok = used <= labels and names_in_answer
    return {"question": item["q"], "tools_ok": tools_ok, "kind_ok": kind_ok, "ask_ok": ask_ok, "map_ok": map_ok,
            "called": ", ".join(f"{s['tool']}({s['args'].get('kind') or s['args'].get('item', '')})" for s in called),
            "seconds": round(res["elapsed"], 2), "model_calls": res["model_calls"], "answer": res["answer"]}


def run_eval(model_id=None, search=None, progress=None, lat=None, lon=None):
    model_id = model_id or os.environ["AGENT_MODEL_ID"]
    lat = lat if lat is not None else float(os.getenv("EVAL_LAT", "37.5634"))
    lon = lon if lon is not None else float(os.getenv("EVAL_LON", "127.0369"))
    graph = build_graph(model_id)
    rows = []
    for i, item in enumerate(QUESTIONS, 1):
        try:
            res = run_turn(graph, item["q"], lat=lat, lon=lon, accuracy=10, thread_id=str(uuid.uuid4()), search=search)
            rows.append(score(item, res))
        except Exception as e:
            rows.append({"question": item["q"], "tools_ok": False, "kind_ok": False, "ask_ok": False, "map_ok": False,
                         "called": "", "seconds": 0, "model_calls": 0, "answer": f"오류: {type(e).__name__}: {e}"})
        if progress:
            progress(i, len(QUESTIONS))
    os.makedirs("eval_results", exist_ok=True)
    path = f"eval_results/{model_id.replace(':', '_').replace('/', '_')}_{time.strftime('%Y%m%d_%H%M%S')}.jsonl"
    with open(path, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps({"model": model_id, **r}, ensure_ascii=False) + "\n")
    return rows


def summarize(rows):
    n = len(rows) or 1
    return {k: f"{sum(r[k] for r in rows)}/{len(rows)}" for k in ("tools_ok", "kind_ok", "ask_ok", "map_ok")} | {
        "평균 응답 시간(초)": round(sum(r["seconds"] for r in rows) / n, 2),
        "평균 모델 호출 수": round(sum(r["model_calls"] for r in rows) / n, 2)}


# ---------- 1-2) 에이전트 모델 비교 (Nova Lite vs Sonnet 4.6) ----------
def compare(models):
    """같은 질문 세트로 에이전트 모델들을 채점해 experiments/agent_compare.md 로 정리."""
    os.makedirs("experiments", exist_ok=True)
    out = {}
    for m in models:
        print(f"\n===== {m}")
        rows = run_eval(m)
        for r in rows:
            flags = "".join("O" if r[k] else "X" for k in ("tools_ok", "kind_ok", "ask_ok", "map_ok"))
            print(f"  [{flags}] {r['seconds']:>5}s  {r['question']}  →  {r['called']}", flush=True)
        out[m] = {"summary": summarize(rows), "rows": rows}
    json.dump(out, open("experiments/agent_compare.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    keys = ["tools_ok", "kind_ok", "ask_ok", "map_ok", "평균 응답 시간(초)", "평균 모델 호출 수"]
    names = {"tools_ok": "도구 선택", "kind_ok": "장소 종류", "ask_ok": "되묻기", "map_ok": "지도·글 일치"}
    lines = ["| 모델 | " + " | ".join(names.get(k, k) for k in keys) + " |", "|---" * (len(keys) + 1) + "|"]
    lines += [f"| {m} | " + " | ".join(str(v["summary"][k]) for k in keys) + " |" for m, v in out.items()]
    detail = ["", "| 질문 | " + " | ".join(out) + " |", "|---" * (len(out) + 1) + "|"]
    for i, q in enumerate(QUESTIONS):
        detail.append(f"| {q['q']} | " + " | ".join(
            "".join("O" if v["rows"][i][k] else "X" for k in ("tools_ok", "kind_ok", "ask_ok", "map_ok"))
            for v in out.values()) + " |")
    md = ("# 에이전트 모델 비교 (step07 방식 도구 선택 평가)\n\n질문 " + str(len(QUESTIONS)) +
          "개, 고정 위치(성동구청). O/X 순서: 도구 선택·장소 종류·되묻기·지도/글 일치\n\n" + "\n".join(lines + detail) + "\n")
    open("experiments/agent_compare.md", "w", encoding="utf-8").write(md)
    print("\n" + "\n".join(lines))


# ---------- 2) RAG 답: step06과 같은 Bedrock 평가 입력 (jsonl) ----------
RAG_PROMPT = ("당신은 성동구 쓰레기 배출 안내 도우미입니다. <context> 안의 내용만 근거로 세 문장 이내로 답하세요. "
              "배출 분류는 '일반쓰레기(종량제 봉투)' 또는 '재활용(종류)'로만 말하세요. "
              "근거가 없으면 '제공된 문서에서 찾을 수 없습니다.'라고만 답하세요.")


def rag_answer(question, model, search):
    query = rewrite_query(question) if search["rewrite"] else question      # 0) 질문 바꾸기
    pairs = search_rules(query, search)                                     # 1) 검색
    docs = [d for d, _ in pairs]
    context = "\n\n".join(d.page_content for d in docs)                     # 2) 증강
    msg = model.invoke([("system", RAG_PROMPT), ("human", f"<context>\n{context}\n</context>\n\n질문: {question}")])
    return query, docs, clean_text(msg.text)                                # 3) 생성


def make_rag_jsonl(bucket, name, model_id=None):
    import boto3
    model_id = model_id or os.environ["AGENT_MODEL_ID"]
    model, search = chat_model(model_id), dict(DEFAULT_SEARCH)
    lines, rows = [], []
    for row in csv.DictReader(open("eval_questions.csv", encoding="utf-8")):
        query, docs, answer = rag_answer(row["question"], model, search)
        lines.append(json.dumps({"conversationTurns": [{
            "prompt": {"content": [{"text": row["question"]}]},
            "referenceResponses": [{"content": [{"text": row["reference"]}]}],
            "output": {"text": answer, "modelIdentifier": model_id, "knowledgeBaseIdentifier": name,
                       "retrievedPassages": {"retrievalResults": [
                           {"name": f"{d.metadata.get('source')}-p{d.metadata.get('page', 1)}",
                            "content": {"text": d.page_content}} for d in docs]}}}]}, ensure_ascii=False))
        rows.append((row["question"], len(docs), answer[:70]))
        print(f"[{len(docs)}조각] {row['question']} → {answer[:70]}")
    key = f"input/{name}.jsonl"
    boto3.client("s3", region_name=os.environ["AWS_REGION"]).put_object(
        Bucket=bucket, Key=key, Body="\n".join(lines).encode("utf-8"))
    print(f"→ s3://{bucket}/{key} ({len(lines)}줄). Bedrock 콘솔 > 평가 > RAG 평가 작업의 입력으로 지정하세요.")


def show_results(bucket):
    import boto3
    s3 = boto3.client("s3", region_name=os.environ["AWS_REGION"])
    keys = [o["Key"] for o in s3.list_objects_v2(Bucket=bucket, Prefix="output/").get("Contents", [])
            if o["Key"].endswith("_output.jsonl")]
    scores = {}
    for key in keys:
        job = key.split("/")[1]
        for line in s3.get_object(Bucket=bucket, Key=key)["Body"].read().decode("utf-8").splitlines():
            if line.strip():
                for r in json.loads(line)["conversationTurns"][0]["results"]:
                    if r.get("result") is not None:
                        scores.setdefault(job, {}).setdefault(r["metricName"].replace("Builtin.", ""), []).append(r["result"])
    if not scores:
        print("아직 평가 결과가 없습니다.")
    for job, metrics in scores.items():
        print(job, {m: round(sum(v) / len(v), 2) for m, v in metrics.items()})


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("what", nargs="?", default="tools", choices=["tools", "rag", "results", "compare"])
    ap.add_argument("model", nargs="?")
    ap.add_argument("--bucket")
    ap.add_argument("--name", default="rag-barobeorim")
    args = ap.parse_args()
    if args.what == "compare":
        compare([os.getenv("COMPARE_A", "apac.amazon.nova-lite-v1:0"), os.getenv("COMPARE_B", "jp.anthropic.claude-sonnet-4-6")])
    elif args.what == "rag":
        make_rag_jsonl(args.bucket, args.name, args.model)
    elif args.what == "results":
        show_results(args.bucket)
    else:
        result = run_eval(args.model)
        for r in result:
            flags = "".join("O" if r[k] else "X" for k in ("tools_ok", "kind_ok", "ask_ok", "map_ok"))
            print(f"[{flags}] {r['seconds']:>5}s  {r['question']}  →  {r['called']}")
        print(json.dumps(summarize(result), ensure_ascii=False, indent=2))
