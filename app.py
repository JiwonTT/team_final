"""바로버림 — 쓰레기 배출 안내 챗봇 (한 화면, step01~07과 별개의 앱).

- 처음에는 배출 방법을 답하는 챗봇.
- '📍 내 위치 사용'을 누르면 브라우저가 위치 권한을 묻고, 가까운 쓰레기통·재활용정거장을 지도로도 알려 준다.
- 위치를 받지 못하면 한양대학교를 기본 위치로 쓰고, 지도를 눌러 바꿀 수 있다.
"""
import html
import os
import uuid

import folium
import streamlit as st
from branca.element import Element, MacroElement
from jinja2 import Template
from dotenv import load_dotenv
from streamlit_folium import st_folium
from streamlit_js_eval import get_geolocation

from agent import KINDS, build_graph, run_turn

load_dotenv()
st.set_page_config(page_title="바로버림", page_icon="♻️", layout="centered", initial_sidebar_state="collapsed")

HANYANG = {"lat": 37.5572, "lon": 127.0449, "acc": None, "src": "default"}   # 기본 위치: 한양대학교
EXAMPLES = [("페트병", "페트병 어디다 버려?"), ("테이크아웃 컵", "테이크아웃 컵 어떻게 버려?")]

ss = st.session_state
for key, val in {"thread_id": str(uuid.uuid4()), "turns": [], "use_loc": False, "geo_n": 0,
                 "geo_applied": None, "loc": None, "pending": None, "last_click": None}.items():
    ss.setdefault(key, val)


@st.cache_resource
def get_graph():
    return build_graph(os.environ["AGENT_MODEL_ID"])


# ---------- 디자인: 흰 바탕 · 파랑 포인트 · 깔끔한 카드 ----------
st.markdown("""
<style>
@import url('https://cdn.jsdelivr.net/gh/orioncactus/pretendard@v1.3.9/dist/web/static/pretendard.min.css');
html, body, .stApp, .stMarkdown, p, li, input, textarea, button, label, div {
  font-family: 'Pretendard', -apple-system, 'Apple SD Gothic Neo', sans-serif !important; }
.stApp { background: #ffffff; }
[data-testid="stSidebar"], [data-testid="stSidebarCollapsedControl"], #MainMenu, footer,
[data-testid="stToolbar"], [data-testid="stDecoration"] { display: none !important; }
header[data-testid="stHeader"] { background: transparent; height: 0; }
.block-container { padding-top: 1.4rem; padding-bottom: 1rem; max-width: 560px; }
.stElementContainer:has(iframe[title^="streamlit_js_eval"]) { position: absolute; height: 0; overflow: hidden; margin: 0; }

.top { display: flex; justify-content: space-between; align-items: center; margin-bottom: 1rem; }
.brand { color: #2f5fd6; font-size: 1.9rem; font-weight: 800; letter-spacing: -0.04em; }
.region { border: 1px solid #e3e7ef; border-radius: 999px; padding: 6px 14px; font-size: .9rem; color: #222; }
.region::before { content: "●"; color: #2f5fd6; margin-right: 6px; font-size: .8rem; }
.title { font-size: 1.45rem; font-weight: 800; color: #111827; letter-spacing: -0.03em; margin: 0 0 .8rem; }

.loc { border: 1.5px dashed #cfd7e6; background: #f7f9fd; border-radius: 16px; padding: 10px 14px;
  color: #4b5563; font-size: .9rem; margin-bottom: .4rem; }
/* 지도는 위에 고정 */
.stElementContainer:has(iframe[title="streamlit_folium.st_folium"]) { position: sticky; top: 0; z-index: 20; background: #fff; }
.places { font-size: .86rem; color: #374151; margin-top: .4rem; line-height: 1.7; }
.places .no { display: inline-block; width: 20px; height: 20px; border-radius: 50%; color: #fff; text-align: center;
  line-height: 20px; font-size: .75rem; font-weight: 700; margin-right: 6px; }
.places .d { color: #6b7280; }
.loc b { color: #2f5fd6; }
.label { color: #6b7280; font-size: .85rem; margin: .5rem 0 .3rem; }
.legend { font-size: .82rem; color: #6b7280; margin-top: .3rem; }
.privacy { font-size: .76rem; color: #9ca3af; margin-top: .2rem; }

.stButton > button { border-radius: 14px; border: 1px solid #e5e7eb; background: #fff; color: #2f5fd6;
  font-weight: 600; padding: .55rem 1rem; box-shadow: none; }
.stButton > button:hover { border-color: #2f5fd6; color: #2f5fd6; background: #f7f9fd; }
.stButton > button[kind="primary"] { background: #2f5fd6; border-color: #2f5fd6; color: #fff; border-radius: 999px; }
.stButton > button[kind="primary"]:hover { background: #2752bd; color: #fff; }

[data-testid="stChatMessage"] { background: transparent; padding: .2rem 0; }
[data-testid="stChatMessage"]:has([data-testid="stChatMessageAvatarCustom"]) [data-testid="stChatMessageContent"] {
  background: #f4f7fe; border-radius: 16px; padding: .7rem .95rem; }
[data-testid="stChatInput"] > div { border-radius: 16px !important; border: 1px solid #d6dcea !important; }
iframe[title="streamlit_folium.st_folium"] { border-radius: 18px; border: 1px solid #e5e7eb; }
[data-testid="stVerticalBlockBorderWrapper"]:has(> div > [data-testid="stVerticalBlock"] [data-testid="stChatMessage"]) { border: none; }
</style>
<div class="top"><div class="brand">바로버림</div><div class="region">서울특별시 성동구</div></div>
<div class="title">무엇을 버리시나요?</div>
""", unsafe_allow_html=True)


