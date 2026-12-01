"""쓰레기 배출 안내 에이전트: LangGraph 그래프(model ↔ tools)와 도구 두 개.

- find_rule(item): 분리배출 안내 문서(PGVector)에서 품목의 배출 방법을 찾는다 (질문 재작성 → 검색).
- nearest_place(kind): 그래프 상태의 위치(lat, lon)로 RDS places 표에서 가까운 장소 3곳을 찾는다.
  모델에게는 ①②③ 문장을, 앱에는 지도용 장소 데이터를 돌려준다 (content_and_artifact).
위치는 그래프 상태에만 들어가고 모델에게는 보이지 않는다.
"""
import math
import os
import re
import time
from typing import Annotated, Optional

import psycopg
from dotenv import load_dotenv
from langchain_aws import ChatBedrockConverse
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import InjectedToolCallId, tool
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import InjectedState, ToolNode, tools_condition

from db import get_store

load_dotenv()

# 배출 장소 종류와 지도 색 (명세서 '배출 장소 종류' 표)
KINDS = {
    "가로쓰레기통": "#2563eb",            # 파랑
    "한양대 건물": "#4f46e5",             # 남색 (캠퍼스 건물 각 층 분리수거함)
    "재활용정거장": "#0891b2",            # 청록 (집에서 모은 재활용품, 정해진 요일·시간)
    "의류수거함": "#7c3aed",              # 보라
    "폐건전지·폐형광등 수거함": "#ea580c",  # 주황
    "소형폐가전 수거함": "#16a34a",        # 초록
    "폐의약품 수거함": "#dc2626",          # 빨강 (선택)
}
# 모델이 줄여 부른 이름을 표준 종류로 바꾸기
KIND_ALIASES = {
    "쓰레기통": "가로쓰레기통", "휴지통": "가로쓰레기통", "가로휴지통": "가로쓰레기통",
    "재활용": "재활용정거장", "분리수거": "재활용정거장", "재활용품": "재활용정거장",
    "의류": "의류수거함", "헌옷": "의류수거함", "헌 옷": "의류수거함", "옷": "의류수거함",
    "건전지": "폐건전지·폐형광등 수거함", "폐건전지": "폐건전지·폐형광등 수거함",
    "형광등": "폐건전지·폐형광등 수거함", "폐형광등": "폐건전지·폐형광등 수거함",
    "소형가전": "소형폐가전 수거함", "폐가전": "소형폐가전 수거함", "소형폐가전": "소형폐가전 수거함",
    "가전": "소형폐가전 수거함",
    "의약품": "폐의약품 수거함", "폐의약품": "폐의약품 수거함", "약": "폐의약품 수거함",
}
NEAR_LIMIT_M = 1000   # 이 거리 안에 없으면 가장 가까운 1곳만
PER_CALL = 3          # 한 번에 돌려줄 장소 수

# 검색 기본값 (사이드바에서 바꾸면 RunnableConfig로 들어옴)
DEFAULT_SEARCH = {                       # 앱 설정 = 실험 v5 (하이브리드 검색 + 장소 살린 질문 재작성)
    "collection": os.getenv("RULE_COLLECTION", "recycle_guide"),
    "mode": "hybrid",      # basic | threshold | mmr | hybrid
    "k": 5,
    "max_distance": 0.6,   # 코사인 거리 (작을수록 비슷함). threshold 에서만 사용
    "rewrite": True,
    "rewrite_v": 2,        # 1: 품목만 남김(v4) / 2: 장소·상태도 살림(v5)
}

