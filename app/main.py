"""Local novel studio HTTP API and writing desk."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app import runlog
from app.engine import NovelEngine
from app.jobctl import CONTROL
from app.llm import LLMError
from app.store import Store

ROOT = Path(__file__).resolve().parent.parent
store = Store(ROOT / "data")
runlog.configure(ROOT / "data")
engine = NovelEngine(store)
app = FastAPI(title="本地小说工坊")
app.mount("/static", StaticFiles(directory=ROOT / "app" / "static"), name="static")

_jobs: dict[str, threading.Thread] = {}
_jobs_lock = threading.Lock()


def _job_alive(novel_id: str) -> bool:
    with _jobs_lock:
        th = _jobs.get(novel_id)
        return bool(th and th.is_alive())


def _start_background(novel_id: str, worker) -> None:
    with _jobs_lock:
        th = _jobs.get(novel_id)
        if th and th.is_alive():
            raise HTTPException(status_code=409, detail="这部书已有写作任务在跑，请等它结束或看进度面板。")
        CONTROL.reset(novel_id)

        def runner() -> None:
            token = runlog.bind(novel_id)
            try:
                runlog.clear(novel_id)
                runlog.log(f"▶ 后台任务线程启动 [{threading.current_thread().name}]", kind="system")
                worker()
                runlog.log("■ 后台任务线程正常结束", kind="system")
            except Exception as exc:
                # orchestrator already persisted run.error
                runlog.log(f"✗ 后台任务异常：{exc}", kind="error")
            finally:
                runlog.unbind(token)
                CONTROL.clear(novel_id)
                with _jobs_lock:
                    if _jobs.get(novel_id) is threading.current_thread():
                        _jobs.pop(novel_id, None)

        thread = threading.Thread(target=runner, name=f"novel-job-{novel_id}", daemon=True)
        _jobs[novel_id] = thread
        thread.start()


def _wait_run_started(novel_id: str, timeout: float = 3.0) -> dict:
    deadline = time.time() + timeout
    novel = store.load_novel(novel_id)
    while time.time() < deadline:
        run = novel.get("run") or {}
        alive = _job_alive(novel_id)
        if alive and run.get("status") == "running" and run.get("message"):
            break
        if not alive and run.get("status") in {"idle", "error"} and run.get("message"):
            # finished (or failed) before the wait loop caught running
            break
        time.sleep(0.05)
        novel = store.load_novel(novel_id)
    run = dict(novel.get("run") or {})
    run["job_alive"] = _job_alive(novel_id)
    novel["run"] = run
    return novel


class SettingsIn(BaseModel):
    base_url: str | None = None
    api_key: str | None = None
    model: str | None = None
    review_model: str | None = None
    temperature: float | None = None
    max_tokens: int | None = None
    outline_count: int | None = Field(default=None, ge=1, le=10)
    auto_count: int | None = Field(default=None, ge=1, le=10)
    book_chapters: int | None = Field(default=None, ge=1, le=5000)
    auto_commit: bool | None = None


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


class WriteBookIn(BaseModel):
    target_chapters: int = Field(default=20, ge=1, le=5000)
    note: str = ""
    auto_commit: bool = True
    outline_count: int = Field(default=3, ge=1, le=5)
    resume: bool = False


class RewriteRangeIn(BaseModel):
    start: int = Field(ge=1, le=5000)
    end: int = Field(ge=1, le=5000)
    note: str = ""
    auto_commit: bool = True


class JobControlIn(BaseModel):
    action: str  # pause | resume | stop | skip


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


def _chapter_live_payload(novel: dict, run: dict) -> dict:
    """Attach current/recent chapter text so the panel can show what is being written."""
    chapters = novel.get("chapters") or []
    by_num = {ch.get("number"): ch for ch in chapters}
    current_no = run.get("current_chapter")
    current = by_num.get(current_no) if current_no is not None else None
    live = dict(run.get("live") or {})
    if current:
        text = current.get("text") or current.get("draft") or ""
        outline = current.get("outline") or {}
        live.setdefault("number", current.get("number"))
        live.setdefault("title", current.get("title") or "")
        live.setdefault("status", current.get("status") or "")
        live.setdefault("beats", (outline.get("beats") or [])[:4])
        live.setdefault("why_new", outline.get("why_new") or "")
        live.setdefault("summary", current.get("summary") or "")
        live["text_preview"] = text[:2400]
        live["text_chars"] = len(text)
        live["full_available"] = True
    recent = []
    for ch in chapters:
        if ch.get("status") != "committed":
            continue
        body = ch.get("text") or ""
        recent.append(
            {
                "number": ch.get("number"),
                "title": ch.get("title") or "",
                "summary": ch.get("summary") or "",
                "preview": body[:420],
                "chars": len(body),
            }
        )
    recent = recent[-8:]
    outputs = run.get("outputs") or recent
    return {
        "live": live,
        "outputs": outputs,
        "events": list(run.get("events") or [])[-30:],
        "current_chapter": (
            {
                "number": current.get("number"),
                "title": current.get("title") or "",
                "status": current.get("status") or "",
                "summary": current.get("summary") or "",
                "beats": ((current.get("outline") or {}).get("beats") or [])[:4],
                "text": (current.get("text") or current.get("draft") or "")[:20000],
            }
            if current
            else None
        ),
        "recent_chapters": recent,
    }


@app.get("/api/novels/{novel_id}/stream")
def stream_run(
    novel_id: str,
    after: int = Query(default=0, ge=0),
) -> StreamingResponse:
    """Server-Sent Events: every backend task log line, in order."""
    try:
        store.load_novel(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc

    def generate():
        cursor = after
        idle_rounds = 0
        # first flush any backlog
        while True:
            rows = runlog.wait_from(novel_id, cursor, timeout=0.45)
            if rows:
                idle_rounds = 0
                for row in rows:
                    cursor = int(row["seq"])
                    yield f"data: {json.dumps(row, ensure_ascii=False)}\n\n"
                continue
            idle_rounds += 1
            alive = _job_alive(novel_id)
            yield f"event: ping\ndata: {json.dumps({'alive': alive, 'seq': cursor})}\n\n"
            if not alive and idle_rounds >= 8:
                yield f"data: {json.dumps({'seq': cursor, 'text': '—— 任务输出流结束 ——', 'kind': 'end', 'at': ''}, ensure_ascii=False)}\n\n"
                break

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/novels/{novel_id}/run")
def get_run(novel_id: str) -> dict:
    try:
        novel = store.load_novel(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    run = dict(novel.get("run") or {})
    alive = _job_alive(novel_id)
    # Heal stale "running" left by process restart / crashed worker.
    if run.get("status") == "running" and not alive:
        run["status"] = "error"
        run["error"] = run.get("error") or "写作任务已中断（服务重启或进程退出），可点续写继续。"
        run["message"] = f"失败：{run['error']}"
        novel["run"] = run
        try:
            store.save_novel(novel)
        except Exception:
            pass
    run["job_alive"] = alive
    committed = sum(1 for ch in novel.get("chapters") or [] if ch.get("status") == "committed")
    drafted = sum(1 for ch in novel.get("chapters") or [] if ch.get("text") or ch.get("draft"))
    payload = _chapter_live_payload(novel, run)
    stream_tail = runlog.read_from(novel_id, max(0, runlog.latest_seq(novel_id) - 120))
    control = CONTROL.snapshot(novel_id)
    return {
        "id": novel_id,
        "title": (novel.get("meta") or {}).get("title") or "",
        "run": {**run, "live": payload["live"], "outputs": payload["outputs"], "events": payload["events"]},
        "live": payload["live"],
        "current_chapter": payload["current_chapter"],
        "recent_chapters": payload["recent_chapters"],
        "outputs": payload["outputs"],
        "events": payload["events"],
        "stream": stream_tail,
        "stream_seq": runlog.latest_seq(novel_id),
        "control": control,
        "stats": {
            "chapters": len(novel.get("chapters") or []),
            "committed": committed,
            "drafted": drafted,
            "suggested_goal": max(committed + 1, int((run.get("goal_chapters") or 0) or 0)),
        },
        "updated_at": novel.get("updated_at"),
    }


@app.post("/api/novels/{novel_id}/job-control")
def job_control(novel_id: str, body: JobControlIn) -> dict:
    try:
        store.load_novel(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    action = (body.action or "").strip().lower()
    if action == "pause":
        state = CONTROL.set_pause(novel_id, True)
        runlog.log("收到暂停指令", kind="system")
    elif action == "resume":
        state = CONTROL.set_pause(novel_id, False)
        runlog.log("收到继续指令", kind="system")
    elif action == "stop":
        state = CONTROL.request_stop(novel_id)
        runlog.log("收到停止指令", kind="system")
    elif action == "skip":
        state = CONTROL.request_skip(novel_id)
        runlog.log("收到跳过当前章指令", kind="system")
    else:
        raise HTTPException(status_code=400, detail="action 只能是 pause/resume/stop/skip")
    return {"id": novel_id, "control": state, "job_alive": _job_alive(novel_id)}


@app.post("/api/novels/{novel_id}/rewrite-range")
def rewrite_range(novel_id: str, body: RewriteRangeIn) -> dict:
    try:
        store.load_novel(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc

    def worker() -> None:
        engine.rewrite_range(
            novel_id,
            start=body.start,
            end=body.end,
            note=body.note,
            auto_commit=body.auto_commit,
        )

    _start_background(novel_id, worker)
    return _wait_run_started(novel_id)


@app.post("/api/novels/{novel_id}/snapshot")
def snapshot_novel(novel_id: str) -> dict:
    try:
        return store.snapshot_novel(novel_id, label="manual")
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc


@app.get("/api/novels/{novel_id}/export.zip")
def export_zip(novel_id: str) -> FileResponse:
    try:
        path = store.export_zip(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    return FileResponse(
        path,
        media_type="application/zip",
        filename=path.name,
    )


@app.post("/api/novels/{novel_id}/auto-run")
def auto_run(novel_id: str, body: AutoRunIn) -> dict:
    try:
        store.load_novel(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc

    def worker() -> None:
        engine.auto_run(
            novel_id,
            count=body.count,
            note=body.note,
            auto_commit=body.auto_commit,
            outline_count=body.outline_count,
            resume=body.resume,
        )

    _start_background(novel_id, worker)
    return _wait_run_started(novel_id)


@app.post("/api/novels/{novel_id}/write-book")
def write_book(novel_id: str, body: WriteBookIn) -> dict:
    try:
        store.load_novel(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc

    def worker() -> None:
        engine.write_book(
            novel_id,
            target_chapters=body.target_chapters,
            note=body.note,
            auto_commit=body.auto_commit,
            outline_count=body.outline_count,
            resume=body.resume,
        )

    _start_background(novel_id, worker)
    return _wait_run_started(novel_id)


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

    # 0.0.0.0: allow access from LAN / port-forward; still one worker locally.
    uvicorn.run("app.main:app", host="0.0.0.0", port=8765, reload=False)


if __name__ == "__main__":
    serve()
