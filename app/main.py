"""Local novel studio HTTP API and writing desk."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.engine import NovelEngine
from app.llm import LLMError
from app.store import Store

ROOT = Path(__file__).resolve().parent.parent
store = Store(ROOT / "data")
engine = NovelEngine(store)
app = FastAPI(title="本地小说工坊")
app.mount("/static", StaticFiles(directory=ROOT / "app" / "static"), name="static")


class SettingsIn(BaseModel):
    base_url: str | None = None
    api_key: str | None = None
    model: str | None = None
    review_model: str | None = None
    temperature: float | None = None
    max_tokens: int | None = None


class NovelIn(BaseModel):
    title: str = ""
    topic: str
    genre: str = "玄幻"
    style: str = "网文，节奏明快，对话自然"
    words_per_chapter: int = 1800
    user_guide: str = ""


class NovelPatch(BaseModel):
    meta: dict | None = None
    architecture: dict | None = None
    compass: dict | None = None
    idea: dict | None = None
    characters: list | None = None
    world_facts: list | None = None
    foreshadowing: list | None = None
    chapter_number: int | None = None
    chapter_text: str | None = None
    chapter_title: str | None = None
    chapter_outline: dict | None = None


class OutlineIn(BaseModel):
    count: int = Field(default=3, ge=1, le=10)


class NoteIn(BaseModel):
    note: str = ""
    rounds: int = Field(default=2, ge=1, le=3)


class AutoIn(BaseModel):
    note: str = ""
    auto_commit: bool = False
    outline_count: int = Field(default=1, ge=1, le=5)


class AutoRunIn(BaseModel):
    count: int = Field(default=3, ge=1, le=10)
    note: str = ""
    auto_commit: bool = True
    outline_count: int = Field(default=1, ge=1, le=5)
    resume: bool = False


class ChatMessageIn(BaseModel):
    message: str


def _fail(exc: Exception) -> HTTPException:
    return HTTPException(status_code=400, detail=str(exc))


@app.get("/")
def index() -> FileResponse:
    return FileResponse(ROOT / "app" / "static" / "index.html")


@app.get("/api/settings")
def get_settings() -> dict:
    return store.load_settings()


@app.put("/api/settings")
def put_settings(body: SettingsIn) -> dict:
    return store.save_settings(body.model_dump())


@app.get("/api/models")
def get_models() -> dict:
    try:
        return {"models": engine.llm().list_models()}
    except LLMError as exc:
        raise _fail(exc) from exc


@app.get("/api/system")
def system_catalog() -> dict:
    return engine.system_catalog()


@app.get("/api/novels")
def list_novels() -> list[dict]:
    return store.list_novels()


@app.get("/api/chat")
def get_chat() -> dict:
    return store.get_or_create_active_chat()


@app.post("/api/chat/new")
def new_chat() -> dict:
    return store.new_chat()


@app.post("/api/chat/message")
def chat_message(body: ChatMessageIn) -> dict:
    chat = store.get_or_create_active_chat()
    try:
        return engine.chat_reply(chat["id"], body.message)
    except (LLMError, RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc


@app.post("/api/chat/create-novel")
def create_novel_from_chat() -> dict:
    chat = store.get_or_create_active_chat()
    try:
        return engine.create_novel_from_chat(chat["id"])
    except (LLMError, RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels")
def create_novel(body: NovelIn) -> dict:
    if not body.topic.strip():
        raise HTTPException(status_code=400, detail="先写一个主题。")
    return store.create_novel(body.model_dump())


@app.get("/api/novels/{novel_id}")
def get_novel(novel_id: str) -> dict:
    try:
        return store.load_novel(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc


@app.put("/api/novels/{novel_id}")
def patch_novel(novel_id: str, body: NovelPatch) -> dict:
    try:
        return engine.orch.tools.call("patch_novel_fields", novel_id=novel_id, patch=body.model_dump())
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc


@app.post("/api/novels/{novel_id}/idea")
def idea(novel_id: str) -> dict:
    try:
        return engine.analyze_idea(novel_id)
    except (LLMError, RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/architecture")
def architecture(novel_id: str) -> dict:
    try:
        return engine.generate_architecture(novel_id)
    except (LLMError, RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/volume")
def volume(novel_id: str) -> dict:
    try:
        return engine.generate_volume(novel_id)
    except (LLMError, RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/arc")
def arc(novel_id: str) -> dict:
    try:
        return engine.generate_arc(novel_id)
    except (LLMError, RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/outlines")
def outlines(novel_id: str, body: OutlineIn) -> dict:
    try:
        return engine.generate_outlines(novel_id, body.count)
    except (LLMError, RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/chapters/{number}/draft")
def draft(novel_id: str, number: int) -> dict:
    try:
        return engine.draft_chapter(novel_id, number)
    except (LLMError, RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/chapters/{number}/review")
def review(novel_id: str, number: int) -> dict:
    try:
        return engine.review_chapter(novel_id, number)
    except (LLMError, RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/chapters/{number}/revise")
def revise(novel_id: str, number: int, body: NoteIn) -> dict:
    try:
        return engine.revise_chapter(novel_id, number, body.note)
    except (LLMError, RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/chapters/{number}/commit")
def commit(novel_id: str, number: int) -> dict:
    try:
        return engine.commit_chapter(novel_id, number)
    except (LLMError, RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/chapters/{number}/unlock")
def unlock(novel_id: str, number: int) -> dict:
    try:
        return engine.unlock_chapter(novel_id, number)
    except (LLMError, RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/chapters/{number}/iterate")
def iterate(novel_id: str, number: int, body: NoteIn) -> dict:
    try:
        return engine.iterate_chapter(novel_id, number, body.note, body.rounds)
    except (LLMError, RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/auto-next")
def auto_next(novel_id: str, body: AutoIn) -> dict:
    try:
        return engine.auto_next_chapter(
            novel_id,
            note=body.note,
            auto_commit=body.auto_commit,
            outline_count=body.outline_count,
        )
    except (LLMError, RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/auto-run")
def auto_run(novel_id: str, body: AutoRunIn) -> dict:
    try:
        return engine.auto_run(
            novel_id,
            count=body.count,
            note=body.note,
            auto_commit=body.auto_commit,
            outline_count=body.outline_count,
            resume=body.resume,
        )
    except (LLMError, RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc


@app.get("/api/novels/{novel_id}/chapters/{number}/bundle")
def chapter_bundle(novel_id: str, number: int) -> dict:
    try:
        return engine.chapter_bundle(novel_id, number)
    except (RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc


@app.get("/api/novels/{novel_id}/export")
def export_novel(novel_id: str) -> FileResponse:
    try:
        folder = store.novel_dir(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    path = folder / "book.md"
    if not path.exists():
        # ensure export file exists
        store.save_novel(store.load_novel(novel_id))
    novel = store.load_novel(novel_id)
    title = (novel.get("meta") or {}).get("title") or novel_id
    return FileResponse(
        path,
        media_type="text/markdown; charset=utf-8",
        filename=f"{title}.md",
    )


def serve() -> None:
    import uvicorn

    uvicorn.run("app.main:app", host="127.0.0.1", port=8765, reload=False)


if __name__ == "__main__":
    serve()
