"""분리배출 안내 자료를 PGVector 컬렉션(recycle_guide)에 저장합니다 (F2 RAG 자료). EC2에서 실행.

읽는 파일 (data/ 바로 아래):
  - PDF  : 글자가 있으면 그대로, 이미지로 된 페이지는 Nova Lite로 글로 옮김(OCR)
  - JPG/PNG : Nova Lite로 글로 옮김
  - XLSX : 표의 행을 문장으로
  - MD/TXT : 그대로 (README.md 제외)
OCR 결과는 ~/clean_where_cache/ocr/ 에 저장해 두고 다시 부르지 않습니다.

사용:  .venv/bin/python load_docs.py                 # 자료가 바뀌었을 때만 컬렉션을 새로 만듦
       .venv/bin/python load_docs.py --force         # 무조건 새로 만듦
"""
import argparse
import glob
import hashlib
import io
import json
import os
import re
import unicodedata

import boto3
from dotenv import load_dotenv
from langchain_core.documents import Document
from langchain_text_splitters import MarkdownHeaderTextSplitter, RecursiveCharacterTextSplitter

from agent import DEFAULT_SEARCH, clean_text
from db import get_store

load_dotenv()
CACHE = os.path.expanduser("~/clean_where_cache")
EXTS = (".pdf", ".jpg", ".jpeg", ".png", ".xlsx", ".md", ".txt")
# v1 OCR 프롬프트 (Nova Lite에서 형식을 강요해 내용을 지어내는 문제가 있었음 → 아래 v2로 수정)
OCR_PROMPT_V1 = ("이 이미지는 구청의 쓰레기 분리배출 안내문입니다. 이미지에 적힌 내용을 빠짐없이 한국어 텍스트로 옮겨 주세요. "
                 "품목, 배출 방법, 요일·시간, 주의사항을 그대로 적고, 표는 '항목: 내용' 줄로 풀어 쓰세요. "
                 "이미지에 없는 내용은 덧붙이지 마세요. 옮긴 텍스트만 출력하세요.")
OCR_PROMPT = ("이미지에 실제로 보이는 글자만 위에서 아래로 그대로 옮겨 적으세요. 요약·설명·형식 바꾸기를 하지 말고, "
              "보이지 않는 내용은 절대 추측해서 쓰지 마세요. 읽을 수 없는 부분은 [판독 불가]로 적으세요. "
              "표는 한 행을 한 줄로, 칸은 ' | '로 나눠 적으세요. 같은 말을 반복하지 마세요. 옮긴 글자만 출력하세요.")
NOVA_OCR = os.getenv("LIGHT_MODEL_ID", "")


def nice_name(path):
    """파일 이름 → 출처 이름: '재활용품_분리배출_길라잡이.pdf' → '재활용품 분리배출 길라잡이'"""
    name = unicodedata.normalize("NFKC", os.path.splitext(os.path.basename(path))[0])
    return re.sub(r"\s+", " ", name.replace("_", " ")).strip()


def drop_repeats(text: str) -> str:
    """OCR이 같은 말을 끝없이 반복할 때(모델 고장) 반복 부분을 잘라 낸다."""
    text = re.sub(r"((?:[^,\n]{1,30}, ){1})(?:\1){3,}", r"\1", text)          # 'A, A, A, A, …' → 'A, '
    text = re.sub(r"(.{6,200}?)(?:\s*\1){2,}", r"\1", text, flags=re.S)       # 같은 문장 3번 이상 → 1번
    return text


def ocr_image(img_bytes: bytes, fmt: str = "png", model_id: str | None = None) -> str:
    """이미지 속 글자를 Bedrock 비전 모델로 옮긴다 (기본: .env OCR_MODEL_ID). 결과는 모델별로 캐시."""
    model_id = model_id or os.getenv("OCR_MODEL_ID") or NOVA_OCR
    legacy = model_id == NOVA_OCR                    # Nova Lite 결과는 예전 캐시 이름 그대로
    key = hashlib.sha256((b"" if legacy else model_id.encode()) + img_bytes).hexdigest()[:24]
    path = f"{CACHE}/ocr/{key}.txt"
    if os.path.exists(path):
        return open(path, encoding="utf-8").read()
    from PIL import Image
    im = Image.open(io.BytesIO(img_bytes)).convert("RGB")
    im.thumbnail((2000, 2000))                    # Bedrock 이미지 크기 제한에 맞게 줄이기
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=88)
    client = boto3.client("bedrock-runtime", region_name=os.environ["AWS_REGION"])
    res = client.converse(
        modelId=model_id,
        messages=[{"role": "user", "content": [{"image": {"format": "jpeg", "source": {"bytes": buf.getvalue()}}},
                                               {"text": OCR_PROMPT_V1 if legacy else OCR_PROMPT}]}],
        inferenceConfig={"maxTokens": 4000, "temperature": 0})
    text = drop_repeats(clean_text("".join(c.get("text", "") for c in res["output"]["message"]["content"])))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, "w", encoding="utf-8").write(text)
    return text


