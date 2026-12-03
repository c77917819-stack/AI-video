"""Local novel studio HTTP API and writing desk."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

# Wan T2V-1.3B 已下线；默认成片引擎为 LTX（见 local_video）。Wan 仅可选 14B。
os.environ.setdefault("AI_VIDEO_WAN_PREFER", "14b")

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator

from app import runlog
from app.engine import NovelEngine
from app.jobctl import CONTROL, StopJob
from app.llm import LLMError
from app.store import Store
from app.fanqie_rules import as_int
from app.video import VideoPipeline

ROOT = Path(__file__).resolve().parent.parent
store = Store(ROOT / "data")
runlog.configure(ROOT / "data")
engine = NovelEngine(store)
video_pipe = VideoPipeline(store, llm_factory=engine.orch.llm)
engine.orch.tools.bind_video(video_pipe)
app = FastAPI(title="妙笔生影")
app.mount("/static", StaticFiles(directory=ROOT / "app" / "static"), name="static")


@app.middleware("http")
async def _no_cache_vue_assets(request: Request, call_next):
    """Vue ES modules/CSS 易被浏览器强缓存；开发面板强制 revalidate。"""
    response = await call_next(request)
    path = request.url.path or ""
    if path.startswith("/static/vue/") or path.startswith("/static/css/"):
        if path.endswith((".js", ".css", ".html", ".map")):
            response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
    return response


_jobs: dict[str, threading.Thread] = {}
_jobs_lock = threading.Lock()

_FIELD_LABELS_CN = {
    "words_per_chapter": "每章字数",
    "book_chapters": "全书目标章数",
    "auto_count": "连写章数",
    "outline_count": "续细纲数",
    "target_chapters": "目标章数",
    "count": "章数",
    "from_chapter": "起始章",
    "to_chapter": "结束章",
    "ep": "集号",
    "episode": "集号",
}


@app.exception_handler(RequestValidationError)
async def _validation_error_cn(_request: Request, exc: RequestValidationError) -> JSONResponse:
    """把 pydantic 校验失败翻成中文，避免把「章数」误填进「每章字数」时只看到 ge=800。"""
    msgs: list[str] = []
    for err in exc.errors():
        loc = [str(x) for x in (err.get("loc") or ()) if x not in {"body", "query", "path"}]
        field = loc[-1] if loc else ""
        label = _FIELD_LABELS_CN.get(field, field or "参数")
        ctx = err.get("ctx") or {}
        inp = err.get("input")
        if field == "words_per_chapter":
            tip = "这是每章正文目标字数（建议 1500–2000），不是「全书目标章数 / 连写章数」。"
            if isinstance(inp, (int, float)) and 1 <= int(inp) < 800:
                tip += f" 当前填了 {int(inp)}，像是章数；请改到「全书目标」或把字数调到 ≥800。"
            msgs.append(f"「{label}」须在 800～5000 之间。{tip}")
            continue
        if err.get("type") == "greater_than_equal":
            msgs.append(f"「{label}」不能小于 {ctx.get('ge', '')}（当前：{inp}）")
        elif err.get("type") == "less_than_equal":
            msgs.append(f"「{label}」不能大于 {ctx.get('le', '')}（当前：{inp}）")
        else:
            msgs.append(f"「{label}」无效：{err.get('msg') or '校验失败'}（当前：{inp}）")
    detail = "；".join(msgs) if msgs else "参数校验失败，请检查表单。"
    return JSONResponse(status_code=422, content={"detail": detail})


def _job_alive(novel_id: str) -> bool:
    with _jobs_lock:
        th = _jobs.get(novel_id)
        return bool(th and th.is_alive())


def _force_stop_video_jobs(
    novel_id: str,
    *,
    wait_s: float = 1.5,
    bump_wipe: bool = False,
    clear_run: bool = False,
) -> dict:
    """Stop purifying/LTX/cast for this novel without hanging on a stuck worker lock.

    Soft-stop first (CONTROL), briefly wait for a cooperative exit, then detach the
    job registry entry so job_alive flips false even if the daemon thread is wedged
    inside an LLM call. Aborts cast-ref work. Optional wipe-epoch bump / run clear
    for delete · full-repurify paths so late LTX writers discard themselves.
    """
    CONTROL.request_stop(novel_id)
    try:
        video_pipe.abort_cast_jobs(novel_id, reason="任务已强制停止")
    except Exception:
        pass
    if bump_wipe:
        try:
            video_pipe.bump_wipe_epoch(novel_id)
        except Exception:
            pass
    deadline = time.time() + max(0.0, float(wait_s))
    while time.time() < deadline and _job_alive(novel_id):
        time.sleep(0.15)
    detached = False
    with _jobs_lock:
        th = _jobs.get(novel_id)
        if th and th.is_alive():
            # Detach so API/UI no longer report job_alive; daemon may still finish later
            # but should_stop / wipe_epoch gates drop its writes.
            _jobs.pop(novel_id, None)
            detached = True
        elif th and not th.is_alive():
            _jobs.pop(novel_id, None)
    try:
        video_pipe.heal_stale_active_status(novel_id)
    except Exception:
        pass
    if clear_run:
        # Delete / full-repurify: drop sticky LTX「成片中」agent line immediately
        try:
            novel = store.load_novel(novel_id)
            run = dict(novel.get("run") or {})
            run.update(
                {
                    "status": "idle",
                    "step": "idle",
                    "message": "已停止",
                    "progress": 0,
                    "error": "",
                    "agent": "",
                    "skill": "",
                    "interrupted": True,
                    "can_resume": False,
                }
            )
            novel["run"] = run
            store.save_novel(novel)
        except Exception:
            pass
    return {
        "job_alive": _job_alive(novel_id),
        "detached": detached,
        "control": CONTROL.snapshot(novel_id),
    }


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


def _maybe_redrain_stalled_video_queue(novel_id: str) -> bool:
    """retry/入队后进程重启 → job_alive 死但 queue 未跑完：自动重踢 drain。"""
    if _job_alive(novel_id):
        return False
    try:
        from app.video.project import load_project

        if not (store.root / "novels" / novel_id / "video" / "project.json").exists():
            return False
        proj = load_project(store.root, novel_id)
    except Exception:
        return False
    st = str(proj.get("status") or "")
    queue = proj.get("queue") or []
    cursor = int(proj.get("queue_cursor") or 0)
    if st not in {"queued", "running_queue"} or cursor >= len(queue):
        return False

    def worker() -> None:
        try:
            runlog.log(
                f"⟳ 重踢视频队列 · cursor={cursor}/{len(queue)} · {st}",
                kind="system",
            )
            video_pipe.drain_queue(novel_id)
        except StopJob:
            runlog.log("视频队列已停止", kind="system")
        except Exception as exc:
            runlog.log(f"视频队列重踢失败：{exc}", kind="error")
            try:
                video_pipe._set_run(  # noqa: SLF001 — 落盘 run.error 便于面板
                    novel_id,
                    status="error",
                    step="queue",
                    message=str(exc),
                    error=str(exc),
                )
            except Exception:
                pass

    try:
        _start_background(novel_id, worker)
        return True
    except HTTPException:
        return False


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
    words_per_chapter: int | None = Field(
        default=None,
        ge=800,
        le=5000,
        description="每章正文目标字数（不是章数）",
    )
    auto_commit: bool | None = None

    @field_validator("words_per_chapter", mode="before")
    @classmethod
    def _coerce_words_per_chapter(cls, v):
        if v is None or v == "":
            return None
        try:
            n = int(v)
        except (TypeError, ValueError):
            raise ValueError("每章字数须为整数") from None
        return n


class NovelIn(BaseModel):
    title: str = ""
    topic: str
    genre: str = "玄幻"
    style: str = "网文，节奏明快，对话自然"
    words_per_chapter: int = Field(default=1800, ge=800, le=5000)  # 每章字数，非章数
    user_guide: str = ""
    format: str = "serial"  # serial | short_story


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
    rounds: int = Field(default=4, ge=1, le=5)  # 迭代：审查→重写→再审，默认最多 4 轮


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


class RewriteAllIn(BaseModel):
    note: str = ""
    resume: bool = False
    soft_skip: bool = True
    rounds: int = Field(default=2, ge=1, le=4)


class ReviewRangeIn(BaseModel):
    start: int | None = Field(default=None, ge=1, le=5000)
    end: int | None = Field(default=None, ge=1, le=5000)
    auto_fix: bool = True
    fix_rounds: int = Field(default=2, ge=1, le=4)
    recheck: bool = True  # after auto-fix, run a second full review pass


class ShortStoryIn(BaseModel):
    note: str = ""
    auto_commit: bool = True


class TitleIn(BaseModel):
    title: str | None = None
    ai: bool = False
    note: str = ""
    apply: bool = True


class JobControlIn(BaseModel):
    action: str  # pause | resume | stop | skip


class ChatImageIn(BaseModel):
    name: str = ""
    mime: str = "image/png"
    data: str = ""  # raw base64 or data URL


class ChatMessageIn(BaseModel):
    message: str = ""
    images: list[ChatImageIn] = Field(default_factory=list)


class ConsultAgentCreateIn(BaseModel):
    name: str = ""
    template: str = "custom"  # writer | topic | benchmark | custom


class ConsultAgentSelectIn(BaseModel):
    id: str = ""


class ChatDraftPickIn(BaseModel):
    title: str = ""
    snippet: str = ""
    url: str = ""
    source: str = ""


class ChatFlowConfirmIn(BaseModel):
    step: str = ""  # pick | setting | outline
    text: str = ""


class CreateFromChatIn(BaseModel):
    format: str = "serial"  # serial | short_story


class VideoConfirmIn(BaseModel):
    accepted: bool = True
    total_sec: int | None = Field(default=None, ge=15, le=7200)
    episode_count: int | None = Field(default=None, ge=1, le=60)
    aspect: str | None = None  # 16:9 | 9:16 | 1:1 | 4:3
    resolution: str | None = None  # 720p | 1080p
    style: str | None = None  # live | 3d | anime | comic | ink
    video_kind: str | None = None  # short_drama | trailer | recap | highlight
    portrait_mode: str | None = None  # full_body | basic | face_body_split
    parse_episodes: list[int] | None = None  # 按集解析范围；空=全集
    notes: str = ""


class VideoDirectorIn(BaseModel):
    episode_count: int | None = Field(default=None, ge=1, le=60)
    episode_min: int | None = Field(default=None, ge=1, le=10)  # UI minutes → backend *60
    episode_sec: int | None = Field(default=None, ge=30, le=600)  # legacy; prefer episode_min
    clip_sec: int | None = Field(default=None, ge=8, le=12)
    note: str = ""  # optional director opinion fed into导演 Agent
    parse_episodes: list[int] | None = None  # 可选预存；阶段 B densify 才必选


class VideoOutlineConfirmIn(BaseModel):
    accepted: bool = True
    notes: str = ""


class VideoDensifyIn(BaseModel):
    parse_episodes: list[int] | None = None  # 必选至少 1 集
    note: str = ""
    clip_sec: float | None = Field(default=None, ge=1, le=5)  # 重新解析本集：每片秒数（≤5）


class VideoPlanIn(BaseModel):
    episode_count: int | None = Field(default=None, ge=1, le=60)
    episode_min: int | None = Field(default=None, ge=1, le=10)
    episode_sec: int | None = Field(default=None, ge=30, le=600)
    # 分集规划弹框：画幅 / 风格（未确认）
    aspect: str | None = None
    style: str | None = None
    resolution: str | None = None
    video_kind: str | None = None
    portrait_mode: str | None = None
    # 精修：BGM / 音效 / 字幕样式（合集时生效）
    bgm_enabled: bool | None = None
    bgm_volume: float | None = Field(default=None, ge=0.0, le=1.0)
    sfx_enabled: bool | None = None
    sfx_volume: float | None = Field(default=None, ge=0.0, le=1.0)
    subtitle_preset: str | None = None  # plain | highlight | hero


class VideoQueueIn(BaseModel):
    max_steps: int = Field(default=1, ge=1, le=200)
    drain: bool = False


class VideoGenerateEpisodeIn(BaseModel):
    """兼容前端 `episode` 与后端 `ep`。"""

    model_config = ConfigDict(populate_by_name=True)

    ep: int = Field(ge=1, le=60, validation_alias=AliasChoices("ep", "episode"))
    force: bool = False  # re-run clips even if already rendered
    drain: bool = True  # start queue after enqueue


class VideoCoverGateIn(BaseModel):
    accepted: bool = True
    notes: str = ""
    force_export: bool = False


class VideoRetryIn(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    ep: int = Field(ge=1, le=32, validation_alias=AliasChoices("ep", "episode"))
    clip_id: str
    from_step: str = "storyboard"
    note: str = ""  # 人工建议，写入 rework_feedback 再重绘/重录


class VideoScreenplayIn(BaseModel):
    screenplay: dict


class VideoScreenplayClipIn(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    ep: int = Field(ge=1, le=60, validation_alias=AliasChoices("ep", "episode"))
    clip_id: str
    visual: str | None = None
    dialogue: str | None = None
    # 集详情片长上限 5s（UI 夹紧）；仍兼容旧客户端略宽到 12
    target_sec: float | None = Field(default=None, ge=1, le=12)
    flux_prompt: str | None = None  # 生图 Prompt（Flux用；服务端会译英文）
    note: str = ""
    cast: list[str] | None = None  # 绑定素材库角色名
    location: str | None = None  # 绑定素材库场景名
    lip_plan: str | None = None  # h3 | latentsync | skip …
    locked: bool | None = None  # 确认并锁定首帧
    rewrite: bool = False  # LLM rewrite from note
    expand: bool = False  # 扩写视觉+景别+运镜（短提示补强）
    regenerate: bool = False  # enqueue video regen after save/rewrite
    from_step: str = "storyboard"


class VideoEpisodeRewriteIn(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    ep: int = Field(ge=1, le=60, validation_alias=AliasChoices("ep", "episode"))
    note: str = ""  # optional director/user suggestion


class VideoEpisodeReviewIn(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    ep: int | None = Field(
        default=None, ge=1, le=60, validation_alias=AliasChoices("ep", "episode")
    )  # omit = 全集审查
    note: str = ""
    all: bool = False  # True = review every episode


class VideoCastRefIn(BaseModel):
    name: str | None = None  # omit = all characters in locks
    force: bool = False  # True = regenerate even if file exists
    missing_only: bool = True  # when not force, only fill gaps
    wait: bool = False  # True = block until done (scripts/selftest); UI uses async default
    note: str = ""  # optional redraw suggestion fed into image prompt
    slot: str | None = None  # face|side|fullbody|w0.. — album / wardrobe slot
    rescan: bool = False  # True = re-scan full screenplay before queueing gaps


class VideoCastMasterLockIn(BaseModel):
    name: str
    locked: bool = True  # True=锁定母版进对镜；False=解锁可重绘


class VideoCastBodyLockIn(BaseModel):
    name: str
    height_cm: int | None = None
    wardrobe_mode: str | None = None  # 统一 | 多套
    wardrobe: str | None = None  # 统一：一句话；多套：多行
    wardrobe_sets: list[str] | None = None
    unlock: bool = False  # True=保存后解锁母版，便于立刻重绘


def _fail(exc: Exception) -> HTTPException:
    return HTTPException(status_code=400, detail=str(exc))


@app.get("/")
def index() -> FileResponse:
    """默认：Vue3 整站（对话书桌 + 视频工作室）。"""
    return FileResponse(
        ROOT / "app" / "static" / "vue" / "index.html",
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


@app.get("/classic")
@app.get("/classic/")
def classic_index() -> FileResponse:
    """旧 HTML 书桌备份（非默认入口）。"""
    return FileResponse(
        ROOT / "app" / "static" / "index.html",
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


@app.get("/video-vue")
@app.get("/video-vue/")
def video_vue_index() -> FileResponse:
    """兼容旧入口：统一进 Vue 整站（带 id 时跳视频路由）。"""
    return FileResponse(
        ROOT / "app" / "static" / "vue" / "index.html",
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


@app.get("/api/settings")
def get_settings() -> dict:
    return store.load_settings()


@app.put("/api/settings")
def put_settings(body: SettingsIn) -> dict:
    payload = body.model_dump()
    # 防御：把明显像「章数」的值误写入字数字段时，直接中文拒绝（不落盘）
    wpc = payload.get("words_per_chapter")
    if wpc is not None and isinstance(wpc, int) and 1 <= wpc < 800:
        raise HTTPException(
            status_code=422,
            detail=(
                f"「每章字数」不能是 {wpc}（这像是章数）。"
                "请填每章正文目标字数，范围 800～5000，默认 1800；章数请改「全书目标」或「连写章数」。"
            ),
        )
    return store.save_settings(payload)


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
    store.ensure_consult_agents()
    return store.get_or_create_active_chat()


@app.get("/api/chat/agents")
def list_chat_agents() -> dict:
    return store.list_consult_agents()


@app.post("/api/chat/agents")
def create_chat_agent(body: ConsultAgentCreateIn) -> dict:
    name = (body.name or "").strip()
    template = (body.template or "custom").strip() or "custom"
    # template agents may omit name → store fills default_name
    if not name and template == "custom":
        raise HTTPException(status_code=400, detail="先给 Agent 起个名字")
    return store.create_consult_agent(name, template=template)


@app.get("/api/chat/agents/templates")
def list_chat_agent_templates() -> dict:
    return {"templates": store.list_consult_agent_templates()}


@app.post("/api/chat/agents/select")
def select_chat_agent(body: ConsultAgentSelectIn) -> dict:
    agent_id = (body.id or "").strip()
    if not agent_id:
        raise HTTPException(status_code=400, detail="缺少 Agent id")
    try:
        return store.select_consult_agent(agent_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Agent 不存在") from exc


@app.post("/api/chat/draft/pick")
def pick_research_card(body: ChatDraftPickIn) -> dict:
    """点选检索卡片 → 写入对话设定/选材。"""
    try:
        return store.pick_research_into_draft(
            title=body.title or "",
            snippet=body.snippet or "",
            url=body.url or "",
            source=body.source or "",
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/chat/flow/confirm")
def confirm_consult_flow_api(body: ChatFlowConfirmIn) -> dict:
    """短剧确认流：选材 → 设定 → 大纲。"""
    try:
        return store.confirm_consult_flow(body.step or "", text=body.text or "")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/chat/new")
def new_chat() -> dict:
    store.ensure_consult_agents()
    return store.new_chat()


@app.post("/api/chat/message")
def chat_message(body: ChatMessageIn) -> dict:
    chat = store.get_or_create_active_chat()
    images = [img.model_dump() for img in (body.images or []) if (img.data or "").strip()]
    try:
        return engine.chat_reply(chat["id"], body.message or "", images=images)
    except (LLMError, RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc


@app.post("/api/chat/message/stream")
def chat_message_stream(body: ChatMessageIn) -> StreamingResponse:
    """SSE: meta → token* → done|error. Frontend renders tokens as they arrive."""
    chat = store.get_or_create_active_chat()
    chat_id = chat["id"]
    message = body.message or ""
    images = [img.model_dump() for img in (body.images or []) if (img.data or "").strip()]

    def generate():
        try:
            # Immediate SSE comment so proxies/UI don't buffer an empty body
            yield ": open\n\n"
            for evt in engine.chat_reply_stream(chat_id, message, images=images):
                yield f"data: {json.dumps(evt, ensure_ascii=False)}\n\n"
                # Keepalive comment after typing/ping keeps intermediate flush alive
                if (evt or {}).get("event") in {"typing", "ping"}:
                    yield ": ka\n\n"
        except Exception as exc:  # noqa: BLE001
            yield f"data: {json.dumps({'event': 'error', 'message': str(exc)[:200]}, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream; charset=utf-8",
        headers={
            "Cache-Control": "no-cache, no-store",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
            "Content-Type": "text/event-stream; charset=utf-8",
        },
    )


@app.get("/api/chat/attachments/{chat_id}/{filename}")
def chat_attachment(chat_id: str, filename: str) -> FileResponse:
    try:
        path = store.resolve_chat_attachment(chat_id, filename)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="附件不存在") from exc
    mime = "application/octet-stream"
    lower = filename.lower()
    if lower.endswith(".png"):
        mime = "image/png"
    elif lower.endswith(".jpg") or lower.endswith(".jpeg"):
        mime = "image/jpeg"
    elif lower.endswith(".webp"):
        mime = "image/webp"
    elif lower.endswith(".gif"):
        mime = "image/gif"
    return FileResponse(path, media_type=mime, headers={"Cache-Control": "public, max-age=86400"})


@app.post("/api/chat/create-novel")
def create_novel_from_chat(body: CreateFromChatIn = CreateFromChatIn()) -> dict:
    chat = store.get_or_create_active_chat()
    try:
        return engine.create_novel_from_chat(chat["id"], format=body.format or "serial")
    except (LLMError, RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels")
def create_novel(body: NovelIn) -> dict:
    if not body.topic.strip():
        raise HTTPException(status_code=400, detail="先写一个主题。")
    payload = body.model_dump()
    # Prefer panel-configured default chapter length when client left the stock default.
    from app.fanqie_rules import as_int

    cfg_wpc = as_int((store.load_settings() or {}).get("words_per_chapter"), 1800)
    if as_int(payload.get("words_per_chapter"), 0) in {0, 1800} and cfg_wpc >= 800:
        payload["words_per_chapter"] = cfg_wpc
    return store.create_novel(payload)


class NovelDeleteIn(BaseModel):
    confirm: str = ""  # 必须为「删除本书」


@app.post("/api/novels/{novel_id}/delete")
def delete_novel(novel_id: str, body: NovelDeleteIn) -> dict:
    """删除整本书：正文/章节 + video 产物（须二次确认语）。"""
    if (body.confirm or "").strip() != "删除本书":
        raise HTTPException(status_code=400, detail='请传 confirm="删除本书" 以二次确认')
    try:
        store.load_novel(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    # 先强制停视频/写作任务再删盘（不挂死在 LLM 锁上）
    _force_stop_video_jobs(novel_id, wait_s=1.5, bump_wipe=True, clear_run=True)
    try:
        out = store.delete_novel(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"删除失败：{exc}") from exc
    runlog.log(f"已删除本书 {novel_id} · 视频={'已清' if out.get('deleted_video') else '无'}", kind="system")
    return out


@app.get("/api/novels/{novel_id}")
def get_novel(novel_id: str) -> dict:
    try:
        novel = store.load_novel(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    meta = novel.get("meta") or {}
    fmt = str(meta.get("format") or "").lower()
    if fmt in {"short", "short_story", "短篇"}:
        from app.fanqie_rules import as_int

        ch_n = len(novel.get("chapters") or [])
        g0 = as_int((novel.get("run") or {}).get("goal_chapters"), 0)
        tc = as_int(meta.get("target_chapters"), 0) or as_int(meta.get("book_chapters"), 0)
        if ch_n < 4 or g0 < 4 or tc < 4:
            try:
                novel = engine.sync_short_story_scale(novel_id, expand_chapters=True)
            except Exception:
                pass
    # Attach job_alive; clear zombie video run left by panel restart.
    run = dict(novel.get("run") or {})
    alive = _job_alive(novel_id)
    task = str(run.get("task") or "")
    agent = str(run.get("agent") or "")
    videoish = task == "video_pipeline" or agent.startswith("video_") or str(run.get("step") or "") in {
        "outline",
        "awaiting_outline_review",
        "awaiting_parse",
        "densify",
        "awaiting_script_review",
        "crew",
        "queue",
    }
    if not alive and videoish and run.get("status") in {"running", "purifying", "densifying"}:
        run["status"] = "idle"
        run["interrupted"] = True
        run["message"] = run.get("message") or "视频任务已结束（进程不在）"
        novel["run"] = run
        try:
            store.save_novel(novel)
        except Exception:
            pass
    run["job_alive"] = alive
    novel["run"] = run
    return novel


@app.put("/api/novels/{novel_id}")
def patch_novel(novel_id: str, body: NovelPatch) -> dict:
    try:
        return engine.orch.tools.call("patch_novel_fields", novel_id=novel_id, patch=body.model_dump())
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc


@app.post("/api/novels/{novel_id}/title")
def set_or_rename_title(novel_id: str, body: TitleIn) -> dict:
    """手动改书名，或 AI 快捷改名（ai=true）。"""
    try:
        if body.ai:
            return engine.rename_title_ai(novel_id, note=body.note or "", apply=body.apply)
        title = (body.title or "").strip()
        if not title:
            raise HTTPException(status_code=400, detail="请填写书名，或设 ai=true 让模型起名")
        novel = engine.set_title(novel_id, title)
        return {
            "id": novel_id,
            "title": (novel.get("meta") or {}).get("title") or title,
            "applied": True,
            "alternatives": [],
            "rationale": "",
            "novel": novel,
        }
    except HTTPException:
        raise
    except (LLMError, RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/idea")
def idea(novel_id: str, body: NoteIn = None) -> dict:  # type: ignore[assignment]
    try:
        note = (body.note if body else "") or ""
        return engine.analyze_idea(novel_id, note=note)
    except (LLMError, RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/architecture")
def architecture(novel_id: str) -> dict:
    try:
        return engine.generate_architecture(novel_id)
    except (LLMError, RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/short-plan")
def short_plan(novel_id: str) -> dict:
    """刷新短篇设定/分章规划（不写正文），并抬升目标章数 ≥4。"""
    try:
        return engine.plan_short_story(novel_id)
    except (LLMError, RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/short-expand")
def short_expand(novel_id: str) -> dict:
    """一键：把已有短篇目标抬到 ≥4 章并扩细纲、同步 run.goal（不强制调 LLM 重写设定）。"""
    try:
        return engine.sync_short_story_scale(novel_id, expand_chapters=True)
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
        from app.quality import count_chars

        live["text_preview"] = text[:2400]
        live["text_chars"] = count_chars(text)
        live["full_available"] = True
    recent = []
    from app.quality import count_chars as _count_chars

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
                "chars": _count_chars(body),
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
    # 已有短篇若仍 1/1：自动抬目标 ≥4 并同步 run.goal（扩章壳，不重写正文）
    from app.fanqie_rules import as_int

    meta0 = novel.get("meta") or {}
    fmt0 = str(meta0.get("format") or "").lower()
    if fmt0 in {"short", "short_story", "短篇"}:
        ch_n = len(novel.get("chapters") or [])
        g0 = as_int((novel.get("run") or {}).get("goal_chapters"), 0)
        tc0 = as_int(meta0.get("target_chapters"), 0) or as_int(meta0.get("book_chapters"), 0)
        if ch_n < 4 or g0 < 4 or tc0 < 4:
            try:
                novel = engine.sync_short_story_scale(novel_id, expand_chapters=True)
            except Exception:
                pass
    run = dict(novel.get("run") or {})
    alive = _job_alive(novel_id)
    committed = sum(1 for ch in novel.get("chapters") or [] if ch.get("status") == "committed")
    drafted = sum(1 for ch in novel.get("chapters") or [] if ch.get("text") or ch.get("draft"))
    task = str(run.get("task") or "")
    goal = as_int(run.get("goal_chapters"), 0)
    done = as_int(run.get("done"), 0)
    step = str(run.get("step") or "")
    # Heal stale "running" left by process restart / crashed worker.
    # 若进度已达目标或已是完成态步骤，收成 idle，不要误报「进程退出」。
    done_steps = {
        "done",
        "book_done",
        "short_done",
        "idle",
        "review_done",
        "rewrite_done",
        "rewrite_all_done",
    }
    if run.get("status") == "running" and not alive:
        finished = (
            (goal > 0 and done >= goal)
            or step in done_steps
            or (task == "write_book" and goal > 0 and committed >= goal)
            or (task == "short_story" and goal > 0 and done >= goal and committed >= goal)
        )
        if finished:
            run["status"] = "idle"
            run["error"] = ""
            run["interrupted"] = False
            run["message"] = run.get("message") or "已完成"
        else:
            run["status"] = "error"
            run["error"] = (
                run.get("error")
                or "写作进程不在运行（多半是面板刚重启）。进度已保留，请点「续写」接着写，不要从头开。"
            )
            run["message"] = run["error"]
            run["interrupted"] = True
        novel["run"] = run
        try:
            store.save_novel(novel)
        except Exception:
            pass
    run["job_alive"] = alive
    err = str(run.get("error") or "")
    # Only mark interrupted for real worker death / restart — not review soft-fails.
    interrupted = bool(run.get("interrupted")) or (
        (
            "中断" in err
            or "服务重启" in err
            or "进程退出" in err
            or "进程不在运行" in err
            or "续写继续" in err
            or "点「续写」" in err
        )
        and "审校" not in err
        and "章长" not in err
        and run.get("status") == "error"
    )
    # Frontend used to compare goal vs committed (wrong for auto_run batch goals).
    # 已完成的短篇/审查不要一直挂「可续写」；仅未完成或真中断才提示。
    unfinished_short = task == "short_story" and step not in done_steps and (
        goal == 0 or done < goal or committed < max(goal, 1)
    )
    unfinished_review = task in {"rewrite_range", "review_range"} and step not in done_steps
    unfinished_rewrite_all = (
        task == "rewrite_all"
        and step not in done_steps
        and goal > 0
        and done < goal
    )
    can_resume = (not alive) and run.get("status") in {"error", "idle"} and (
        interrupted
        or (task == "auto_run" and goal > 0 and done < goal)
        or (task == "write_book" and goal > 0 and committed < max(goal, committed + 1))
        or unfinished_short
        or unfinished_review
        or unfinished_rewrite_all
        or bool(run.get("can_resume") and unfinished_rewrite_all)
    )
    run["interrupted"] = interrupted and not alive
    run["can_resume"] = bool(can_resume)
    payload = _chapter_live_payload(novel, run)
    stream_tail = runlog.read_from(novel_id, max(0, runlog.latest_seq(novel_id) - 120))
    control = CONTROL.snapshot(novel_id)
    from app.quality import chapter_body_chars, chapter_length_report, target_words_per_chapter

    chapter_index = []
    for ch in novel.get("chapters") or []:
        num = int(ch.get("number") or 0)
        if num <= 0:
            continue
        length = chapter_length_report(novel, ch)
        chapter_index.append(
            {
                "number": num,
                "title": ch.get("title") or "",
                "status": ch.get("status") or "",
                "chars": length["chars"],
                "target": length["target"],
                "floor": length["floor"],
                "length_ok": length["ok"],
                "length_summary": length.get("summary") or "",
                "summary": (ch.get("summary") or "")[:120],
            }
        )
    return {
        "id": novel_id,
        "title": (novel.get("meta") or {}).get("title") or "",
        "run": {**run, "live": payload["live"], "outputs": payload["outputs"], "events": payload["events"]},
        "live": payload["live"],
        "current_chapter": payload["current_chapter"],
        "recent_chapters": payload["recent_chapters"],
        "chapter_index": chapter_index,
        "outputs": payload["outputs"],
        "events": payload["events"],
        "stream": stream_tail,
        "stream_seq": runlog.latest_seq(novel_id),
        "control": control,
        "can_resume": can_resume,
        "stats": {
            "chapters": len(novel.get("chapters") or []),
            "committed": committed,
            "drafted": drafted,
            "words": sum(
                chapter_body_chars(ch) for ch in (novel.get("chapters") or [])
            ),
            "words_per_chapter": as_int(
                run.get("words_per_chapter"), 0
            )
            or as_int(target_words_per_chapter(novel), 0),
            "words_goal": as_int(run.get("words_goal"), 0),
            "suggested_goal": max(committed + 1, as_int((run.get("goal_chapters") or 0), 0)),
        },
        "updated_at": novel.get("updated_at"),
    }


@app.post("/api/novels/{novel_id}/job-control")
def job_control(novel_id: str, body: JobControlIn) -> dict:
    try:
        novel = store.load_novel(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    action = (body.action or "").strip().lower()
    if action == "pause":
        state = CONTROL.set_pause(novel_id, True)
        runlog.log("收到暂停指令", kind="system")
    elif action == "resume":
        # If worker is dead, "继续/续写" must re-launch the last writing job — not only clear pause.
        if not _job_alive(novel_id):
            run = dict(novel.get("run") or {})
            task = str(run.get("task") or "")
            note = str(run.get("note") or "")
            auto_commit = bool(run.get("auto_commit", True))
            err = str(run.get("error") or "")
            interrupted = bool(run.get("interrupted")) or ("中断" in err) or ("续写继续" in err)
            status = str(run.get("status") or "")
            should_relaunch = interrupted or status in {"error", "idle"}

            def _relaunch(worker) -> dict:
                runlog.log(f"续写：重新拉起任务 task={task or 'write_book'}", kind="system")
                # clear interrupt mark before start
                run["error"] = ""
                run["interrupted"] = False
                run["can_resume"] = False
                run["status"] = "running"
                run["message"] = "续写启动中…"
                novel["run"] = run
                try:
                    store.save_novel(novel)
                except Exception:
                    pass
                _start_background(novel_id, worker)
                started = _wait_run_started(novel_id)
                return {
                    "id": novel_id,
                    "control": CONTROL.snapshot(novel_id),
                    "job_alive": _job_alive(novel_id),
                    "relaunched": True,
                    "run": started.get("run") or started,
                    "message": (started.get("run") or started).get("message") or "续写已启动",
                }

            if should_relaunch and task == "auto_run":
                return _relaunch(
                    lambda: engine.auto_run(
                        novel_id,
                        count=as_int(run.get("goal_chapters"), 3),
                        note=note,
                        auto_commit=auto_commit,
                        outline_count=1,
                        resume=True,
                    )
                )
            if should_relaunch and task == "write_book":
                committed = sum(
                    1 for ch in novel.get("chapters") or [] if ch.get("status") == "committed"
                )
                target = max(as_int(run.get("goal_chapters"), 0), committed + 1)

                def worker() -> None:
                    engine.write_book(
                        novel_id,
                        target_chapters=target,
                        note=note,
                        auto_commit=True,
                        outline_count=1,
                        resume=True,
                    )

                return _relaunch(worker)
            if should_relaunch and task == "short_story":
                return _relaunch(
                    lambda: engine.write_short_story(novel_id, note=note, auto_commit=True)
                )
            if should_relaunch and task == "review_range":
                start = run.get("review_start")
                end = run.get("review_end")
                auto_fix = run.get("review_auto_fix", True)
                return _relaunch(
                    lambda: engine.review_range(
                        novel_id, start=start, end=end, auto_fix=bool(auto_fix)
                    )
                )
            if should_relaunch and task == "rewrite_all":
                soft_skip = bool(run.get("soft_skip", True))
                return _relaunch(
                    lambda: engine.rewrite_all(
                        novel_id,
                        note=note,
                        resume=True,
                        soft_skip=soft_skip,
                    )
                )
            if should_relaunch and not task:
                # Unknown interrupted job → continue as write_book one chapter ahead
                committed = sum(
                    1 for ch in novel.get("chapters") or [] if ch.get("status") == "committed"
                )

                def worker() -> None:
                    engine.write_book(
                        novel_id,
                        target_chapters=committed + 1,
                        note=note,
                        auto_commit=True,
                        outline_count=1,
                        resume=True,
                    )

                return _relaunch(worker)
            # No relaunch path: just clear pause flag for a live/paused job that isn't dead
            state = CONTROL.set_pause(novel_id, False)
            runlog.log("收到继续指令（无后台任务可拉起，仅清除暂停）", kind="system")
            return {
                "id": novel_id,
                "control": state,
                "job_alive": False,
                "relaunched": False,
                "detail": "没有可续写的中断任务，请用工具栏「一键写书/连写」重新开始。",
            }
        state = CONTROL.set_pause(novel_id, False)
        runlog.log("收到继续指令", kind="system")
    elif action == "stop":
        forced = _force_stop_video_jobs(novel_id, wait_s=1.5)
        state = forced.get("control") or CONTROL.snapshot(novel_id)
        runlog.log(
            "收到停止指令"
            + (" · 已强制脱离卡住任务" if forced.get("detached") else ""),
            kind="system",
        )
        return {
            "id": novel_id,
            "control": state,
            "job_alive": bool(forced.get("job_alive")),
            "detached": bool(forced.get("detached")),
            "relaunched": False,
        }
    elif action == "skip":
        state = CONTROL.request_skip(novel_id)
        runlog.log("收到跳过当前章指令", kind="system")
    else:
        raise HTTPException(status_code=400, detail="action 只能是 pause/resume/stop/skip")
    return {"id": novel_id, "control": state, "job_alive": _job_alive(novel_id), "relaunched": False}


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


@app.post("/api/novels/{novel_id}/rewrite-all")
def rewrite_all(novel_id: str, body: RewriteAllIn = None) -> dict:  # type: ignore[assignment]
    if body is None:
        body = RewriteAllIn()
    try:
        store.load_novel(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc

    def worker() -> None:
        engine.rewrite_all(
            novel_id,
            note=body.note,
            resume=body.resume,
            soft_skip=body.soft_skip,
            rounds=body.rounds,
        )

    _start_background(novel_id, worker)
    return _wait_run_started(novel_id)


@app.post("/api/novels/{novel_id}/review-range")
def review_range(novel_id: str, body: ReviewRangeIn) -> dict:
    try:
        store.load_novel(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc

    def worker() -> None:
        engine.review_range(
            novel_id,
            start=body.start,
            end=body.end,
            auto_fix=body.auto_fix,
            fix_rounds=body.fix_rounds,
            recheck=body.recheck,
        )

    _start_background(novel_id, worker)
    return _wait_run_started(novel_id)


@app.post("/api/novels/{novel_id}/short-story")
def write_short_story(novel_id: str, body: ShortStoryIn) -> dict:
    try:
        store.load_novel(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc

    def worker() -> None:
        engine.write_short_story(novel_id, note=body.note, auto_commit=body.auto_commit)

    _start_background(novel_id, worker)
    return _wait_run_started(novel_id)


@app.get("/api/novels/{novel_id}/fanqie/checklist")
def fanqie_checklist(novel_id: str) -> dict:
    try:
        return engine.fanqie_checklist(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc


@app.post("/api/novels/{novel_id}/fanqie/export")
def fanqie_export(novel_id: str) -> dict:
    try:
        return engine.export_fanqie(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc


@app.get("/api/novels/{novel_id}/fanqie/export.zip")
def fanqie_export_zip(novel_id: str) -> FileResponse:
    try:
        result = engine.export_fanqie(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    path = Path(result["zip"])
    return FileResponse(
        path,
        media_type="application/zip",
        filename=path.name,
    )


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


# --- video studio (short_story only) ---


@app.get("/api/novels/{novel_id}/video")
def video_status(
    novel_id: str,
    view: str = "shell",
    ep: int | None = None,
) -> dict:
    try:
        store.load_novel(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    alive = _job_alive(novel_id)
    if not alive:
        try:
            video_pipe.heal_stale_active_status(novel_id)
        except Exception:
            pass
        # 队列未跑完但后台线程已死（重启/崩线程）→ 自动重踢 drain
        if _maybe_redrain_stalled_video_queue(novel_id):
            alive = True
    data = video_pipe.status(novel_id, view=view or "shell", detail_ep=ep)
    data["job_alive"] = _job_alive(novel_id)
    return data


@app.get("/api/novels/{novel_id}/video/episode/{ep}")
def video_episode_detail(novel_id: str, ep: int) -> dict:
    """Lazy-load one episode's clips/prompts (keeps /video shell payloads small)."""
    try:
        store.load_novel(novel_id)
        data = video_pipe.episode_detail(novel_id, ep=ep)
        data["job_alive"] = _job_alive(novel_id)
        return data
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except (RuntimeError, ValueError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/video/open")
def video_open(novel_id: str) -> dict:
    try:
        return video_pipe.create_or_open(novel_id)
    except (RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc


class VideoFullRepurifyIn(BaseModel):
    confirm: str = ""  # 必须为「全部重新提纯」
    keep_library: bool = False  # False=连定妆/场景库一起清（默认）
    run_director: bool = False  # 清空后立刻跑分集规划
    episode_count: int | None = None
    episode_min: int | None = None
    note: str = ""
    parse_episodes: list[int] | None = None  # 可选；阶段 A 不强制
    aspect: str | None = None
    style: str | None = None
    resolution: str | None = None
    video_kind: str | None = None
    portrait_mode: str | None = None


@app.post("/api/novels/{novel_id}/video/full-repurify")
def video_full_repurify(novel_id: str, body: VideoFullRepurifyIn) -> dict:
    """全部重新提纯：清规划/分镜成片/任务/定妆与素材库（保留正文）；可带新集数/风格再开跑。"""
    try:
        store.load_novel(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc

    # 强制停后台再删盘：不挂死等 LLM/锁；job_alive 立刻翻 false
    forced = _force_stop_video_jobs(novel_id, wait_s=1.2, bump_wipe=True, clear_run=True)

    try:
        out = video_pipe.full_repurify(
            novel_id,
            confirm=body.confirm or "",
            keep_library=bool(body.keep_library),
            episode_count=body.episode_count,
            episode_min=body.episode_min,
            aspect=body.aspect,
            style=body.style,
            resolution=body.resolution,
            video_kind=body.video_kind,
            portrait_mode=body.portrait_mode,
            director_note=body.note or "",
        )
    except (RuntimeError, ValueError) as exc:
        raise _fail(exc) from exc

    if not body.run_director:
        return {
            **out,
            "job_alive": _job_alive(novel_id),
            "detached": bool(forced.get("detached")),
        }

    if _job_alive(novel_id):
        # 再强拆一次后仍活着才 409（理论上 detach 后不应发生）
        _force_stop_video_jobs(novel_id, wait_s=0.4)
        if _job_alive(novel_id):
            raise HTTPException(
                status_code=409,
                detail="清空已完成，但旧任务尚未退出；请稍后手动点「分集规划」。",
            )

    ep_n = body.episode_count
    ep_sec = None
    if body.episode_min is not None:
        ep_sec = int(body.episode_min) * 60
    note = body.note or ""
    parse_eps = [int(x) for x in (body.parse_episodes or []) if int(x) > 0] or None

    # 立刻点亮 A·分集规划（status=purifying · 进度归位），再开导演线程
    try:
        armed = video_pipe.arm_outline_purify(
            novel_id, message="全部重新提纯 · A·分集规划启动…"
        )
        out = {**out, "project": armed, "status": "purifying"}
    except Exception as exc:
        runlog.log(f"武装分集规划进度失败：{exc}", kind="warn")

    def worker() -> None:
        try:
            video_pipe.run_director(
                novel_id,
                episode_count=ep_n,
                episode_sec=ep_sec,
                note=note,
                parse_episodes=parse_eps,
            )
        except StopJob:
            runlog.log("视频队列已停止", kind="system")

    _start_background(novel_id, worker)
    return {**out, "run_director": True, "draining": True, **_wait_run_started(novel_id)}


@app.post("/api/novels/{novel_id}/video/plan")
def video_plan(novel_id: str, body: VideoPlanIn = VideoPlanIn()) -> dict:
    """Save episode_count + per-episode minutes + polish (BGM/字幕); total = count × minutes."""
    try:
        store.load_novel(novel_id)
        polish = None
        if any(
            x is not None
            for x in (body.bgm_enabled, body.bgm_volume, body.sfx_enabled, body.sfx_volume, body.subtitle_preset)
        ):
            polish = {
                "bgm_enabled": body.bgm_enabled,
                "bgm_volume": body.bgm_volume,
                "sfx_enabled": body.sfx_enabled,
                "sfx_volume": body.sfx_volume,
                "subtitle_preset": body.subtitle_preset,
            }
            polish = {k: v for k, v in polish.items() if v is not None}
        return video_pipe.update_plan(
            novel_id,
            episode_count=body.episode_count,
            episode_min=body.episode_min,
            episode_sec=body.episode_sec,
            polish=polish,
            aspect=body.aspect,
            style=body.style,
            resolution=body.resolution,
            video_kind=body.video_kind,
            portrait_mode=body.portrait_mode,
        )
    except (RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/video/director")
def video_director(novel_id: str, body: VideoDirectorIn = VideoDirectorIn()) -> dict:
    """阶段 A：编剧+导演分集规划（不要求 parse）。"""
    try:
        store.load_novel(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc

    parse_eps = [int(x) for x in (body.parse_episodes or []) if int(x) > 0] or None

    def worker() -> None:
        ep_sec = body.episode_sec
        if body.episode_min is not None:
            ep_sec = int(body.episode_min) * 60
        video_pipe.run_director(
            novel_id,
            episode_count=body.episode_count,
            episode_sec=ep_sec,
            clip_sec=body.clip_sec,
            note=body.note or "",
            parse_episodes=parse_eps,
        )

    _start_background(novel_id, worker)
    return _wait_run_started(novel_id)


@app.post("/api/novels/{novel_id}/video/confirm-outline")
def video_confirm_outline(novel_id: str, body: VideoOutlineConfirmIn) -> dict:
    """确认阶段 A 分集大纲。"""
    try:
        store.load_novel(novel_id)
        return video_pipe.confirm_outline(
            novel_id, accepted=bool(body.accepted), notes=body.notes or ""
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except (RuntimeError, ValueError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/video/densify")
def video_densify(novel_id: str, body: VideoDensifyIn = VideoDensifyIn()) -> dict:
    """阶段 B：切片 Agent 对勾选集 densify。"""
    try:
        store.load_novel(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc

    parse_eps = [int(x) for x in (body.parse_episodes or []) if int(x) > 0]
    if not parse_eps:
        raise HTTPException(status_code=400, detail="请先勾选解析范围（至少 1 集）再做分片分析")

    def worker() -> None:
        video_pipe.densify_parse(
            novel_id,
            parse_episodes=parse_eps,
            note=body.note or "",
            clip_sec=body.clip_sec,
        )

    _start_background(novel_id, worker)
    return _wait_run_started(novel_id)


@app.post("/api/novels/{novel_id}/video/confirm")
def video_confirm(novel_id: str, body: VideoConfirmIn) -> dict:
    try:
        store.load_novel(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc

    if not body.accepted:
        try:
            return video_pipe.confirm_script(
                novel_id,
                accepted=False,
                notes=body.notes,
            )
        except (RuntimeError, FileNotFoundError) as exc:
            raise _fail(exc) from exc

    def worker() -> None:
        video_pipe.confirm_script(
            novel_id,
            accepted=True,
            total_sec=body.total_sec,
            episode_count=body.episode_count,
            aspect=body.aspect,
            resolution=body.resolution,
            style=body.style,
            video_kind=body.video_kind,
            portrait_mode=body.portrait_mode,
            parse_episodes=body.parse_episodes,
            notes=body.notes,
        )

    _start_background(novel_id, worker)
    return _wait_run_started(novel_id)


@app.post("/api/novels/{novel_id}/video/sync-episodes")
def video_sync_episodes(novel_id: str, force: bool = False) -> dict:
    """Rebuild episode shells from screenplay (定妆/BG 保留)."""
    try:
        store.load_novel(novel_id)
        return video_pipe.sync_episodes_from_screenplay(novel_id, force=force)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except (RuntimeError, ValueError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/video/heal-clips")
def video_heal_clips(novel_id: str, ep: int | None = None) -> dict:
    """Expand scenes→clips (一场≥1片) and resync episode list."""
    try:
        store.load_novel(novel_id)
        return video_pipe.heal_episode_clips(novel_id, ep=ep)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except (RuntimeError, ValueError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/video/generate-episode")
def video_generate_episode(novel_id: str, body: VideoGenerateEpisodeIn) -> dict:
    """Enqueue one episode and optionally drain queue (一键生成本集)."""
    try:
        store.load_novel(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc

    try:
        video_pipe.generate_episode(novel_id, ep=body.ep, force=body.force)
    except (RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc

    if not body.drain:
        return video_pipe.status(novel_id)

    def worker() -> None:
        try:
            video_pipe.drain_queue(novel_id)
        except StopJob:
            runlog.log("视频队列已停止", kind="system")

    _start_background(novel_id, worker)
    return _wait_run_started(novel_id)


@app.post("/api/novels/{novel_id}/video/queue")
def video_queue(novel_id: str, body: VideoQueueIn) -> dict:
    try:
        store.load_novel(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc

    if body.drain:

        def worker() -> None:
            try:
                video_pipe.drain_queue(novel_id)
            except StopJob:
                runlog.log("视频队列已停止", kind="system")

        _start_background(novel_id, worker)
        return _wait_run_started(novel_id)

    try:
        proj = video_pipe.process_queue(novel_id, max_steps=body.max_steps)
        return {"project": proj, "progress": proj and video_pipe.status(novel_id).get("progress")}
    except (RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/video/retry")
def video_retry(novel_id: str, body: VideoRetryIn) -> dict:
    """Enqueue clip rework from from_step and auto-drain (避免只入队 0% 卡住)."""
    try:
        store.load_novel(novel_id)
        video_pipe.retry_clip(
            novel_id,
            ep=body.ep,
            clip_id=body.clip_id,
            from_step=body.from_step,
            note=body.note or "",
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except (RuntimeError, ValueError) as exc:
        raise _fail(exc) from exc

    if _job_alive(novel_id):
        return video_pipe.status(novel_id)

    def worker() -> None:
        try:
            video_pipe.drain_queue(novel_id)
        except StopJob:
            runlog.log("视频队列已停止", kind="system")
        except Exception as exc:
            runlog.log(f"视频队列 drain 失败：{exc}", kind="error")
            try:
                video_pipe._set_run(  # noqa: SLF001
                    novel_id,
                    status="error",
                    step="queue",
                    message=str(exc),
                    error=str(exc),
                )
            except Exception:
                pass

    _start_background(novel_id, worker)
    return _wait_run_started(novel_id)


@app.put("/api/novels/{novel_id}/video/screenplay")
def video_screenplay_save(novel_id: str, body: VideoScreenplayIn) -> dict:
    try:
        store.load_novel(novel_id)
        return video_pipe.save_screenplay(novel_id, body.screenplay)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except (RuntimeError, ValueError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/video/screenplay/clip")
def video_screenplay_clip(novel_id: str, body: VideoScreenplayClipIn) -> dict:
    """Save / rewrite one screenplay clip; optionally regenerate video."""
    try:
        store.load_novel(novel_id)
        return video_pipe.update_screenplay_clip(
            novel_id,
            ep=body.ep,
            clip_id=body.clip_id,
            visual=body.visual,
            dialogue=body.dialogue,
            target_sec=body.target_sec,
            flux_prompt=body.flux_prompt,
            note=body.note or "",
            cast=body.cast,
            location=body.location,
            lip_plan=body.lip_plan,
            locked=body.locked,
            rewrite=body.rewrite,
            expand=body.expand,
            regenerate=body.regenerate,
            from_step=body.from_step or "storyboard",
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except (RuntimeError, ValueError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/video/episode/rewrite")
def video_episode_rewrite(novel_id: str, body: VideoEpisodeRewriteIn) -> dict:
    """Rewrite one episode's screenplay clips (visual + dialogue)."""
    try:
        store.load_novel(novel_id)
        return video_pipe.rewrite_episode(novel_id, ep=body.ep, note=body.note or "")
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except (RuntimeError, ValueError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/video/episode/review")
def video_episode_review(novel_id: str, body: VideoEpisodeReviewIn = VideoEpisodeReviewIn()) -> dict:
    """Review one episode (or all) screenplay quality."""
    try:
        store.load_novel(novel_id)
        if body.all or body.ep is None:
            return video_pipe.review_all_episodes(novel_id, note=body.note or "")
        return video_pipe.review_episode(novel_id, ep=int(body.ep), note=body.note or "")
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except (RuntimeError, ValueError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/video/cast-ref")
def video_cast_ref(novel_id: str, body: VideoCastRefIn) -> dict:
    """Queue character定妆 ref generation (async by default; wait=True for sync)."""
    try:
        store.load_novel(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    try:
        return video_pipe.ensure_cast_refs(
            novel_id,
            name=body.name,
            force=body.force,
            missing_only=body.missing_only if not body.force else False,
            wait=body.wait,
            note=body.note or "",
            slot=body.slot,
            rescan=bool(body.rescan),
        )
    except (RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/video/cast-master-lock")
def video_cast_master_lock(novel_id: str, body: VideoCastMasterLockIn) -> dict:
    """锁定/解锁定妆母版；仅锁定后可进对镜。"""
    try:
        store.load_novel(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    try:
        return video_pipe.set_cast_master_lock(
            novel_id, name=body.name, locked=bool(body.locked)
        )
    except (RuntimeError, FileNotFoundError, ValueError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/video/cast-body-lock")
def video_cast_body_lock(novel_id: str, body: VideoCastBodyLockIn) -> dict:
    """全片共用身高/服装锁（统一或一集一套）；可顺带解锁母版。"""
    try:
        store.load_novel(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    try:
        return video_pipe.update_cast_body_lock(
            novel_id,
            name=body.name,
            height_cm=body.height_cm,
            wardrobe_mode=body.wardrobe_mode,
            wardrobe=body.wardrobe,
            wardrobe_sets=body.wardrobe_sets,
            unlock=bool(body.unlock),
        )
    except (RuntimeError, FileNotFoundError, ValueError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/video/cover-gate")
def video_cover_gate(novel_id: str, body: VideoCoverGateIn) -> dict:
    """Human approve/reject cover before export."""
    try:
        store.load_novel(novel_id)
        return video_pipe.set_cover_gate(novel_id, accepted=body.accepted, notes=body.notes or "")
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except (RuntimeError, ValueError) as exc:
        raise _fail(exc) from exc


class VideoLibrarySelectIn(BaseModel):
    kind: str  # cast | bg | storyboard | bgm
    path: str
    name: str = ""
    ep: int | None = None
    clip_id: str = ""


class VideoLibraryMutateIn(BaseModel):
    kind: str  # cast | bg | storyboard | bgm
    path: str = ""
    name: str = ""
    ep: int | None = None
    clip_id: str = ""
    note: str = ""


class VideoClipBindAssetsIn(BaseModel):
    ep: int
    clip_id: str
    text: str = ""
    apply: bool = True


@app.post("/api/novels/{novel_id}/video/clip/bind-assets")
def video_clip_bind_assets(novel_id: str, body: VideoClipBindAssetsIn) -> dict:
    """选材对镜：检查/写入 face_id + 场景 BG 绑定。"""
    try:
        store.load_novel(novel_id)
        return video_pipe.bind_clip_assets(
            novel_id,
            ep=int(body.ep),
            clip_id=str(body.clip_id or ""),
            text=body.text or None,
            apply=bool(body.apply),
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except (RuntimeError, ValueError) as exc:
        raise _fail(exc) from exc


@app.get("/api/novels/{novel_id}/video/library")
def video_library(novel_id: str) -> dict:
    """素材库：定妆 / 场景BG / 分镜 / BGM。"""
    try:
        store.load_novel(novel_id)
        return video_pipe.list_library(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except (RuntimeError, ValueError) as exc:
        raise _fail(exc) from exc
    except Exception as exc:
        # 空库/半清空态也不应 500；返回空清单便于 UI 继续
        runlog.log(f"素材库列举失败（已降级空库）：{exc}", kind="error")
        return {
            "cast": [],
            "bg": [],
            "storyboard": [],
            "bgm": [],
            "selected": {},
            "counts": {"cast": 0, "bg": 0, "storyboard": 0, "bgm": 0},
            "error": str(exc)[:200],
        }


@app.post("/api/novels/{novel_id}/video/library/select")
def video_library_select(novel_id: str, body: VideoLibrarySelectIn) -> dict:
    try:
        store.load_novel(novel_id)
        return video_pipe.select_library_asset(
            novel_id,
            kind=body.kind,
            path=body.path,
            name=body.name or "",
            ep=body.ep,
            clip_id=body.clip_id or "",
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except (RuntimeError, ValueError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/video/library/delete")
def video_library_delete(novel_id: str, body: VideoLibraryMutateIn) -> dict:
    try:
        store.load_novel(novel_id)
        return video_pipe.delete_library_asset(
            novel_id,
            kind=body.kind,
            path=body.path or "",
            name=body.name or "",
            ep=body.ep,
            clip_id=body.clip_id or "",
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except (RuntimeError, ValueError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/video/library/redraw")
def video_library_redraw(novel_id: str, body: VideoLibraryMutateIn) -> dict:
    """定妆/BG/分镜库卡重绘。分镜会入队并 drain。"""
    try:
        store.load_novel(novel_id)
        out = video_pipe.redraw_library_asset(
            novel_id,
            kind=body.kind,
            path=body.path or "",
            name=body.name or "",
            ep=body.ep,
            clip_id=body.clip_id or "",
            note=body.note or "",
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except (RuntimeError, ValueError) as exc:
        raise _fail(exc) from exc
    # storyboard redraw queues work — kick drain if idle
    if body.kind == "storyboard" and not _job_alive(novel_id):

        def worker() -> None:
            try:
                video_pipe.drain_queue(novel_id)
            except StopJob:
                runlog.log("视频队列已停止", kind="system")

        _start_background(novel_id, worker)
        return {**out, "draining": True}
    return out


@app.post("/api/novels/{novel_id}/video/library/bgm")
def video_library_bgm(novel_id: str) -> dict:
    """生成一条轻底乐并放入素材库。"""
    try:
        store.load_novel(novel_id)
        return video_pipe.ensure_library_bgm(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except (RuntimeError, ValueError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/video/library/ensure-visuals")
def video_library_ensure_visuals(novel_id: str) -> dict:
    """扫全书剧本：缺角色定妆/缺场景 BG 自动补 lock 并生成（anime→Flux）。"""
    try:
        store.load_novel(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc

    def worker() -> None:
        try:
            video_pipe.refill_screenplay_visuals(novel_id, wait=False, auto_lock_ready=True)
        except Exception as exc:
            runlog.log(f"全书补图失败：{exc}", kind="error")

    if _job_alive(novel_id):
        # 已有任务：仍同步跑补图（定妆入队不抢成片锁太久）
        try:
            return video_pipe.refill_screenplay_visuals(
                novel_id, wait=False, auto_lock_ready=True
            )
        except (RuntimeError, ValueError) as exc:
            raise _fail(exc) from exc
    _start_background(novel_id, worker)
    return {"ok": True, "started": True, "message": "已开始按全书清单补齐定妆/场景图"}


@app.get("/api/novels/{novel_id}/video/visual-checklist")
def video_visual_checklist(novel_id: str, refresh: bool = False) -> dict:
    """Durable checklist of cast packs + scene BGs for the full screenplay."""
    try:
        store.load_novel(novel_id)
        if refresh:
            doc = video_pipe.write_visual_checklist(novel_id)
        else:
            from app.video.project import visual_checklist_path

            path = visual_checklist_path(video_pipe._root(), novel_id)  # noqa: SLF001
            if path.is_file():
                doc = json.loads(path.read_text(encoding="utf-8"))
            else:
                doc = video_pipe.write_visual_checklist(novel_id)
        return {"ok": True, "checklist": doc, "path": "docs/visual-checklist.json"}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except (RuntimeError, ValueError, OSError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/video/visual-checklist/refill")
def video_visual_checklist_refill(novel_id: str) -> dict:
    """「补全缺失」：按全书 visual-checklist 扫缺项并生成/锁定。"""
    try:
        store.load_novel(novel_id)
        return video_pipe.refill_screenplay_visuals(
            novel_id, wait=False, auto_lock_ready=True
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except (RuntimeError, ValueError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/video/export")
def video_export(novel_id: str, force: bool = False) -> dict:
    try:
        return video_pipe.export(novel_id, force=force)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到视频项目") from exc
    except RuntimeError as exc:
        raise _fail(exc) from exc


@app.get("/api/novels/{novel_id}/video/export.zip")
def video_export_zip(novel_id: str, force: bool = False) -> FileResponse:
    try:
        result = video_pipe.export(novel_id, force=force)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到视频项目") from exc
    except RuntimeError as exc:
        raise _fail(exc) from exc
    path = Path(result["zip"])
    return FileResponse(path, media_type="application/zip", filename=path.name)


@app.get("/api/novels/{novel_id}/video/asset/{asset_path:path}")
def video_asset(novel_id: str, asset_path: str) -> FileResponse:
    root = (store.root / "novels" / novel_id / "video").resolve()
    target = (root / asset_path).resolve()
    if not str(target).startswith(str(root)) or not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="找不到资源")
    return FileResponse(target)


def serve() -> None:
    import uvicorn

    # 0.0.0.0: allow access from LAN / port-forward; still one worker locally.
    uvicorn.run("app.main:app", host="0.0.0.0", port=8765, reload=False)


if __name__ == "__main__":
    serve()