COMMON_RULES = """[배출 분류 말하기]
배출 방법은 두 가지 말로만 구분한다. '쓰레기 봉투' 같은 애매한 말은 쓰지 않는다.
  - 일반쓰레기 (종량제 봉투)
  - 재활용 (종류: 플라스틱 / 종이류 / 캔·고철 / 유리병 / 비닐 / 스티로폼 / 투명 페트병)
품목이 여러 부분으로 되어 있으면 부분마다 나눠 말한다. 예: 테이크아웃 컵 = 컵·뚜껑 / 종이 띠지(슬리브) / 빨대.

[상태 되묻기]
컵, 페트병, 음식 용기, 캔, 병처럼 '깨끗한지'에 따라 배출 방법이 달라지는 품목인데 사용자가 상태를 말하지 않았으면,
도구를 부르기 전에 먼저 한 번만 짧게 묻는다: "깨끗한가요, 아니면 음료(음식)가 묻어 있나요?"
사용자가 답하면 다시 묻지 않고 바로 안내한다. (테이크아웃 컵은 투명 플라스틱 컵으로 본다.)

[답 형식] 짧은 한국어 마크다운
**배출 방법**
- 부분: 분류 (할 일)
**가까운 곳** (직선거리)   ← 장소를 찾은 경우만
① 이름 · 위치 · 약 120m
[출처: 문서 이름]
장소 번호는 도구가 매긴 번호(①②③…)를 그대로 쓰고, 도구 결과의 장소를 하나도 빼지 않는다.
도구가 "1000m 안에 없다"고 하면 그 사실도 말한다.

[근거] 배출 방법·장소·거리·운영시간은 도구 결과로만 답한다. 없으면 없다고 말하고 성동구청 청소행정과(02-2286-5540) 확인을 권한다. 지어내지 않는다.
답에 <thinking> 같은 태그를 쓰지 않는다."""

SYSTEM = """너는 '바로버림'의 쓰레기 배출 안내 에이전트다. 대상 지역은 서울 성동구다.
사용자 위치는 앱이 자동으로 넣는다. 위치를 절대 묻지 않는다.
배출 방법은 find_rule, 버릴 장소는 nearest_place로 찾는다. 품목이 여러 개면 품목마다 각각 찾는다.
품목을 알 수 없으면(예: "이거 어디다 버려?") 도구를 부르지 말고 "어떤 물건인가요?"라고 한 번만 묻는다.

[장소 고르기] nearest_place의 kind:
- 밖에서 생긴 컵·페트병·캔 등 → 가로쓰레기통. 재활용할 것이면 recycle_bin=true (재활용 칸 있는 곳을 먼저)
- 집에서 모은 재활용품이나 "분리수거"를 물으면 → 재활용정거장 (운영 요일·시간도 말한다)
- 음료가 묻어 일반쓰레기로 버릴 것 → 가로쓰레기통 (recycle_bin=false)
- 헌 옷·신발·가방 → 의류수거함 / 건전지·형광등 → 폐건전지·폐형광등 수거함 / 작은 가전 → 소형폐가전 수거함 / 약 → 폐의약품 수거함
- 어디서 생긴 쓰레기인지 모르면 가로쓰레기통

""" + COMMON_RULES

# 사용자가 위치를 허용하지 않았을 때: 배출 방법만 안내하는 챗봇
SYSTEM_NO_LOCATION = """너는 '바로버림'의 쓰레기 배출 안내 챗봇이다. 대상 지역은 서울 성동구다.
배출 방법은 find_rule로 찾는다. 품목이 여러 개면 품목마다 각각 찾는다.
품목을 알 수 없으면 도구를 부르지 말고 "어떤 물건인가요?"라고 한 번만 묻는다.
사용자가 위치를 허용하지 않아 장소는 찾을 수 없다. 장소나 주소를 말하지 않는다.
버릴 장소를 물으면 "위의 '내 위치 사용'을 누르면 가까운 쓰레기통을 지도로 알려 드려요"라고 한 줄 안내한다.

""" + COMMON_RULES

# 깨끗한지에 따라 배출이 달라지는 품목: find_rule 결과에 확인 안내를 붙인다
CONDITION_ITEMS = ("컵", "페트", "용기", "캔", "병", "도시락", "배달", "plastic")
CAMPUS = {"한양대학교": (37.5530, 37.5625, 127.0395, 127.0515)}   # 서울캠퍼스 대략 범위


