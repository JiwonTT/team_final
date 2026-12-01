"""내 RDS(pgvector)에 연결하는 Vector Store를 만듭니다. 컬렉션 이름을 받아 설정별로 따로 저장합니다."""
import os
from urllib.parse import quote
from dotenv import load_dotenv
from langchain_aws import BedrockEmbeddings
from langchain_postgres import PGVector
load_dotenv()  # .env 값을 환경 변수로 등록
def get_store(collection: str) -> PGVector:
    # 문장을 1024개 숫자로 바꾸는 임베딩 모델
    embeddings = BedrockEmbeddings(model_id=os.environ["EMBED_MODEL_ID"],
                                   region_name=os.environ["AWS_REGION"])
    # PG_HOST는 내 RDS 엔드포인트
    url = (f"postgresql+psycopg://{os.environ['PG_USER']}:{quote(os.environ['PG_PASSWORD'])}"
           f"@{os.environ['PG_HOST']}:{os.environ['PG_PORT']}/{os.environ['PG_DB']}")
    # collection: 조각을 묶어 두는 이름 (설정마다 다르게)
    return PGVector(embeddings=embeddings, collection_name=collection,
                    connection=url, use_jsonb=True)