# ---------- 위치 (F1): 버튼을 눌렀을 때만 ----------
geo = None
if ss.use_loc:
    key = f"geo_{ss.geo_n}"
    geo = get_geolocation(component_key=key)   # 질문할 때마다 key를 바꿔 새로 받음
    if isinstance(geo, dict) and ss.geo_applied != key:
        ss.geo_applied = key
        if ss.loc and ss.loc["src"] == "click":
            pass                                # 지도에서 고른 위치를 유지
        elif "coords" in geo:
            c = geo["coords"]
            ss.loc = {"lat": c["latitude"], "lon": c["longitude"], "acc": c.get("accuracy"), "src": "gps"}
        else:                                   # 권한 거부·실패 → 한양대학교
            ss.loc = dict(HANYANG)


def location_box():
    if not ss.use_loc:
        st.markdown("<div class='loc'>위치를 허용하면 <b>가까운 쓰레기통·재활용정거장</b>을 지도로 알려 드려요.</div>",
                    unsafe_allow_html=True)
        if st.button("📍 내 위치 사용", type="primary", use_container_width=True):
            ss.use_loc, ss.geo_n = True, ss.geo_n + 1
            st.rerun()
        return
    loc = ss.loc
    if loc is None:
        msg = "위치를 확인하는 중… 브라우저 창에서 <b>허용</b>을 눌러 주세요."
    elif loc["src"] == "gps":
        msg = f"📍 <b>현재 위치</b> 사용 중 (오차 약 {round(loc['acc'] or 0)}m)"
    elif loc["src"] == "click":
        msg = "📍 <b>지도에서 고른 위치</b> 사용 중"
    else:
        msg = "📍 위치를 받지 못해 <b>한양대학교</b>를 기준으로 찾아요. 지도를 눌러 바꿀 수 있어요."
    st.markdown(f"<div class='loc'>{msg}</div>", unsafe_allow_html=True)
    c1, c2 = st.columns(2)
    if loc and loc["src"] == "click" and c1.button("현재 위치로 다시", use_container_width=True):
        ss.loc, ss.geo_n = None, ss.geo_n + 1
        st.rerun()
    if c2.button("위치 끄기", use_container_width=True):
        ss.use_loc, ss.loc, ss.last_click = False, None, None
        st.rerun()


