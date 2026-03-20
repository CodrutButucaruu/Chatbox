import uuid
from pathlib import Path
from fastapi import UploadFile, HTTPException, status
from sqlalchemy import func
from sqlalchemy.orm import Session
from db.models import FileContentRecord, FileRecord, UserRecord
from voyageai import Client
from utils.config.config import settings

client = Client(api_key=settings.voyage_api_key)
UPLOAD_DIR = Path("files")

CHUNK_SIZE = 1024  # characters per chunk for embedding and searching
EMBEDDING_DIMENSION = 1024
EMBEDDING_MODEL = "voyage-02"

def get_embeddings(texts: list[str]) -> list[list[float]]:
    embeddings = client.embed(texts, model=EMBEDDING_MODEL).embeddings
    for embedding in embeddings:
        if len(embedding) != EMBEDDING_DIMENSION:
            raise RuntimeError(
                f"Unexpected embedding dimension {len(embedding)}; expected {EMBEDDING_DIMENSION}."
            )
    return embeddings

def chunk_text(text, chunk_size=CHUNK_SIZE):
    return [text[i:i+chunk_size] for i in range(0, len(text), chunk_size)]

async def save_file_for_user(
    file: UploadFile, current_user: UserRecord, db: Session
) -> FileRecord:
    safe_original_name = Path(file.filename).name
    random_name = f"{uuid.uuid4().hex}_{safe_original_name}"

    user_dir = UPLOAD_DIR / str(current_user.id)
    user_dir.mkdir(parents=True, exist_ok=True)

    dest = user_dir / random_name

    content = await file.read()
    dest.write_bytes(content)

    db_file = FileRecord(
        user_id=current_user.id,
        original_name=safe_original_name,
        generated_name=random_name,
        content_type=file.content_type or "application/octet-stream",
        size=len(content),
        path=str(dest),
    )

    db.add(db_file)
    db.commit()
    db.refresh(db_file)

    decoded_content = content.decode("utf-8", errors="ignore").replace('\x00', '')
    chunks = chunk_text(decoded_content)

    embeddings = get_embeddings(chunks)

    file_content_rows = []
    for chunk_id, (chunk, embedding) in enumerate(zip(chunks, embeddings)):
        db_content = FileContentRecord(
            file_id=db_file.id,
            chunk_id=chunk_id,
            content_tsv=func.to_tsvector("simple", chunk),
            embedding=embedding,
            content_text=chunk,
        )
        file_content_rows.append(db_content)

    db.add_all(file_content_rows)
    db.commit()

    return db_file


def get_files_for_user(user_id: int, db: Session) -> list[FileRecord]:
    return db.query(FileRecord).filter(FileRecord.user_id == user_id).all()


def get_file_by_id(file_id: int, user_id: int, db: Session) -> FileRecord | None:
    return (
        db.query(FileRecord)
        .filter(FileRecord.id == file_id, FileRecord.user_id == user_id)
        .first()
    )


def get_file_for_download(file_id: int, user_id: int, db: Session) -> FileRecord:
    db_file = get_file_by_id(file_id, user_id, db)

    if not db_file:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="File not found or access denied.",
        )

    file_path = Path(db_file.path)
    if not file_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="File is missing from the server.",
        )

    return db_file

def search_files_for_user(query_text: str, user_id: int, db: Session) -> list[FileRecord]:
    query_text = query_text.strip()
    if not query_text:
        return []

    try:
        query_embedding = get_embeddings([query_text])[0]

        distance = FileContentRecord.embedding.cosine_distance(query_embedding)
        best_match_per_file = (
            db.query(
                FileRecord.id.label("file_id"),
                func.min(distance).label("best_distance"),
            )
            .join(FileContentRecord, FileContentRecord.file_id == FileRecord.id)
            .filter(
                FileRecord.user_id == user_id,
                FileContentRecord.embedding.isnot(None),
            )
            .group_by(FileRecord.id)
            .order_by(func.min(distance).asc())
            .limit(10)
            .subquery()
        )

        return (
            db.query(FileRecord)
            .join(best_match_per_file, FileRecord.id == best_match_per_file.c.file_id)
            .order_by(best_match_per_file.c.best_distance.asc())
            .all()
        )
    except Exception:
        ts_query = func.plainto_tsquery("simple", query_text)
        rank = func.max(func.ts_rank(FileContentRecord.content_tsv, ts_query))
        return (
            db.query(FileRecord)
            .join(FileContentRecord, FileContentRecord.file_id == FileRecord.id)
            .filter(
                FileRecord.user_id == user_id,
                FileContentRecord.content_tsv.op("@@")(ts_query),
            )
            .group_by(FileRecord.id)
            .order_by(rank.desc())
            .limit(10)
            .all()
        )
