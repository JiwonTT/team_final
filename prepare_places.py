"""data/raw 의 공공데이터를 places 표준 CSV(data/places_<구>.csv)로 정리합니다. EC2에서 실행.

- 가로쓰레기통: 서울시 가로쓰레기통 설치정보 xlsx 에서 대상 구만. 같은 위치의 일반/재활용 행은 하나로 합침.
  좌표가 없어서 주소 → 좌표 변환(지오코딩)을 합니다. 앞에서부터 차례로 시도:
    · Amazon Location Service (AWS geo-places Geocode, EC2 권한으로 호출. GEO_REGION 기본 us-east-1)
    · .env 에 KAKAO_REST_KEY 가 있으면 카카오 로컬 API
    · OpenStreetMap Nominatim (무료, 1초에 1건)
  결과는 ~/clean_where_cache/geocode.json 에 저장해 두고 다음부터는 다시 묻지 않습니다.
- 재활용정거장: 성동구 재활용정거장 현황 csv (위도·경도 포함, 운영시간을 세부위치에 표시).

사용:  .venv/bin/python prepare_places.py --district 성동구
"""
import argparse
import csv
import glob
import io
import json
import os
import re
import time
import urllib.parse
import urllib.request

from dotenv import load_dotenv

load_dotenv()
RAW = "data/raw"
CACHE = os.path.expanduser("~/clean_where_cache/geocode.json")
# 서울 대략 범위 (지오코딩 결과 검증용)
SEOUL = (37.40, 37.72, 126.76, 127.20)
AREA_TYPES = {"administrative", "suburb", "quarter", "neighbourhood", "city", "borough", "city_district",
              "county", "state", "postcode", "road", "residential", "tertiary", "secondary", "primary"}


def read_table(path):
    if path.lower().endswith(".xlsx"):
        import openpyxl
        ws = openpyxl.load_workbook(path, read_only=True, data_only=True).active
        rows = [["" if v is None else str(v).strip() for v in r] for r in ws.iter_rows(values_only=True)]
        head = next(i for i, r in enumerate(rows) if "연번" in r or sum(bool(c) for c in r) >= 5)
        return [dict(zip(rows[head], r)) for r in rows[head + 1:] if any(r)]
    raw = open(path, "rb").read()
    for enc in ("utf-8-sig", "cp949"):
        try:
            return list(csv.DictReader(io.StringIO(raw.decode(enc))))
        except UnicodeDecodeError:
            pass
    raise SystemExit(f"인코딩을 알 수 없습니다: {path}")


def in_bounds(lat, lon, box):
    return box[0] < lat < box[1] and box[2] < lon < box[3]


DISTRICT_BOX = {"성동구": (37.528, 37.582, 127.008, 127.082)}
AWS_OK_TYPES = {"PointAddress", "InterpolatedAddress", "PointOfInterest", "Intersection"}