def read_pdf(path, meta, ocr=True, ocr_model=None):
    import pypdfium2 as pdfium
    from pypdf import PdfReader
    docs, reader, pdf = [], PdfReader(path), pdfium.PdfDocument(path)
    for i, page in enumerate(reader.pages):
        text = (page.extract_text() or "").strip()
        how = "text"
        if len(text) < 50 and not ocr:            # (처음 전략) OCR 없이: 글자 없는 페이지는 버림
            how = "skip"
        elif len(text) < 50:                      # 이미지로 된 페이지 → 그림으로 바꿔 OCR
            img = pdf[i].render(scale=2).to_pil()
            buf = io.BytesIO()
            img.save(buf, "PNG")
            text, how = ocr_image(buf.getvalue(), "png", ocr_model), "ocr"
        if text.strip():
            docs.append(Document(text, metadata={**meta, "page": i + 1, "extract": how}))
        print(f"   p{i + 1}: {how} {len(text)}자")
    return docs


def read_xlsx(path, meta):
    import openpyxl
    ws = openpyxl.load_workbook(path, read_only=True, data_only=True).active
    rows = [["" if v is None else str(v).strip() for v in r] for r in ws.iter_rows(values_only=True)]
    title = " ".join(c for r in rows[:4] for c in r if c)
    head = next((i for i, r in enumerate(rows) if sum(bool(c) for c in r) >= 3), 0)
    lines = [title] + [", ".join(f"{h}: {v}" for h, v in zip(rows[head], r) if h and v)
                       for r in rows[head + 1:] if any(r)]
    return [Document("\n".join(lines), metadata=meta)]


def read_any(path, ocr=True, md_headers=True, ocr_model=None):
    meta = {"source": nice_name(path), "file": os.path.basename(path)}
    ext = os.path.splitext(path)[1].lower()
    print(f"- {meta['source']}")
    if ext == ".pdf":
        return read_pdf(path, meta, ocr, ocr_model)
    if ext in (".jpg", ".jpeg", ".png"):
        if not ocr:
            print("   skip (OCR 안 함)")
            return []
        text = ocr_image(open(path, "rb").read(), ext.strip("."), ocr_model)
        print(f"   ocr {len(text)}자")
        return [Document(text, metadata={**meta, "extract": "ocr"})] if text.strip() else []
    if ext == ".xlsx":
        return read_xlsx(path, meta)
    text = open(path, encoding="utf-8", errors="ignore").read()
    if md_headers and ext == ".md" and "\n## " in text:          # step06 '제목 단위': 제목마다 한 조각 (제목도 내용에 남김)
        parts = MarkdownHeaderTextSplitter([("#", "h1"), ("##", "h2")], strip_headers=False).split_text(text)
        return [Document(d.page_content, metadata={**meta, **d.metadata}) for d in parts]
    return [Document(text, metadata=meta)]


def doc_files(folder="data", exclude=()):
    return sorted(f for f in glob.glob(f"{folder}/*") if f.lower().endswith(EXTS)
                  and os.path.basename(f).lower() != "readme.md" and os.path.basename(f) not in exclude)


def build_collection(files, collection, chunk_size=700, overlap=100, ocr=True, md_headers=True, ocr_model=None):
    """파일들을 읽고 나눠서 collection 을 새로 만든다. (조각 목록을 돌려줌)"""
    docs = [d for f in files for d in read_any(f, ocr, md_headers, ocr_model)]
    splitter = RecursiveCharacterTextSplitter(chunk_size=chunk_size, chunk_overlap=overlap,
                                              separators=["\n\n", "\n", ". ", " ", ""])
    chunks = splitter.split_documents(docs)
    store = get_store(collection)
    store.delete_collection()                     # 같은 자료가 두 번 들어가지 않게 새로 만듦
    get_store(collection).add_documents(chunks)
    return docs, chunks


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default="data")
    ap.add_argument("--collection", default=DEFAULT_SEARCH["collection"])
    ap.add_argument("--chunk-size", type=int, default=700)
    ap.add_argument("--overlap", type=int, default=100)
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    files = doc_files(args.dir)
    digest = hashlib.sha256(os.getenv("OCR_MODEL_ID", "").encode() + b"".join(open(f, "rb").read() for f in files)).hexdigest()
    stamp = f"{CACHE}/docs_{args.collection}.json"
    if not args.force and os.path.exists(stamp) and json.load(open(stamp)).get("digest") == digest:
        print(f"안내 자료 변경 없음 ({len(files)}개) — 건너뜀")
        return

    docs, chunks = build_collection(files, args.collection, args.chunk_size, args.overlap)
    os.makedirs(f"{CACHE}/ocr_by_file", exist_ok=True)   # 사람이 확인할 수 있게 파일별 OCR 결과 모음
    for f in files:
        texts = [d.page_content for d in docs if d.metadata.get("file") == os.path.basename(f) and d.metadata.get("extract") == "ocr"]
        if texts:
            open(f"{CACHE}/ocr_by_file/{nice_name(f)}.txt", "w", encoding="utf-8").write("\n\n---\n\n".join(texts))
    json.dump({"digest": digest, "files": [os.path.basename(f) for f in files]}, open(stamp, "w"), ensure_ascii=False)
    print(f"'{args.collection}' 컬렉션: 파일 {len(files)}개 → 조각 {len(chunks)}개 저장")


if __name__ == "__main__":
    main()