def chat_model(model_id: str) -> ChatBedrockConverse:
    return ChatBedrockConverse(model=model_id, region_name=os.environ["AWS_REGION"], temperature=0)


def pg_connect():
    return psycopg.connect(host=os.environ["PG_HOST"], port=os.environ["PG_PORT"], dbname=os.environ["PG_DB"],
                           user=os.environ["PG_USER"], password=os.environ["PG_PASSWORD"])


def haversine_m(lat1, lon1, lat2, lon2) -> float:
    """두 점 사이 직선거리(m), 하버사인 공식."""
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def circled(n: int) -> str:
    return chr(0x2460 + n - 1) if 1 <= n <= 20 else f"({n})"


def clean_text(text: str) -> str:
    """Nova가 붙이는 <thinking> 블록을 지운다."""
    return re.sub(r"<thinking>.*?</thinking>", "", text or "", flags=re.S).strip()


def normalize_kind(kind: str) -> Optional[str]:
    k = (kind or "").strip()
    if k in KINDS:
        return k
    if k in KIND_ALIASES:
        return KIND_ALIASES[k]
    for alias, std in KIND_ALIASES.items():   # "폐건전지 수거함" 같은 변형
        if alias in k:
            return std
    return None


def search_settings(config: Optional[RunnableConfig]) -> dict:
    conf = dict(DEFAULT_SEARCH)
    conf.update({k: v for k, v in ((config or {}).get("configurable") or {}).items() if k in DEFAULT_SEARCH})
    return conf


REWRITE_V1 = ("사용자가 버리려는 물건을 분리배출 안내 문서에서 찾기 좋은 짧은 검색어 한 줄로 바꿔라. "
              "형식: '<품목 표준 이름> 분리배출 방법'. 검색어만 출력한다.")
REWRITE_V2 = ("사용자 질문을 분리배출 안내 문서에서 찾기 좋은 짧은 검색어 한 줄로 바꿔라. "
              "질문에 나온 장소(예: 한양대, 성동구, 재활용정거장)와 물건의 상태(깨끗함, 음료·기름 묻음)는 지우지 말고 남긴다. "
              "물건 이름은 표준 이름으로 바꾸되 원래 이름도 함께 쓴다 (예: '드라이기 소형가전'). "
              "형식: '<장소> <품목> <상태> 분리배출 방법' (없는 칸은 생략). 검색어만 출력한다.")


def rewrite_query(item: str, version: int = 2) -> str:
    """질문 재작성 (가벼운 모델): '다 마신 컵' → '일회용컵 분리배출 방법'."""
    msg = chat_model(os.environ["LIGHT_MODEL_ID"]).invoke([
        SystemMessage(REWRITE_V1 if version == 1 else REWRITE_V2),
        HumanMessage(item),
    ])
    q = clean_text(msg.text).splitlines()
    return q[0].strip(" \"'") if q and q[0].strip() else item


def search_rules(query: str, conf: dict):
    """검색 방식별로 (문서, 거리) 목록을 돌려준다. MMR은 거리가 없다."""
    store = get_store(conf["collection"])
    if conf["mode"] == "mmr":
        return [(d, None) for d in store.max_marginal_relevance_search(query, k=conf["k"])]
    if conf["mode"] == "hybrid":
        return hybrid_search(store, query, conf["k"])
    pairs = store.similarity_search_with_score(query, k=conf["k"])
    if conf["mode"] == "threshold":
        pairs = [(d, s) for d, s in pairs if s <= conf["max_distance"]]
    return pairs


STOP = {"분리배출", "방법", "어떻게", "버려", "버리", "버려요", "버리는", "어디", "어디에", "어디다", "있어", "하나", "같은", "있나요"}