class Geocoder:
    def __init__(self, district="성동구"):
        self.key = os.getenv("KAKAO_REST_KEY")
        os.makedirs(os.path.dirname(CACHE), exist_ok=True)
        self.cache = json.load(open(CACHE, encoding="utf-8")) if os.path.exists(CACHE) else {}
        self.box = DISTRICT_BOX.get(district, SEOUL)
        self.engines = ["aws"] + (["kakao"] if self.key else []) + ["nominatim"]
        self.engine = "+".join(self.engines)
        self.aws = None
        self.aws_disabled = None
        self.stats = {}

    def _aws(self, q):
        if self.aws_disabled:
            raise RuntimeError(self.aws_disabled)   # 캐시하지 않고 다음 엔진으로
        if self.aws is None:
            import boto3
            self.aws = boto3.client("geo-places", region_name=os.getenv("GEO_REGION", "us-east-1"))
        try:
            res = self.aws.geocode(QueryText=q, MaxResults=1, Language="ko", IntendedUse="Storage",
                                   BiasPosition=[127.0369, 37.5634], Filter={"IncludeCountries": ["KOR"]})
        except Exception as e:
            code = getattr(e, "response", {}).get("Error", {}).get("Code", type(e).__name__)
            if code in ("AccessDeniedException", "UnrecognizedClientException", "ValidationException"):
                self.aws_disabled = f"{code}: {e}"
                print(f"  ※ AWS 지오코딩을 쓸 수 없습니다 ({code}). EC2 역할에 geo-places:Geocode 권한이 필요합니다.")
            raise
        items = res.get("ResultItems", [])
        if self.stats.get("_aws_debug", 0) < 3:       # 처음 3건은 AWS 응답을 그대로 보여 줌 (한국 주소 지원 확인용)
            self.stats["_aws_debug"] = self.stats.get("_aws_debug", 0) + 1
            first = items[0] if items else {}
            print(f"  [AWS 응답] '{q}' → {first.get('PlaceType')} {first.get('Title')} {first.get('Position')}")
        if items and items[0].get("PlaceType") in AWS_OK_TYPES:
            lon, lat = items[0]["Position"]
            return lat, lon
        return None

    def save(self):
        json.dump(self.cache, open(CACHE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    def _get(self, url, headers):
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read().decode("utf-8"))

    def _kakao(self, q):
        base = "https://dapi.kakao.com/v2/local/search/"
        h = {"Authorization": f"KakaoAK {self.key}"}
        for kind in ("address", "keyword"):
            docs = self._get(f"{base}{kind}.json?query={urllib.parse.quote(q)}", h).get("documents", [])
            if docs:
                return float(docs[0]["y"]), float(docs[0]["x"])
        return None

    def _nominatim(self, q):
        time.sleep(1.1)  # 사용 정책: 1초에 1건
        url = ("https://nominatim.openstreetmap.org/search?format=jsonv2&limit=1&countrycodes=kr&q="
               + urllib.parse.quote(q))
        res = self._get(url, {"User-Agent": "CleanAndWhere/1.0 (student project; places geocoding)"})
        if res and res[0].get("type") not in AREA_TYPES and res[0].get("addresstype") not in AREA_TYPES:
            return float(res[0]["lat"]), float(res[0]["lon"])
        return None

    def lookup(self, queries):
        """정확한 엔진부터: 엔진마다 여러 검색어를 시도하고, 구 범위 안의 좌표만 인정."""
        for engine in self.engines:
            fn = {"aws": self._aws, "kakao": self._kakao, "nominatim": self._nominatim}[engine]
            for q in queries:
                k = f"{engine}:{q}"
                if k not in self.cache:
                    try:
                        self.cache[k] = fn(q)
                    except Exception as e:
                        if engine != "aws" or not self.stats.get("_aws_err"):
                            print(f"  지오코딩 오류 [{engine}] ({q}): {type(e).__name__}: {str(e)[:160]}")
                            if engine == "aws":
                                self.stats["_aws_err"] = 1
                        continue          # 오류는 캐시하지 않음 (권한을 고친 뒤 다시 시도)
                hit = self.cache[k]
                if hit and in_bounds(hit[0], hit[1], self.box):
                    self.stats[engine] = self.stats.get(engine, 0) + 1
                    return hit, q
        return None, None


class BusStops:
    """서울시 버스정류소 위치정보: 정류소 번호(ARS)와 이름으로 좌표 찾기"""
    def __init__(self, box):
        path = next(iter(sorted(f for f in glob.glob(f"{RAW}/*버스정류소*위치정보*.xlsx") if "컬럼" not in f)), None)
        self.by_ars, self.names = {}, []
        if not path:
            print("버스정류소 위치정보 없음")
            return
        import openpyxl
        ws = openpyxl.load_workbook(path, read_only=True, data_only=True).active
        for row in ws.iter_rows(min_row=2, values_only=True):
            _, ars, name, x, y = row[:5]
            try:
                lat, lon = float(y), float(x)
            except (TypeError, ValueError):
                continue
            self.by_ars[str(ars).zfill(5)] = (lat, lon, name)
            if in_bounds(lat, lon, box):
                self.names.append((str(name), lat, lon))
        print(f"버스정류소 {len(self.by_ars)}곳 (대상 구 안 {len(self.names)}곳)")

    def ars(self, text):
        """'(04-112)' 같은 정류소 번호"""
        for a, b in re.findall(r"(\d{2})-(\d{3})", text or ""):
            hit = self.by_ars.get(a + b)
            if hit:
                return hit[:2], f"정류소 {a}-{b} {hit[2]}"
        return None, None

    def name(self, landmark):
        """'마장역 4번출구' → '마장역' 정류소, '옥수파출소 앞' → '옥수파출소' 정류소 (근사)"""
        land = re.sub(r"\(.*?\)", "", landmark or "").strip()
        station = re.match(r"(\S+역)", land)
        keys = [station.group(1)] if station else []
        keys.append(clean_landmark(land).replace(" ", ""))
        for key in keys:
            if len(key) < 3:
                continue
            for name, lat, lon in self.names:
                n = name.replace(" ", "")
                if n == key or n.startswith(key) or (len(n) >= 4 and n in key):
                    return (lat, lon), f"정류소 '{name}' 근처"
        return None, None


def clean_landmark(text):
    """'한양대역 1번 출구 앞' → '한양대역 1번 출구'"""
    return re.sub(r"\s*(앞|옆|뒤|건너편|맞은편|인근|부근)$", "", text or "").strip()


def street_bins(district, geo, bus):
    path = next(iter(glob.glob(f"{RAW}/*가로쓰레기통*설치정보*.xlsx")), None)
    if not path:
        print("가로쓰레기통 xlsx 없음")
        return []
    rows = [r for r in read_table(path) if r.get("자치구명") == district]
    as_of = re.search(r"(\d{4})(\d{2})", os.path.basename(path))
    as_of = f"{as_of.group(1)}-{as_of.group(2)}-01" if as_of else None
    merged = {}
    for r in rows:  # 같은 위치의 일반/재활용 행 합치기
        key = (r["설치위치"], r["세부 위치"])
        m = merged.setdefault(key, {"types": set(), "place_type": r.get("설치 장소 유형", "")})
        m["types"].add(r.get("수거 쓰레기 종류", "").replace("쓰레기", ""))
    out, miss = [], []
    print(f"가로쓰레기통 {district}: {len(rows)}행 → 위치 {len(merged)}곳, 지오코딩({geo.engine})…")
    for i, ((addr, detail), m) in enumerate(merged.items(), 1):
        land = clean_landmark(detail)
        queries = [f"서울특별시 {district} {addr}", f"{addr}, {district}, 서울"]
        if land:
            queries.append(f"{land} {district}" if geo.key else f"{land}, {district}, 서울")
        hit, used = bus.ars(f"{detail} {addr}")              # 1) 정류소 번호 → 그 정류소 좌표 (정확)
        how = "버스정류소 번호"
        if hit:
            geo.stats["bus_ars"] = geo.stats.get("bus_ars", 0) + 1
        else:
            hit, used = geo.lookup(queries)                   # 2) 주소 → 좌표 (AWS / 무료 지오코더)
            how = "주소"
        if not hit:
            hit, used = bus.name(detail)                      # 3) 역·건물 이름 → 같은 이름 정류소 (근사)
            how = "근처 정류소(근사)"
            if hit:
                geo.stats["bus_name"] = geo.stats.get("bus_name", 0) + 1
        if i % 20 == 0:
            geo.save()
            print(f"  {i}/{len(merged)}")
        if not hit:
            miss.append(f"{addr} ({detail})")
            continue
        kinds = "+".join(sorted(t for t in m["types"] if t))
        out.append({"kind": "가로쓰레기통", "name": detail or addr, "address": f"서울특별시 {district} {addr}",
                    "detail": f"{detail} · " + ("일반+재활용 칸 (재활용 칸 있음)" if "재활용" in kinds else "일반쓰레기 칸")
                              + (" · 위치는 근처 정류소 기준 근사" if how.endswith("(근사)") else ""),
                    "lat": round(hit[0], 7), "lon": round(hit[1], 7),
                    "source": "서울시 가로쓰레기통 설치정보", "as_of": as_of})
    geo.save()
    found = {k: v for k, v in geo.stats.items() if not k.startswith("_")}
    print(f"  좌표 찾음 {len(out)}곳 (엔진별 {found}), 못 찾음 {len(miss)}곳")
    for x in miss[:15]:
        print("   - 못 찾음:", x)
    return out


# 한양대학교 캠퍼스 지도의 건물 (운동장·공원·정문·한양여대·초등학교는 제외). 모든 건물 각 층에 분리수거함.
HANYANG_BUILDINGS = {
    101: "역사관", 102: "본관", 105: "한양플라자", 107: "학생회관", 108: "국제관", 109: "박물관",
    201: "재성토목관", 202: "건축관", 203: "과학기술관", 204: "신소재공학관", 206: "공업센터 본관", 207: "공업센터 별관",
    208: "퓨전테크센터", 210: "정몽구 미래자동차연구센터", 211: "제2공학관", 212: "제1공학관", 213: "구자겸기계관",
    304: "산학기술관", 305: "IT/BT관", 306: "올림픽체육관",
    401: "생활과학대학", 402: "제1음악관", 403: "제2음악관", 405: "백남음악관", 406: "학군단", 407: "제1법학관",
    408: "제2법학관", 409: "제3법학관", 410: "경제금융대학",
    501: "백남학술정보관", 504: "사회과학관", 505: "사범대학 본관", 506: "사범대학 별관", 507: "자연과학대학", 508: "인문관",
    604: "제1의학관", 605: "제2의학관", 606: "의과대학 본관", 607: "동문회관", 609: "병원서관", 610: "한양대학교병원",
    611: "권역응급의료센터", 614: "병원동관", 617: "간호미래교육관", 618: "의대계단강의동", 619: "의생명융합연구센터",
    701: "한양종합기술연구원", 702: "한양사이버대학교 1관", 703: "한양사이버대학교 2관", 705: "융합교육관", 706: "경영관",
    801: "제1학생생활관", 802: "제3학생생활관", 803: "제5학생생활관", 804: "제2학생생활관", 805: "개나리관",
    806: "한누리관", 807: "게스트하우스", 809: "제6학생생활관", 810: "제7학생생활관",
}
CAMPUS_BOX = (37.5530, 37.5625, 127.0395, 127.0515)
BIN_DETAIL = "각 층 화장실 옆 분리수거함 · 일반쓰레기·플라스틱류·병·캔·유리·종이류·액체류"


def campus_buildings(geo):
    """건물 이름을 캠퍼스 범위 안에서만 좌표로 찾는다 (OpenStreetMap, 범위 제한 검색)."""
    out, miss = [], []
    vb = f"{CAMPUS_BOX[2]},{CAMPUS_BOX[1]},{CAMPUS_BOX[3]},{CAMPUS_BOX[0]}"   # 서,북,동,남
    for no, name in HANYANG_BUILDINGS.items():
        hit = None
        for q in (name, f"한양대학교 {name}", name.replace(" ", "")):
            k = f"campus:{q}"
            if k not in geo.cache:
                try:
                    time.sleep(1.1)
                    url = ("https://nominatim.openstreetmap.org/search?format=jsonv2&limit=1&bounded=1&viewbox="
                           + vb + "&q=" + urllib.parse.quote(q))
                    res = geo._get(url, {"User-Agent": "CleanAndWhere/1.0 (student project; campus buildings)"})
                    geo.cache[k] = (float(res[0]["lat"]), float(res[0]["lon"])) if res else None
                except Exception as e:
                    print(f"  건물 좌표 오류 ({q}): {type(e).__name__}")
                    continue
            if geo.cache[k] and in_bounds(*geo.cache[k], CAMPUS_BOX):
                hit = geo.cache[k]
                break
        if hit:
            out.append({"kind": "한양대 건물", "name": f"{no} {name}", "address": "한양대학교 서울캠퍼스",
                        "detail": f"{no} {name} · {BIN_DETAIL}", "lat": round(hit[0], 7), "lon": round(hit[1], 7),
                        "source": "한양대학교 캠퍼스 지도 · 학생 자치 공간 청결 관리 안내", "as_of": "2026-11-26"})
        else:
            miss.append(f"{no} {name}")
    geo.save()
    print(f"한양대 건물 {len(HANYANG_BUILDINGS)}곳 → 좌표 찾음 {len(out)}곳, 못 찾음 {len(miss)}곳")
    if miss:
        print("   - 못 찾음:", ", ".join(miss))
    return out


def recycle_stations(district):
    path = next(iter(glob.glob(f"{RAW}/*{district}*재활용정거장*.csv")), None)
    if not path:
        print("재활용정거장 csv 없음")
        return []
    as_of = re.search(r"(\d{4})(\d{2})(\d{2})", os.path.basename(path))
    as_of = "-".join(as_of.groups()) if as_of else None
    out = []
    for r in read_table(path):
        try:
            lat, lon = float(r["위도"]), float(r["경도"])
        except (KeyError, ValueError):
            continue
        out.append({"kind": "재활용정거장", "name": f"{r['동명']} 재활용정거장", "address": r["주소"],
                    "detail": f"{r['주소']} · 운영 {r['운영시간']}", "lat": lat, "lon": lon,
                    "source": f"{district} 재활용정거장 현황 (문의 {r.get('행정번호', '')})", "as_of": as_of})
    print(f"재활용정거장 {district}: {len(out)}곳")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--district", default="성동구")
    args = ap.parse_args()
    geo = Geocoder(args.district)
    bus = BusStops(geo.box)
    rows = street_bins(args.district, geo, bus) + recycle_stations(args.district) + campus_buildings(geo)
    dst = f"data/places_{args.district}.csv"
    with open(dst, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["kind", "name", "address", "detail", "lat", "lon", "source", "as_of"])
        w.writeheader()
        w.writerows(rows)
    print(f"→ {dst} ({len(rows)}행)")


if __name__ == "__main__":
    main()
