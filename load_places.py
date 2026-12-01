"""공공데이터 CSV·XLSX를 정리해 RDS places 표에 넣습니다 (F3, 지도용 장소).

사용 예:
  .venv/bin/python load_places.py --init                      # places 표만 만들기
  .venv/bin/python load_places.py data/가로휴지통.csv --kind 가로쓰레기통 \
        --source "서울시 가로휴지통 설치정보" --as-of 2025-11-01 --replace
  .venv/bin/python load_places.py data/places_manual.csv      # kind 열이 들어 있는 표준 CSV

- 열 이름은 자동으로 찾습니다 (위도/경도/설치장소명/도로명주소/세부위치 등). 못 찾으면 --lat-col 같은 옵션으로 지정.
- 좌표가 없는 행은 건너뜁니다. 주소만 있는 데이터는 미리 좌표로 바꾼 뒤 넣으세요.
- 표준 CSV 열: kind,name,address,detail,lat,lon,source,as_of  (data/places_template.csv 참고)
"""
import argparse
import csv
import io
import os
import sys

import psycopg
from dotenv import load_dotenv

load_dotenv()

KINDS = ["가로쓰레기통", "재활용정거장", "한양대 건물", "의류수거함", "폐건전지·폐형광등 수거함", "소형폐가전 수거함", "폐의약품 수거함"]
CANDIDATES = {
    "kind": ["kind", "종류"],
    "name": ["name", "설치장소명", "설치장소", "시설명", "장소명", "명칭", "수거함명", "위치명", "설치위치명"],
    "address": ["address", "도로명주소", "소재지도로명주소", "설치주소", "주소", "소재지지번주소", "지번주소", "소재지"],
    "detail": ["detail", "세부위치", "세부 위치", "상세위치", "설치위치", "설치장소상세", "비고"],
    "lat": ["lat", "latitude", "위도", "y좌표", "y", "wgs84위도"],
    "lon": ["lon", "lng", "longitude", "경도", "x좌표", "x", "wgs84경도"],
    "source": ["source", "출처"],
    "as_of": ["as_of", "데이터기준일자", "데이터기준일", "기준일"],
}
DDL = """CREATE TABLE IF NOT EXISTS places (
    id      SERIAL PRIMARY KEY,
    kind    TEXT NOT NULL,
    name    TEXT NOT NULL,
    address TEXT,
    detail  TEXT,
    lat     DOUBLE PRECISION NOT NULL,
    lon     DOUBLE PRECISION NOT NULL,
    source  TEXT,
    as_of   DATE
);
CREATE INDEX IF NOT EXISTS places_kind_idx ON places (kind);"""


def connect():
    return psycopg.connect(host=os.environ["PG_HOST"], port=os.environ["PG_PORT"], dbname=os.environ["PG_DB"],
                           user=os.environ["PG_USER"], password=os.environ["PG_PASSWORD"])


def read_csv(path):
    if path.lower().endswith((".xlsx", ".xls")):   # 서울시 가로쓰레기통 파일은 xlsx
        import openpyxl
        ws = openpyxl.load_workbook(path, read_only=True, data_only=True).active
        rows = [["" if v is None else str(v) for v in r] for r in ws.iter_rows(values_only=True)]
        head = next(i for i, r in enumerate(rows) if sum(bool(c.strip()) for c in r) >= 3)  # 제목 줄 건너뛰기
        return [dict(zip([h.strip() for h in rows[head]], r)) for r in rows[head + 1:] if any(r)]
    raw = open(path, "rb").read()
    for enc in ("utf-8-sig", "cp949", "euc-kr"):
        try:
            return list(csv.DictReader(io.StringIO(raw.decode(enc))))
        except UnicodeDecodeError:
            continue
    sys.exit(f"인코딩을 알 수 없습니다: {path}")


def find_col(headers, field, override):
    if override:
        return override
    norm = {h.strip().lower().replace(" ", ""): h for h in headers}
    for cand in CANDIDATES[field]:            # 1) 이름이 똑같은 열
        key = cand.lower().replace(" ", "")
        if key in norm:
            return norm[key]
    if field == "kind":                       # kind는 정확히 같은 열만 (휴지통종류 같은 열과 헷갈리지 않게)
        return None
    for cand in CANDIDATES[field]:            # 2) 이름에 후보가 들어 있는 열 (예: '설치위치(도로명 주소)')
        key = cand.lower().replace(" ", "")
        if len(key) >= 2:
            for k, h in norm.items():
                if key in k:
                    return h
    return None


def to_float(v):
    try:
        return float(str(v).strip())
    except (TypeError, ValueError):
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("csv", nargs="*")
    ap.add_argument("--init", action="store_true", help="places 표만 만들기")
    ap.add_argument("--kind", choices=KINDS, help="CSV에 kind 열이 없을 때 모든 행의 종류")
    ap.add_argument("--source", help="출처 이름")
    ap.add_argument("--as-of", help="데이터 기준일 YYYY-MM-DD")
    ap.add_argument("--replace", action="store_true", help="넣기 전에 같은 kind 행을 지움")
    for f in ("name", "address", "detail", "lat", "lon"):
        ap.add_argument(f"--{f}-col")
    args = ap.parse_args()

    with connect() as conn:
        conn.execute(DDL)
        if args.init or not args.csv:
            print("places 표 준비 완료")
            return
        for path in args.csv:
            rows = read_csv(path)
            if not rows:
                print(f"{path}: 빈 파일")
                continue
            headers = list(rows[0].keys())
            cols = {f: find_col(headers, f, getattr(args, f"{f}_col", None)) for f in CANDIDATES}
            if not cols["name"]:                  # 이름 열이 없으면 주소나 세부위치를 이름으로
                cols["name"] = cols["address"] or cols["detail"]
            if cols["detail"] == cols["name"]:
                cols["detail"] = None
            if not cols["lat"] or not cols["lon"] or not cols["name"]:
                sys.exit(f"{path}: 위도/경도/이름 열을 찾지 못했습니다. 열 목록: {headers}\n"
                         f"--lat-col, --lon-col, --name-col 로 지정하세요.")
            good, skipped, kinds_seen = [], 0, set()
            for r in rows:
                kind = r.get(cols["kind"]) if cols["kind"] else None
                if kind not in KINDS:
                    kind = args.kind
                lat, lon = to_float(r.get(cols["lat"])), to_float(r.get(cols["lon"]))
                if lat is not None and lon is not None and lat > 90:   # 열이 바뀐 경우
                    lat, lon = lon, lat
                name = (r.get(cols["name"]) or "").strip()
                if kind not in KINDS or lat is None or lon is None or not name or not (33 < lat < 39):
                    skipped += 1
                    continue
                pick = lambda f: (r.get(cols[f]) or "").strip() or None if cols[f] else None
                good.append((kind, name, pick("address"), pick("detail"), lat, lon,
                             pick("source") or args.source or os.path.basename(path), pick("as_of") or args.as_of))
                kinds_seen.add(kind)
            if args.replace:
                for k in kinds_seen:
                    conn.execute("DELETE FROM places WHERE kind = %s", (k,))
            with conn.cursor() as cur:
                cur.executemany("INSERT INTO places (kind, name, address, detail, lat, lon, source, as_of) "
                                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)", good)
            print(f"{path}: {len(good)}행 저장, {skipped}행 건너뜀 (좌표·이름·종류 없음) · 사용한 열 {cols}")
        for kind, n in conn.execute("SELECT kind, count(*) FROM places GROUP BY kind ORDER BY kind"):
            print(f"  places · {kind}: {n}곳")


if __name__ == "__main__":
    main()