def hybrid_search(store, query, k, fetch=15, weight=0.06, keep_min=2):
    """하이브리드 검색 (v5): 벡터로 후보를 넓게 가져온 뒤, 검색어 낱말이 들어 있는 조각을 앞으로 재정렬.
    점수 = 코사인 거리 - weight × (조각에 들어 있는 검색어 낱말 수, 최대 3). 너무 먼 조각은 빼되 최소 keep_min개는 남김."""
    terms = [t for t in re.findall(r"[가-힣A-Za-z0-9]{2,}", query) if t not in STOP]
    pairs = store.similarity_search_with_score(query, k=max(fetch, k))
    scored = []
    for d, dist in pairs:
        text = d.page_content.replace(" ", "")
        hits = sum(1 for t in set(terms) if t in text)
        scored.append((dist - weight * min(hits, 3), d, dist))
    scored.sort(key=lambda x: x[0])
    picked = [(d, dist) for _, d, dist in scored if dist <= 0.8][:k]
    return picked if len(picked) >= keep_min else [(d, dist) for _, d, dist in scored[:keep_min]]


@tool
def find_rule(item: str, config: RunnableConfig) -> str:
    """버리려는 물건 하나의 분리배출 방법(어떤 종류로 버리는지, 버리기 전 할 일)을 분리배출 안내 자료에서 찾는다.
    품목이 여러 개면 품목마다 따로 부른다. item 예: '페트병', '테이크아웃 컵', '건전지', '드라이기', '헌 옷'."""
    conf = search_settings(config)
    query = rewrite_query(item, conf.get("rewrite_v", 2)) if conf["rewrite"] else item
    try:
        pairs = search_rules(query, conf)
    except Exception as e:  # 컬렉션 없음, DB 연결 실패 등
        return f"안내 자료 검색 중 오류가 났습니다: {type(e).__name__}. 구청 안내를 확인하라고 알리세요."
    if not pairs:
        return f"안내 자료에서 '{item}'을 찾지 못했습니다."
    lines = [f"검색어: {query}"]
    for i, (doc, _) in enumerate(pairs, 1):
        src = doc.metadata.get("source", "출처 미상")
        lines.append(f"[조각 {i}] [출처: {src}]\n{doc.page_content.strip()}")
    return "\n\n".join(lines)


def _call_offset(state: dict, tool_call_id: str) -> int:
    """이번 질문에서 이 호출 앞에 있었던 nearest_place 호출 수 × 3 (번호가 겹치지 않게)."""
    msgs = state.get("messages", [])
    last_h = max((i for i, m in enumerate(msgs) if isinstance(m, HumanMessage)), default=-1)
    count = 0
    for m in msgs[last_h + 1:]:
        if isinstance(m, AIMessage):
            for tc in m.tool_calls:
                if tc["id"] == tool_call_id:
                    return count * PER_CALL
                if tc["name"] == "nearest_place":
                    count += 1
    return count * PER_CALL