VECTOR_MAP_JS = """
(function () {
  var map = {{ this._parent.get_name() }};
  function load(src) { return new Promise(function (ok, no) { var s = document.createElement('script');
    s.src = src; s.onload = ok; s.onerror = no; document.head.appendChild(s); }); }
  var css = document.createElement('link'); css.rel = 'stylesheet';
  css.href = 'https://unpkg.com/maplibre-gl@5.24.1/dist/maplibre-gl.css'; document.head.appendChild(css);
  load('https://unpkg.com/maplibre-gl@5.24.1/dist/maplibre-gl.js')
    .then(function () { return load('https://unpkg.com/@maplibre/maplibre-gl-leaflet@0.1.4/leaflet-maplibre-gl.js'); })
    .then(function () {
      var gl = L.maplibreGL({ style: 'https://tiles.openfreemap.org/styles/positron',
        localIdeographFontFamily: "'Apple SD Gothic Neo','Noto Sans KR','Malgun Gothic',sans-serif",
        attribution: '&copy; OpenFreeMap &copy; OpenMapTiles &copy; OpenStreetMap' }).addTo(map);
      var mm = gl.getMaplibreMap();
      mm.on('load', function () {
        mm.getStyle().layers.forEach(function (l) {
          if (l.type === 'symbol') {               // 글자는 한국어 이름으로
            var tf = mm.getLayoutProperty(l.id, 'text-field');
            if (tf && JSON.stringify(tf).indexOf('name') >= 0)
              mm.setLayoutProperty(l.id, 'text-field', ['coalesce', ['get', 'name:ko'], ['get', 'name']]);
          }
          if (/water/.test(l.id) && l.type === 'fill') mm.setPaintProperty(l.id, 'fill-color', '#dbe7fb');
          if (/park|landcover_wood|landuse_park/.test(l.id) && l.type === 'fill') mm.setPaintProperty(l.id, 'fill-color', '#e7f2ea');
        });
        map.eachLayer(function (x) { if (x instanceof L.TileLayer) map.removeLayer(x); });   // 예비 지도 끄기
      });
    })
    .catch(function () {});                         // 실패하면 회색 예비 지도 그대로
})();
"""


class VectorStyle(MacroElement):
    """지도에 깔끔한 벡터 바탕(OpenFreeMap Positron, 한국어 글자)을 얹는다. 실패하면 회색 예비 지도."""
    _template = Template("{% macro script(this, kwargs) %}" + VECTOR_MAP_JS + "{% endmacro %}")


def pin(color, label):
    """물방울 모양 번호 핀"""
    return folium.DivIcon(icon_size=(30, 40), icon_anchor=(15, 39), html=(
        f"<div style='position:relative;width:30px;height:40px;filter:drop-shadow(0 2px 3px rgba(0,0,0,.3))'>"
        f"<svg width='30' height='40' viewBox='0 0 30 40'><path d='M15 39C15 39 28 25.5 28 15A13 13 0 0 0 2 15"
        f"C2 25.5 15 39 15 39Z' fill='{color}' stroke='#fff' stroke-width='2'/></svg>"
        f"<span style='position:absolute;top:7px;left:0;width:30px;text-align:center;color:#fff;"
        f"font:700 13px -apple-system,sans-serif'>{label}</span></div>"))


def draw_map(loc, places, key):
    loc = loc or HANYANG
    center = (loc["lat"], loc["lon"])
    m = folium.Map(location=center, zoom_start=16 if loc["src"] == "gps" else 15, control_scale=False,
                   zoom_control=False, attribution_control=True)
    m.get_root().header.add_child(Element(
        "<style>.leaflet-tile-pane{filter:grayscale(1) brightness(1.06) contrast(.9);}"
        ".leaflet-container{background:#f2f4f7;font-family:-apple-system,sans-serif;}"
        ".me{width:16px;height:16px;border-radius:50%;background:#2f5fd6;border:3px solid #fff;"
        "box-shadow:0 0 0 0 rgba(47,95,214,.5);animation:pulse 2s infinite;}"
        "@keyframes pulse{0%{box-shadow:0 0 0 0 rgba(47,95,214,.45)}70%{box-shadow:0 0 0 14px rgba(47,95,214,0)}"
        "100%{box-shadow:0 0 0 0 rgba(47,95,214,0)}}"
        ".leaflet-popup-content-wrapper{border-radius:12px}</style>"))
    m.add_child(VectorStyle())
    if loc.get("acc"):
        folium.Circle(center, radius=loc["acc"], color="#2f5fd6", weight=1, fill=True, fill_opacity=0.06).add_to(m)
    folium.Marker(center, icon=folium.DivIcon(icon_size=(22, 22), icon_anchor=(11, 11), html="<div class='me'></div>"),
                  tooltip="기준 위치").add_to(m)
    points = [center]
    for p in places:
        name = html.escape(p["name"] or "")
        where = html.escape(p.get("detail") or p.get("address") or "")
        link = f"https://map.kakao.com/link/to/{p['name']},{p['lat']},{p['lon']}"
        popup = (f"<div style='font-family:-apple-system,sans-serif;font-size:13px;line-height:1.5'>"
                 f"<b>{p['label']} {name}</b><br>{where}<br>직선거리 약 {p['distance_m']:,}m<br>"
                 f"<span style='color:#888'>{html.escape(p['kind'])} · 기준일 {p.get('as_of') or '미상'}</span><br>"
                 f"<a href='{html.escape(link)}' target='_blank'>길찾기</a></div>")
        folium.Marker((p["lat"], p["lon"]), icon=pin(p["color"], p["no"]), tooltip=f"{p['label']} {name}",
                      popup=folium.Popup(popup, max_width=260)).add_to(m)
        points.append((p["lat"], p["lon"]))
    if len(points) > 1:
        m.fit_bounds(points, padding=(36, 36))
    return st_folium(m, height=260, use_container_width=True, returned_objects=["last_clicked"], key=key)


