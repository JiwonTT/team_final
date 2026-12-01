"""내 RDS에 연결해 PostgreSQL 버전, 컬렉션별 조각 수, places 표의 종류별 장소 수를 확인합니다."""
import os
import psycopg
from dotenv import load_dotenv
load_dotenv()  # .env 값을 환경 변수로 등록
with psycopg.connect(host=os.environ["PG_HOST"], port=os.environ["PG_PORT"], dbname=os.environ["PG_DB"],
                     user=os.environ["PG_USER"], password=os.environ["PG_PASSWORD"]) as conn:
    print("PostgreSQL:", conn.execute("SHOW server_version").fetchone()[0])
    if conn.execute("SELECT to_regclass('langchain_pg_embedding')").fetchone()[0]:
        rows = conn.execute("SELECT c.name, count(e.id) FROM langchain_pg_collection c "
                            "LEFT JOIN langchain_pg_embedding e ON e.collection_id = c.uuid "
                            "GROUP BY c.name ORDER BY c.name").fetchall()
        for name, n in rows:  # 컬렉션 이름과 조각 수
            print(f"{name}: 조각 {n}개")
    else:
        print("저장된 조각: 없음")
    if conn.execute("SELECT to_regclass('places')").fetchone()[0]:
        rows = conn.execute("SELECT kind, count(*) FROM places GROUP BY kind ORDER BY kind").fetchall()
        for kind, n in rows:  # 배출 장소 종류와 개수
            print(f"places · {kind}: {n}곳")
        if not rows:
            print("places: 비어 있음")
    else:
        print("places 표: 없음")