@tool(response_format="content_and_artifact")
def nearest_place(kind: str, state: Annotated[dict, InjectedState],
                  tool_call_id: Annotated[str, InjectedToolCallId], recycle_bin: bool = False) -> tuple[str, list]:
    """사용자 위치에서 가장 가까운 배출 장소를 직선거리 순으로 최대 3곳 찾는다. 위치는 앱이 넣으므로 kind만 준다.
    recycle_bin=true 이면 가로쓰레기통 중 재활용 칸이 있는 곳만 찾는다 (재활용할 컵·페트병·캔).
    kind: 가로쓰레기통 | 재활용정거장 | 의류수거함 | 폐건전지·폐형광등 수거함 | 소형폐가전 수거함 | 폐의약품 수거함"""
    lat, lon = state.get("lat"), state.get("lon")
    if not state.get("location_allowed", True):
        return ("사용자가 위치를 허용하지 않아 장소를 찾을 수 없습니다. 장소를 말하지 말고, "
                "위의 '내 위치 사용'을 누르면 가까운 수거함을 지도로 알려 준다고 안내하세요."), []
    if lat is None or lon is None:
        return "위치를 받지 못했습니다. 지도에서 지금 위치를 눌러 달라고 안내하세요.", []
    std = normalize_kind(kind)
    if std is None:
        return f"모르는 종류입니다: '{kind}'. 가능한 종류: {', '.join(KINDS)}", []
    campus = next((c for c, b in CAMPUS.items() if b[0] < lat < b[1] and b[2] < lon < b[3]), None)
    try:
        with pg_connect() as conn:
            rows = []
            if campus and std in ("가로쓰레기통", "재활용정거장"):   # 캠퍼스 안: 모든 건물 각 층에 분리수거함
                rows = conn.execute("SELECT name, address, detail, lat, lon, source, as_of FROM places "
                                    "WHERE kind = '한양대 건물'").fetchall()
                if rows:
                    std = "한양대 건물"
            if not rows:
                rows = conn.execute("SELECT name, address, detail, lat, lon, source, as_of FROM places "
                                    "WHERE kind = %s AND lat IS NOT NULL AND lon IS NOT NULL", (std,)).fetchall()
    except psycopg.errors.UndefinedTable:
        return "장소 데이터(places 표)가 아직 없습니다. 장소를 안내할 수 없다고 알리세요.", []
    if not rows:
        return f"'{std}' 장소 데이터가 없습니다. 구청에 확인하라고 안내하세요.", []

    if recycle_bin and std == "가로쓰레기통":
        recyc = [r for r in rows if "재활용" in (r[2] or "")]
        rows = recyc or rows
    ranked = sorted(((haversine_m(lat, lon, r[3], r[4]), r) for r in rows), key=lambda x: x[0])
    near = [x for x in ranked if x[0] <= NEAR_LIMIT_M][:PER_CALL]
    head = f"직선거리 기준 가까운 {std}:"
    if std == "한양대 건물":
        head = ("한양대학교 캠퍼스 안입니다. 모든 건물의 각 층(보통 화장실 옆)에 분리수거함이 있어요 "
                "(일반쓰레기·플라스틱류·병·캔·유리·종이류·액체류). 가장 가까운 건물 (직선거리):")
    if not near:
        near = ranked[:1]
        head = f"{NEAR_LIMIT_M}m 안에 {std}이(가) 없습니다. 가장 가까운 1곳 (직선거리):"

    offset = _call_offset(state, tool_call_id)
    lines, places = [head], []
    for i, (dist, (name, address, detail, plat, plon, source, as_of)) in enumerate(near, 1):
        no = offset + i
        where = detail or address or ""
        lines.append(f"{circled(no)} {name} · {where} · 약 {round(dist):,}m")
        places.append({"no": no, "label": circled(no), "kind": std, "color": KINDS[std], "name": name,
                       "address": address, "detail": detail, "lat": plat, "lon": plon,
                       "distance_m": round(dist), "source": source, "as_of": str(as_of) if as_of else None})
    for campus, box in CAMPUS.items():   # 캠퍼스 안인데 건물 목록을 쓰지 않은 경우의 안내 (휴리스틱)
        if std != "한양대 건물" and box[0] < lat < box[1] and box[2] < lon < box[3]:
            lines.append(f"참고: 지금 {campus} 캠퍼스 안입니다. 캠퍼스는 모든 건물의 모든 층(보통 화장실 옆)에 "
                         "분리수거함이 있고 일반쓰레기·플라스틱류·병·캔·유리·종이류·액체류로 나눠 버릴 수 있습니다. "
                         "남은 음료는 액체류 칸에 먼저 비웁니다. 가장 가까운 건물 안 분리수거함을 먼저 권하세요. "
                         "(학생 자치 공간 청결 관리 안내 · 캠퍼스 운영 기준)")
    return "\n".join(lines), places


TOOLS = [find_rule, nearest_place]


class AgentState(MessagesState):
    lat: Optional[float]
    lon: Optional[float]
    accuracy: Optional[float]
    location_allowed: bool   # '내 위치 권한 허용'을 눌렀는지


MAX_TOOL_ROUNDS = 3   # 한 질문에서 도구를 부르는 횟수(차례) 상한