def place_list(places):
    """도구가 찾은 장소를 답 아래에 그대로 (지도 번호와 같음)"""
    rows = "".join(
        f"<div><span class='no' style='background:{p['color']}'>{p['no']}</span>{html.escape(p['name'] or '')}"
        f" <span class='d'>· {html.escape(p['kind'])} · 약 {p['distance_m']:,}m</span></div>" for p in places)
    st.markdown(f"<div class='places'>{rows}</div>", unsafe_allow_html=True)


def ask(q):
    ss.pending, ss.geo_n = q, ss.geo_n + 1
    st.rerun()


location_box()

# 질문 실행: 위치를 켰으면 새 위치를 받은 뒤에 실행
if ss.pending:
    ready = (not ss.use_loc) or geo is not None or (ss.loc and ss.loc["src"] == "click")
    if not ready:
        st.caption("위치를 받는 중이에요…")
        if st.button("기본 위치(한양대학교)로 묻기"):
            ss.loc, ready = dict(HANYANG), True
    if ready:
        loc = ss.loc if ss.use_loc else None
        with st.spinner("찾는 중…"):
            try:
                res = run_turn(get_graph(), ss.pending,
                               lat=loc["lat"] if loc else None, lon=loc["lon"] if loc else None,
                               accuracy=loc.get("acc") if loc else None,
                               thread_id=ss.thread_id, location_allowed=ss.use_loc)
            except Exception as e:
                res = {"question": ss.pending, "places": [], "steps": [],
                       "answer": f"잠시 문제가 생겼어요. 다시 물어봐 주세요. ({type(e).__name__})"}
        ss.turns.append(res)
        ss.pending = None
        st.rerun()                              # 위치 안내 문구까지 새 상태로 다시 그림

# 지도 (위치를 켠 경우): 위에 고정. 가장 최근 답의 장소, 없으면 기준 위치만
if ss.use_loc:
    places = ss.turns[-1]["places"] if ss.turns else []
    loc = ss.loc or HANYANG
    out = draw_map(ss.loc, places, key=f"map_{len(ss.turns)}_{loc['lat']:.5f}_{loc['lon']:.5f}")
    clicked = (out or {}).get("last_clicked")
    if clicked:
        pt = (round(clicked["lat"], 6), round(clicked["lng"], 6))
        if pt != ss.last_click:
            ss.last_click = pt
            ss.loc = {"lat": pt[0], "lon": pt[1], "acc": None, "src": "click"}
            st.rerun()

# 대화: 앱처럼 이 상자 안에서만 스크롤
with st.container(height=330 if ss.use_loc else 430, border=False, autoscroll=True):
    if not ss.turns:
        st.caption("버릴 물건을 말해 주세요. 예: 아메리카노 다 마신 컵")
    for t in ss.turns:
        with st.chat_message("user", avatar="🙂"):
            st.write(t["question"])
        with st.chat_message("assistant", avatar="♻️"):
            st.markdown(t["answer"])
            if t.get("places"):
                place_list(t["places"])
if ss.use_loc:
    st.markdown("<div class='privacy'>위치는 가까운 배출 장소를 찾는 데만 쓰며 저장하지 않아요.</div>",
                unsafe_allow_html=True)

# 입력: 예시 버튼을 채팅창 바로 위에
with st.container():
    st.markdown("<div class='label'>이렇게 물어봐도 돼요</div>", unsafe_allow_html=True)
    cols = st.columns(len(EXAMPLES) + (1 if ss.turns else 0))
    for col, (label, q) in zip(cols, EXAMPLES):
        if col.button(label, use_container_width=True):
            ask(q)
    if ss.turns and cols[-1].button("새 대화", use_container_width=True):
        ss.thread_id, ss.turns = str(uuid.uuid4()), []
        st.rerun()
    q = st.chat_input("예: 다 쓴 건전지 어디다 버려?")
    if q and q.strip():
        ask(q.strip())