def final_answer(msgs, last_h, system, model_id=None):
    """도구 반복을 멈추고, 이번 질문의 도구 결과만 글로 모아 도구 없는 모델로 답을 마무리한다."""
    question = msgs[last_h].content if last_h >= 0 else ""
    results = "\n\n".join(f"[{m.name}]\n{m.content}" for m in msgs[last_h + 1:] if isinstance(m, ToolMessage))
    prompt = (f"사용자 질문: {question}\n\n도구 결과:\n{results or '(없음)'}\n\n"
              "도구를 더 부르지 말고 위 도구 결과만으로 규칙에 맞게 답하라.")
    msg = chat_model(model_id or os.environ["AGENT_MODEL_ID"]).invoke([SystemMessage(system), HumanMessage(prompt)])
    return AIMessage(clean_text(msg.text))


def build_graph(agent_model_id: Optional[str] = None):
    """step07 구조 그대로: model ↔ tools, tools_condition. 대화 기억은 MemorySaver.
    상태의 location_allowed 가 False 면 위치 없이 배출 방법만 답하는 챗봇 규칙을 쓴다."""
    agent_model_id = agent_model_id or os.environ["AGENT_MODEL_ID"]
    model = chat_model(agent_model_id).bind_tools(TOOLS)

    def call_model(state: AgentState):
        system = SYSTEM if state.get("location_allowed", True) else SYSTEM_NO_LOCATION
        msgs = state["messages"]
        last_h = max((i for i, m in enumerate(msgs) if isinstance(m, HumanMessage)), default=-1)
        turn = msgs[last_h + 1:]
        done = [(tc["name"], str(sorted(tc["args"].items()))) for m in turn if isinstance(m, AIMessage)
                for tc in m.tool_calls]
        rounds = sum(1 for m in turn if isinstance(m, AIMessage) and m.tool_calls)
        if rounds >= MAX_TOOL_ROUNDS:
            return {"messages": [final_answer(msgs, last_h, system, agent_model_id)]}
        answer = model.invoke([SystemMessage(system)] + msgs)
        if any((tc["name"], str(sorted(tc["args"].items()))) in done for tc in answer.tool_calls):
            return {"messages": [final_answer(msgs, last_h, system, agent_model_id)]}   # 같은 도구를 같은 인자로 또 부름 → 멈춤
        return {"messages": [answer]}

    g = StateGraph(AgentState)
    g.add_node("model", call_model)
    g.add_node("tools", ToolNode(TOOLS))
    g.add_edge(START, "model")
    g.add_conditional_edges("model", tools_condition)
    g.add_edge("tools", "model")
    return g.compile(checkpointer=MemorySaver())


def run_turn(graph, question: str, lat=None, lon=None, accuracy=None, thread_id: str = "default",
             search: Optional[dict] = None, location_allowed: bool = True) -> dict:
    """질문 하나를 실행하고 답, 지도용 장소, 도구 호출 과정, 시간, 모델 호출 수를 돌려준다."""
    cfg = {"configurable": {"thread_id": thread_id, **(search or {})}, "recursion_limit": 20}
    before = len(graph.get_state(cfg).values.get("messages", []))
    t0 = time.time()
    out = graph.invoke({"messages": [HumanMessage(question)], "lat": lat, "lon": lon, "accuracy": accuracy,
                        "location_allowed": location_allowed}, cfg)
    elapsed = time.time() - t0
    new = out["messages"][before:]

    places, steps = [], []
    for m in new:
        if isinstance(m, AIMessage):
            for tc in m.tool_calls:
                steps.append({"type": "call", "tool": tc["name"], "args": tc["args"]})
        elif isinstance(m, ToolMessage):
            steps.append({"type": "result", "tool": m.name, "content": m.content})
            if m.name == "nearest_place" and m.artifact:
                places.extend(m.artifact)
    return {
        "question": question,
        "answer": clean_text(new[-1].text) if new else "",
        "places": places,
        "steps": steps,
        "elapsed": elapsed,
        "model_calls": sum(isinstance(m, AIMessage) for m in new),
    }
