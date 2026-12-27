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
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from app import runlog
from app.engine import NovelEngine
from app.jobctl import CONTROL, StopJob
from app.llm import LLMError
from app.store import Store
from app.formats import FORMAT_SHORT_DRAMA, FORMAT_SHORT_STORY, normalize_format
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
    words_per_chapter: int | None = Field(
        default=None,
        ge=800,
        le=5000,
        description="每章正文目标字数（不是章数）",
    )
    auto_commit: bool | None = None
    video_routing: dict | None = None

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


class ChatMessageIn(BaseModel):
    message: str
    agent: str = ""  # @选择 的对话 Agent：advisor(总控) / short_drama / short_story / serial；空则从 @mention 或默认总控
    chat_id: str = ""  # 指定会话（跟当前作品绑定）；空则用活跃会话
    novel_id: str = ""  # 当前作品 id（对话同步 desk/video/卡片；空则用会话已绑定作品）
    selection: dict = Field(default_factory=dict)  # 左侧当前选中项 {kind: chapter|clip|episode, ...}


class ChatStopIn(BaseModel):
    chat_id: str = ""


class ChatStepStopIn(BaseModel):
    chat_id: str = ""
    step_id: str = ""


class ChatConfirmIn(BaseModel):
    confirm_id: str
    decision: str = "confirm"  # confirm | cancel
    chat_id: str = ""


class ChatTaskActionIn(BaseModel):
    chat_id: str = ""
    novel_id: str = ""
    action: str  # pause | resume | skip | stop | retry_failed | clear_queue | refresh
    payload: dict = Field(default_factory=dict)


class ChatLinkIn(BaseModel):
    chat_id: str = ""
    novel_id: str = ""


class ChatVectorSyncIn(BaseModel):
    novel_id: str = ""
    force: bool = False


class CreateFromChatIn(BaseModel):
    format: str = "serial"  # serial | short_story
    chat_id: str = ""


class ProjectProposalIn(BaseModel):
    files: list[dict] = Field(default_factory=list)
    images: list[dict] = Field(default_factory=list)
    text: str = ""
    params: dict = Field(default_factory=dict)
    chat_id: str = ""
    append_messages: bool = True
    retry_stage: str = ""


class ProjectProposalCreateIn(BaseModel):
    proposal_id: str
    project_type: str = ""
    episode_count: int | None = None
    episode_sec: int | None = None
    aspect: str | None = None
    style: str | None = None
    age_split: str | None = None
    title: str | None = None
    confirm_override: bool = False


class VideoConfirmIn(BaseModel):
    accepted: bool = True
    total_sec: int | None = Field(default=None, ge=15, le=7200)
    episode_count: int | None = Field(default=None, ge=1, le=200)
    aspect: str | None = None  # 16:9 | 9:16 | 1:1 | 4:3
    resolution: str | None = None  # 720p | 1080p
    style: str | None = None  # live | 3d | anime | comic | ink
    video_kind: str | None = None  # short_drama | trailer | recap | highlight
    notes: str = ""


class VideoDirectorIn(BaseModel):
    episode_count: int | None = Field(default=None, ge=1, le=200)
    episode_min: int | None = Field(default=None, ge=1, le=10)  # UI minutes → backend *60
    episode_sec: int | None = Field(default=None, ge=30, le=2000)  # legacy; prefer episode_min
    clip_sec: int | None = Field(default=None, ge=3, le=5)  # 单镜 3–5 秒（2 分钟 20–40 条）
    note: str = ""  # optional director opinion fed into导演 Agent


class VideoPlanIn(BaseModel):
    episode_count: int | None = Field(default=None, ge=1, le=200)
    episode_min: int | None = Field(default=None, ge=1, le=10)
    episode_sec: int | None = Field(default=None, ge=30, le=2000)
    director_note: str | None = Field(default=None, max_length=2000)  # 提纯意见（可选）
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
    ep: int = Field(ge=1, le=200)
    force: bool = False  # re-run clips even if already rendered
    drain: bool = True  # start queue after enqueue


class VideoCoverGateIn(BaseModel):
    accepted: bool = True
    notes: str = ""
    force_export: bool = False


class VideoRetryIn(BaseModel):
    ep: int = Field(ge=1, le=32)
    clip_id: str
    from_step: str = "storyboard"
    note: str = ""  # 人工建议，写入 rework_feedback 再重绘/重录


class VideoScreenplayIn(BaseModel):
    screenplay: dict


class VideoScreenplayClipIn(BaseModel):
    ep: int = Field(ge=1, le=200)
    clip_id: str
    visual: str | None = None
    dialogue: str | None = None
    target_sec: float | None = Field(default=None, ge=3, le=5)  # 单镜 3–5 秒
    note: str = ""
    rewrite: bool = False  # LLM rewrite from note
    expand: bool = False  # 扩写视觉+景别+运镜（短提示补强）
    regenerate: bool = False  # enqueue video regen after save/rewrite
    from_step: str = "storyboard"


class VideoEpisodeRewriteIn(BaseModel):
    ep: int = Field(ge=1, le=200)
    note: str = ""  # optional director/user suggestion


class AudienceSimulateIn(BaseModel):
    ep: int | None = Field(default=None, ge=1, le=200)
    chapters: list[int] | None = None
    concurrency: int = Field(default=5, ge=1, le=8)
    batch_size: int = Field(default=10, ge=5, le=10)
    seed: int | None = None
    groups: list[str] | None = None
    leader_only: bool = False
    use_llm: bool = True


class AudienceProfilesIn(BaseModel):
    seed: int | None = None
    force: bool = False


class AudienceRewriteProposeIn(BaseModel):
    target_id: str = ""
    mode: str = ""
    episode: int | None = Field(default=None, ge=1, le=200)
    scene_ids: list[str] | None = None
    shot_id: str | None = None
    chapters: list[int] | None = None
    outline: bool = False
    instruction: str = ""
    voice_only: bool = False


class AudienceRewriteConfirmIn(BaseModel):
    proposal_id: str
    accepted: bool = True
    note: str = ""


class AudienceRewriteOneclickIn(BaseModel):
    max_targets: int = Field(default=5, ge=1, le=10)
    mode: str = ""
    instruction: str = ""
    note: str = ""
    ep: int | None = Field(default=None, ge=1, le=200)
    chapters: list[int] | None = None


class AudienceRecheckIn(BaseModel):
    sample_n: int = Field(default=40, ge=20, le=50)
    seed: int | None = None
    groups: list[str] | None = None
    concurrency: int = Field(default=5, ge=1, le=8)
    use_llm: bool = True


class AudienceRollbackIn(BaseModel):
    version_id: str
    note: str = ""


class AudienceNoteIn(BaseModel):
    note: str = ""


class VideoEpisodeReviewIn(BaseModel):
    ep: int | None = Field(default=None, ge=1, le=200)  # omit = 全集审查
    note: str = ""
    all: bool = False  # True = review every episode


class VideoCastRefIn(BaseModel):
    name: str | None = None  # omit = all characters in locks
    force: bool = False  # True = regenerate even if file exists
    missing_only: bool = True  # when not force, only fill gaps
    wait: bool = False  # True = block until done (scripts/selftest); UI uses async default
    note: str = ""  # optional redraw suggestion fed into image prompt


class VideoCastReviewIn(BaseModel):
    name: str
    approve: bool = True


class VideoSceneRefsIn(BaseModel):
    force: bool = False  # True = regenerate every listed scene
    names: list[str] = []  # non-empty = only redraw these scenes (单卡重绘)


class ShortDramaUpdateIn(BaseModel):
    draft: dict = {}


class EpisodeScriptGenerateIn(BaseModel):
    ep: int = Field(ge=1, le=200)
    note: str = ""
    force: bool = False


class AdaptDramaIn(BaseModel):
    episode_count: int | None = Field(default=None, ge=1, le=200)
    episode_sec: int | None = Field(default=None, ge=30, le=600)
    title: str = ""


class EpisodeScriptConfirmIn(BaseModel):
    ep: int = Field(ge=1, le=200)
    accepted: bool = True
    note: str = ""
    script: dict | None = None


class StoryBibleSaveIn(BaseModel):
    story_bible: dict | None = None
    characters: list[dict] = []
    scenes: list[dict] = []


class StoryBibleSyncIn(BaseModel):
    apply: bool = False  # False = 只校验差异（不落盘）；True = 兼容回填
    resolutions: dict[str, str] = {}  # conflict key -> "use_source"（显式确认才替换）


class StoryBibleStateIn(BaseModel):
    kind: str = "character"  # character | scene
    name: str
    action: str = "append"  # append = 追加动态状态版本；select = 切换生效版本
    version_id: str = ""
    at: str = ""
    label: str = ""
    state: str = ""
    outfit: str = ""
    injury: str = ""
    damage: str = ""
    note: str = ""
    ref_images: list[str] = []
    activate: bool = False
    state_en: str = ""
    outfit_en: str = ""
    injury_en: str = ""
    damage_en: str = ""
    label_en: str = ""
    note_en: str = ""


def _fail(exc: Exception) -> HTTPException:
    return HTTPException(status_code=400, detail=str(exc))


def _reject_short_drama(novel_id: str, action: str) -> None:
    """短剧（short_drama）不走小说逐章正文 / 连写 / 番茄发布 / 全书审校。"""
    try:
        novel = store.load_novel(novel_id)
    except FileNotFoundError:
        return
    fmt = normalize_format((novel.get("meta") or {}).get("format"))
    if fmt == FORMAT_SHORT_DRAMA:
        raise HTTPException(
            status_code=400,
            detail=(
                f"短剧（short_drama）不支持「{action}」：短剧只维护分集底稿与逐场剧本，不写成小说正文；"
                "请在短剧台（视频工作室）编辑短剧底稿与逐场剧本。"
            ),
        )


@app.get("/")
def index() -> FileResponse:
    return FileResponse(
        ROOT / "app" / "static" / "index.html",
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


@app.get("/book/{novel_id}")
def book_route(novel_id: str) -> RedirectResponse:
    """SPA 路径入口：统一转到 hash 路由。"""
    return RedirectResponse(url=f"/#/book/{novel_id}", status_code=302)


@app.get("/book/{novel_id}/desk")
def book_desk_route(novel_id: str) -> RedirectResponse:
    """书桌路由拦截：short_drama 不进写小说书桌，重定向到短剧台短剧底稿页。"""
    try:
        novel = store.load_novel(novel_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="书籍不存在")
    fmt = normalize_format((novel.get("meta") or {}).get("format"))
    if fmt == FORMAT_SHORT_DRAMA:
        return RedirectResponse(
            url=f"/#/book/{novel_id}/video/draft", status_code=302
        )
    return RedirectResponse(url=f"/#/book/{novel_id}", status_code=302)


@app.get("/api/settings")
def get_settings() -> dict:
    from app.video.routing_config import sanitize_video_routing_for_response

    s = store.load_settings()
    s["video_routing"] = sanitize_video_routing_for_response(s.get("video_routing") or {}, data_root=store.root)
    return s


@app.put("/api/settings")
def put_settings(body: SettingsIn) -> dict:
    from app.video.routing_config import sanitize_video_routing_for_response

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
    saved = store.save_settings(payload)
    saved["video_routing"] = sanitize_video_routing_for_response(saved.get("video_routing") or {}, data_root=store.root)
    return saved


@app.get("/api/video-routing")
def get_video_routing() -> dict:
    from app.video.provider_registry import get_routing_runtime
    from app.video.routing_config import sanitize_video_routing_for_response

    s = store.load_settings()
    cfg = sanitize_video_routing_for_response(s.get("video_routing") or {}, data_root=store.root)
    return {"config": cfg, "runtime": get_routing_runtime().get_status_snapshot()}


@app.put("/api/video-routing")
def put_video_routing(body: dict) -> dict:
    from app.video.provider_registry import get_routing_runtime
    from app.video.routing_config import sanitize_video_routing_for_response

    saved = store.save_settings({"video_routing": body})
    cfg = sanitize_video_routing_for_response(saved.get("video_routing") or {}, data_root=store.root)
    return {"config": cfg, "runtime": get_routing_runtime().get_status_snapshot()}


@app.post("/api/video-routing/apis")
def create_video_api(body: dict) -> dict:
    from app.video.routing_config import normalize_video_api, sanitize_video_routing_for_response

    s = store.load_settings()
    vr = dict(s.get("video_routing") or {})
    apis = list(vr.get("video_apis") or [])
    new_api = normalize_video_api(body, index=len(apis) + 1, data_root=store.root, persist_inline_secret=True)
    apis = [a for a in apis if a.get("id") != new_api["id"]]
    apis.append(new_api)
    vr["video_apis"] = apis
    saved = store.save_settings({"video_routing": vr})
    return {"config": sanitize_video_routing_for_response(saved.get("video_routing") or {}, data_root=store.root), "api_id": new_api["id"]}


@app.put("/api/video-routing/apis/{api_id}")
def update_video_api(api_id: str, body: dict) -> dict:
    from app.video.routing_config import normalize_video_api, sanitize_video_routing_for_response

    s = store.load_settings()
    vr = dict(s.get("video_routing") or {})
    apis = list(vr.get("video_apis") or [])
    merged = dict(body or {})
    merged["id"] = api_id
    updated = normalize_video_api(merged, index=len(apis) + 1, data_root=store.root, persist_inline_secret=True)
    found = False
    for i, a in enumerate(apis):
        if a.get("id") == api_id:
            apis[i] = updated
            found = True
            break
    if not found:
        apis.append(updated)
    vr["video_apis"] = apis
    saved = store.save_settings({"video_routing": vr})
    return {"config": sanitize_video_routing_for_response(saved.get("video_routing") or {}, data_root=store.root), "api_id": api_id}


@app.delete("/api/video-routing/apis/{api_id}")
def delete_video_api(api_id: str) -> dict:
    from app.video.routing_config import VideoApiSecretStore, sanitize_video_routing_for_response

    s = store.load_settings()
    vr = dict(s.get("video_routing") or {})
    apis = [a for a in (vr.get("video_apis") or []) if a.get("id") != api_id]
    vr["video_apis"] = apis
    VideoApiSecretStore(store.root).delete_key(api_id)
    saved = store.save_settings({"video_routing": vr})
    return {"config": sanitize_video_routing_for_response(saved.get("video_routing") or {}, data_root=store.root), "deleted": api_id}


@app.post("/api/video-routing/apis/{api_id}/test")
def test_video_api(api_id: str) -> dict:
    from app.video.api_adapters import get_adapter

    s = store.load_settings()
    vr = dict(s.get("video_routing") or {})
    api_cfg = next((a for a in (vr.get("video_apis") or []) if a.get("id") == api_id), None)
    if not api_cfg:
        raise HTTPException(status_code=404, detail=f"未找到视频 API: {api_id}")
    cfg_call = dict(api_cfg)
    cfg_call["_data_root"] = str(store.root)
    adapter = get_adapter(str(api_cfg.get("provider_type") or "generic_async"))
    return adapter.test_connection(cfg_call)


@app.get("/api/video-routing/status")
def get_video_routing_status() -> dict:
    from app.video.provider_registry import get_routing_runtime

    return get_routing_runtime().get_status_snapshot()


@app.post("/api/video-routing/circuit-breakers/reset")
def reset_video_circuit_breakers() -> dict:
    from app.video.provider_registry import get_routing_runtime

    rt = get_routing_runtime()
    rt.reset_circuit_breakers()
    return {"ok": True, "runtime": rt.get_status_snapshot()}


@app.get("/api/models")
def get_models() -> dict:
    try:
        return {"models": engine.llm().list_models()}
    except LLMError as exc:
        raise _fail(exc) from exc


@app.get("/api/bailian/catalog")
def get_bailian_catalog() -> dict:
    """阿里云百炼免费额度多模型目录/路由/额度统计（只读，不含密钥）。"""
    from app import bailian

    return bailian.catalog_snapshot()


@app.get("/api/system/h3")
def system_h3() -> dict:
    """H3 量化权重状态 + 一键把权重挂进 ComfyUI models 目录。

    量化权重在 /data4，ComfyUI 在 /data5，用软链不用拷贝（省 45G）。
    权重没下完时也返回每片的真实百分比，前端不用猜。
    """
    from app.video import h3_comfy, h3_worker

    out: dict = {"quant": h3_comfy.quant_status(), "comfy_online": h3_comfy.comfy_online()}
    try:
        st = h3_worker.ref2va_status()
        out["engine"] = st.get("engine")
        out["ready"] = bool(st.get("ready"))
        out["need_gib"] = round(h3_worker.estimate_ref2va_ram_gib(st), 1)
    except Exception as exc:
        out["ready"] = False
        out["error"] = str(exc)[:200]
    return out


@app.post("/api/system/h3/link-models")
def system_h3_link_models() -> dict:
    """把已下完的量化权重软链进 ComfyUI；下载没完的文件会跳过并说明。"""
    from app.video import h3_comfy

    return h3_comfy.setup_comfy_models()


@app.get("/api/system")
def system_catalog() -> dict:
    return engine.system_catalog()


@app.get("/api/system/memory")
def system_memory() -> dict:
    """内存/swap/显存实况 + H3 成片可行性判定（前端用来提前劝阻）。"""
    from app.video import memguard, h3_worker

    snap = memguard.snapshot()
    info: dict = {"memory": snap}
    try:
        st = h3_worker.ref2va_status()
        need = h3_worker.estimate_ref2va_ram_gib(st)
        quant: dict = {}
        try:
            from app.video import h3_comfy

            q = h3_comfy.quant_status()
            quant = {
                "ready": bool(q.get("ready")),
                "root": q.get("root") or "",
                "have_gib": q.get("have_gib"),
                "missing": q.get("missing") or [],
                "comfy_online": h3_comfy.comfy_online(),
                "files": {
                    role: {
                        "pct": m.get("pct"),
                        "bytes": m.get("bytes"),
                        "want": m.get("want"),
                        "ok": m.get("ok"),
                    }
                    for role, m in (q.get("files") or {}).items()
                },
            }
        except Exception as exc:  # 量化路径坏了不能拖垮整个诊断接口
            quant = {"ready": False, "error": str(exc)[:200]}
        # 量化路径不看主机内存（权重分阶段进显存），只看权重齐不齐 + ComfyUI 在不在
        quant_runnable = bool(quant.get("ready")) and bool(quant.get("comfy_online"))
        info["h3"] = {
            "ready": bool(st.get("ready")),
            "engine": st.get("engine"),
            "quant": st.get("quant", False),
            "need_gib": round(need, 1),
            "runnable": quant_runnable
            or (bool(st.get("ready")) and snap["mem_available_gib"] >= need),
            "quant_runnable": quant_runnable,
            "path": "comfy_quant" if quant_runnable else "diffusers_fp",
            "reason": (
                ""
                if quant_runnable
                else (
                    ""
                    if snap["mem_available_gib"] >= need
                    else f"需要约 {need:.0f}G 可用内存，当前 {snap['mem_available_gib']:.0f}G；"
                    "强行加载会卡死整机"
                )
            ),
            "quant_files": quant,
        }
    except Exception as exc:
        info["h3"] = {"ready": False, "error": str(exc)[:200]}
    return info


def _resume_interrupted_queues() -> None:
    """启动时把「上次被打断」的视频队列接着跑完。

    以前进程被 OOM kill / 手动重启后，队列停在 running_queue，
    界面看着像卡住不动。现在启动就自动续跑（记忆队列游标已在磁盘）。
    """
    try:
        novels = store.list_novels()
    except Exception:
        return
    for n in novels:
        nid = str(n.get("id") or "")
        if not nid:
            continue
        try:
            proj = video_pipe.load_project_public(nid)
        except Exception:
            continue
        if not isinstance(proj, dict):
            continue
        status = str(proj.get("status") or "")
        queue = proj.get("queue") or []
        cursor = int(proj.get("queue_cursor") or 0)
        if status not in {"running_queue", "queued"} or cursor >= len(queue):
            continue
        if _job_alive(nid):
            continue
        runlog.bind(nid)
        runlog.log(
            f"↻ 检测到未完成的视频队列（{cursor}/{len(queue)}），自动续跑",
            kind="system",
        )

        def worker(novel_id: str = nid) -> None:
            try:
                video_pipe.drain_queue(novel_id)
            except StopJob:
                runlog.log("续跑被用户停止", kind="system")
            except Exception as exc:
                runlog.log(f"续跑中止：{exc}", kind="error")

        try:
            _start_background(nid, worker)
        except HTTPException:
            continue
        except Exception:
            continue


@app.on_event("startup")
def _on_startup() -> None:
    threading.Thread(target=_resume_interrupted_queues, name="resume-queues", daemon=True).start()


@app.get("/api/novels")
def list_novels() -> list[dict]:
    items = store.list_novels()
    try:
        from app import chat_tasks

        for item in items:
            try:
                snap = chat_tasks.task_snapshot(store, item.get("id") or "")
                item["task"] = {
                    "status": snap.get("status"),
                    "label": snap.get("status_label"),
                    "percent": snap.get("percent"),
                    "active": snap.get("active"),
                    "current": snap.get("current"),
                    "failed_count": snap.get("failed_count"),
                    "eta_hours": snap.get("eta_hours"),
                    "stage_label": snap.get("stage_label"),
                }
            except Exception:
                item["task"] = {"status": "idle", "label": "空闲", "percent": 0, "active": False}
    except Exception:
        pass
    return items


def _resolve_chat_for_ui(chat_id: str = "") -> dict:
    """按 chat_id 取会话并设为活跃（供切书后对话区/发消息与当前作品对齐）；空或不存在回退活跃会话。"""
    cid = (chat_id or "").strip()
    if cid:
        try:
            chat_obj = store.load_chat(cid)
            store.set_active_chat(cid)
            return chat_obj
        except FileNotFoundError:
            pass
    return store.get_or_create_active_chat()


@app.get("/api/chat")
def get_chat(chat_id: str = "") -> dict:
    from app import chat_runtime

    chat_obj = _resolve_chat_for_ui(chat_id)
    cid = chat_obj.get("id") or ""
    chat_obj["running"] = chat_runtime.is_running(cid)
    chat_obj["queue"] = chat_runtime.peek_queue(cid)
    chat_obj["chat_novel_id"] = chat_obj.get("novel_id") or ""
    # 绑定作品的会话可与 DESK/VIDEO 同步；未绑定时返回最近作品提示（不强行写入）
    return chat_obj


@app.get("/api/chat/list")
def list_chats(novel_id: str = "", limit: int = 50) -> dict:
    """历史对话列表（可按作品过滤）；归档保存当前会话后新开对话不会丢历史。"""
    return {"chats": store.list_chats(novel_id=novel_id, limit=limit)}


def _bind_novel_chat(novel_id: str, chat_id: str, *, overwrite: bool = False) -> bool:
    """把会话 id 写回 novel.json 的 chat_id，供书桌/短剧台打开时自动续接同一段对话。"""
    nid = str(novel_id or "").strip()
    cid = str(chat_id or "").strip()
    if not nid or not cid:
        return False
    try:
        novel = store.load_novel(nid)
        if overwrite or not (novel.get("chat_id") or novel.get("meta", {}).get("chat_id")):
            novel["chat_id"] = cid
            store.save_novel(novel)
            return True
    except Exception:
        pass
    return False


@app.post("/api/chat/new")
def new_chat(novel_id: str = "", chat_id: str = "", archive: bool = True) -> dict:
    """新开会话：先把当前会话（含排队消息/卡片）归档保存，再建空白会话并绑定当前作品。"""
    if chat_id and archive:
        try:
            cur = store.load_chat(chat_id)
            cur["archived"] = True
            cur["archived_at"] = cur.get("updated_at") or ""
            store.save_chat(cur)
        except Exception:
            pass
    created = store.new_chat(novel_id=novel_id, archive=archive)
    created["running"] = False
    created["queue"] = []
    if novel_id:
        _bind_novel_chat(novel_id, created["id"], overwrite=True)
    return created


@app.post("/api/chat/link")
def chat_link(body: ChatLinkIn) -> dict:
    """把当前会话绑定到作品（书桌/短剧台打开项目对话时自动续接）。"""
    if not body.chat_id or not body.novel_id:
        raise HTTPException(status_code=400, detail="缺少 chat_id 或 novel_id")
    try:
        chat_obj = store.link_chat_novel(body.chat_id, body.novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="会话或作品不存在") from exc
    _bind_novel_chat(body.novel_id, body.chat_id)
    return {"ok": True, "chat": chat_obj}


@app.get("/api/chat/agents")
def chat_agents() -> dict:
    """对话区 @ 可选 Agent 列表（工具栏仅显示四个：总控/短剧/短篇/长篇；世界观人设/集数规划可 @ 提及）。"""
    from app.agents.chat_agents import DEFAULT_CHAT_AGENT_ID

    return {"default": DEFAULT_CHAT_AGENT_ID, "agents": engine.chat_agents()}


@app.post("/api/chat/queue")
def chat_queue(body: ChatMessageIn) -> dict:
    """回复进行中时的纯排队接口：不新开回复轮次；若服务端已空闲返回 queued=false 由前端按普通消息重发。"""
    from app import chat_runtime, chat_tasks

    chat = _resolve_chat_for_ui(body.chat_id)
    chat_id = chat["id"]
    nid = chat_tasks.resolve_novel_id(store, body.novel_id, chat)
    if nid and not chat.get("novel_id"):
        try:
            chat = store.link_chat_novel(chat_id, nid)
        except Exception:
            pass
    if nid:
        _bind_novel_chat(nid, chat_id)
    if not chat_runtime.is_running(chat_id):
        return {"ok": True, "queued": False, "count": 0, "chat_id": chat_id}
    if chat_runtime.is_stop_command(body.message):
        chat_runtime.request_stop(chat_id)
        return {"ok": True, "queued": False, "stopped": True, "count": 0, "chat_id": chat_id}
    queued = list(chat.get("queued_messages") or [])
    queued.append({"text": body.message, "agent": body.agent, "ts": time.time()})
    chat["queued_messages"] = queued
    store.save_chat(chat)
    chat_runtime.enqueue(chat_id, body.message, body.agent)
    return {"ok": True, "queued": True, "count": chat_runtime.queue_size(chat_id), "chat_id": chat_id}


@app.post("/api/chat/stop")
def chat_stop(body: ChatStopIn = ChatStopIn()) -> dict:
    """明确停止本轮回复（不影响后台写作/视频渲染任务）。"""
    from app import chat_runtime

    cid = (body.chat_id or "").strip()
    if not cid:
        try:
            cid = store.get_or_create_active_chat().get("id") or ""
        except Exception:
            cid = ""
    stopped = chat_runtime.request_stop(cid)
    return {"ok": True, "stopped": stopped, "chat_id": cid}


@app.post("/api/chat/step-stop")
def chat_step_stop(body: ChatStepStopIn) -> dict:
    """只停止执行步骤里的某一个运行中步骤（后台任务和其他步骤不受影响）。"""
    from app import chat_runtime

    cid = (body.chat_id or "").strip()
    if not cid:
        try:
            cid = store.get_or_create_active_chat().get("id") or ""
        except Exception:
            cid = ""
    sid = (body.step_id or "").strip()
    if not sid:
        raise HTTPException(status_code=400, detail="缺少 step_id")
    stopped = chat_runtime.request_step_stop(cid, sid)
    return {"ok": True, "step_stopped": stopped, "step_id": sid, "chat_id": cid}


@app.post("/api/chat/confirm")
def chat_confirm_action(body: ChatConfirmIn) -> dict:
    """确认卡：一键执行/取消（幂等；执行前已自动留快照）。"""
    from app import chat_confirm

    res = chat_confirm.confirm(store, body.confirm_id, body.decision, video_pipe=video_pipe)
    if not res.get("ok") and res.get("error"):
        raise HTTPException(status_code=404, detail=res["error"])
    return res


@app.post("/api/chat/task-action")
def chat_task_action(body: ChatTaskActionIn) -> dict:
    """任务卡按钮：暂停/继续/跳过直接执行；停止/清队列/重试失败先出确认卡。"""
    from app import chat_confirm, chat_runtime, chat_tasks

    chat = _resolve_chat_for_ui(body.chat_id)
    chat_id = chat["id"]
    nid = body.novel_id or chat.get("novel_id") or ""
    action = (body.action or "").strip().lower()
    if action == "retry_clip":
        ids = [str(x).strip() for x in ((body.payload or {}).get("clip_ids") or []) if str(x).strip()]
        if not ids:
            return {"ok": False, "error": "缺少 clip_ids", "message": "缺少要重跑的镜头编号。"}
        spec = {
            "kind": "batch_retry",
            "title": f"重跑 {len(ids)} 个镜头",
            "summary": "将重新入队：" + "、".join(ids),
            "risk": "medium",
            "novel_id": nid,
            "payload": {"clip_ids": ids},
        }
        card = chat_confirm.build_action_card(store, chat_id, spec, nid)
        try:
            chat = store.load_chat(chat_id)
            chat_confirm.attach_card_to_chat(store, chat, card)
        except Exception:
            pass
        return {
            "ok": True,
            "need_confirm": True,
            "card": chat_confirm.public_card(card),
            "message": "已生成确认卡，请点击卡片确认执行。",
        }
    if action in {"switch_api", "batch_switch_api"}:
        ids = [str(x).strip() for x in ((body.payload or {}).get("clip_ids") or []) if str(x).strip()]
        if not ids:
            ids = chat_tasks.retry_failed_clip_list(store, nid)
        ids = [x for x in dict.fromkeys(ids) if x]
        if not ids:
            return {"ok": True, "message": "没有可切换的镜头。", "switched": []}
        spec = {
            "kind": "switch_api",
            "title": f"切换 {len(ids)} 个镜头到线上 API",
            "summary": "将以下镜头强制走线上 API 重新出片：" + "、".join(ids),
            "risk": "medium",
            "novel_id": nid,
            "payload": {"clip_ids": ids, "from_step": str((body.payload or {}).get("from_step") or "render")},
        }
        card = chat_confirm.build_action_card(store, chat_id, spec, nid)
        try:
            chat = store.load_chat(chat_id)
            chat_confirm.attach_card_to_chat(store, chat, card)
        except Exception:
            pass
        return {
            "ok": True,
            "need_confirm": True,
            "card": chat_confirm.public_card(card),
            "message": "已生成确认卡，请点击卡片确认执行。",
        }
    if action in {"stop", "clear_queue", "retry_failed"}:
        if action == "stop":
            spec = {
                "kind": "stop_task",
                "title": "停止当前任务",
                "summary": "停止当前写作/视频队列任务。",
                "risk": "high",
                "novel_id": nid,
            }
        elif action == "clear_queue":
            spec = {
                "kind": "clear_queue",
                "title": "清空队列",
                "summary": "清空尚未执行的队列步骤（不清已出成片）。",
                "risk": "medium",
                "novel_id": nid,
            }
        else:
            spec = {
                "kind": "batch_retry",
                "title": "重试失败镜头",
                "summary": "将重新入队当前所有失败/解码失败镜头。",
                "risk": "medium",
                "novel_id": nid,
            }
        card = chat_confirm.build_action_card(store, chat_id, spec, nid)
        try:
            chat = store.load_chat(chat_id)
            chat_confirm.attach_card_to_chat(store, chat, card)
        except Exception:
            pass
        return {
            "ok": True,
            "need_confirm": True,
            "card": chat_confirm.public_card(card),
            "message": "已生成确认卡，请点击卡片确认执行。",
        }
    res = chat_tasks.task_control(store, nid, action, video_pipe=video_pipe, payload=body.payload)
    return res


@app.get("/api/chat/task-snapshot")
def chat_task_snapshot(novel_id: str = "", chat_id: str = "") -> dict:
    """供前端进度卡自动轮询：返回当前真实任务快照。"""
    from app import chat_tasks

    nid = (novel_id or "").strip()
    if not nid and chat_id:
        try:
            chat_obj = store.load_chat(chat_id)
        except Exception:
            chat_obj = None
        nid = chat_tasks.resolve_novel_id(store, "", chat_obj)
    if not nid:
        return {"ok": False, "error": "没有绑定作品", "snapshot": None}
    return {"ok": True, "snapshot": chat_tasks.task_snapshot(store, nid)}


@app.get("/api/chat/confirm-status")
def chat_confirm_status(confirm_id: str) -> dict:
    """供前端确认卡自动轮询：读取确认卡最新状态。"""
    from app import chat_confirm

    rec = chat_confirm.load_record(store, (confirm_id or "").strip())
    if not rec:
        raise HTTPException(status_code=404, detail="确认卡不存在或已过期")
    return {"ok": True, "card": chat_confirm.public_card(rec)}


@app.get("/api/chat/clip-detail")
def chat_clip_detail(novel_id: str, clip_id: str) -> dict:
    """聊天表格行内「预览」：返回单镜头分镜/成片信息，供对话流内嵌预览卡。"""
    from app import chat_tasks

    if not novel_id or not clip_id:
        raise HTTPException(status_code=400, detail="缺少 novel_id 或 clip_id")
    det = chat_tasks.clip_detail(store, novel_id, clip_id)
    if det.get("error"):
        raise HTTPException(status_code=404, detail=det["error"])
    det["type"] = "preview"
    return det


@app.post("/api/chat/vector/sync")
def chat_vector_sync(body: ChatVectorSyncIn = ChatVectorSyncIn()) -> dict:
    """手动同步作品向量库（后台内容修改后也会自动检测重建）。"""
    from app import chat_vectors

    if body.novel_id:
        return chat_vectors.build_index(store, body.novel_id, force=True)
    results = []
    for nid in [{"id": x["id"]} for x in store.list_novels()]:
        try:
            results.append(chat_vectors.build_index(store, nid["id"], force=bool(body.force)))
        except Exception as exc:  # noqa: BLE001
            results.append({"ok": False, "novel_id": nid["id"], "error": str(exc)[:120]})
    return {"ok": True, "items": results, "count": len(results)}


@app.get("/api/chat/vector/stats")
def chat_vector_stats(novel_id: str = "") -> dict:
    from app import chat_vectors

    if novel_id:
        return chat_vectors.index_stats(store, novel_id)
    return {
        "novel_id": "",
        "stats": [
            {"novel_id": n["id"], "title": n.get("title"), **chat_vectors.index_stats(store, n["id"])}
            for n in store.list_novels()
        ],
    }


def _maybe_attach_text_proposal(chat_obj: dict, message_text: str):
    """文本消息解析完回复后：命中剧本/长文材料则挂一张项目创建确认卡。"""
    from app.video import project_proposal as pp

    if not pp.should_propose_from_text(message_text):
        return None
    try:
        proposal = pp.build_proposal_from_text(
            store.root, store, chat_id=chat_obj.get("id") or "", text=message_text
        )
    except Exception:
        return None
    already = any(
        (m.get("project_proposal") or {}).get("id") == proposal.get("id")
        for m in (chat_obj.get("messages") or [])
        if isinstance(m, dict)
    )
    if already:
        return None
    pp.attach_proposal_to_chat(store, chat_obj, proposal)
    return proposal


@app.post("/api/chat/message")
def chat_message(body: ChatMessageIn) -> dict:
    from app import chat_runtime, chat_tasks

    chat = _resolve_chat_for_ui(body.chat_id)
    chat_id = chat["id"]
    nid = chat_tasks.resolve_novel_id(store, body.novel_id, chat)
    if nid and not chat.get("novel_id"):
        try:
            chat = store.link_chat_novel(chat_id, nid)
        except Exception:
            pass
    if nid:
        _bind_novel_chat(nid, chat_id)
    if chat_runtime.is_running(chat_id) and not chat_runtime.is_stop_command(body.message):
        queued = list(chat.get("queued_messages") or [])
        queued.append({"text": body.message, "agent": body.agent, "ts": time.time()})
        chat["queued_messages"] = queued
        store.save_chat(chat)
        chat_runtime.enqueue(chat_id, body.message, body.agent)
        chat["running"] = True
        chat["queued"] = True
        return chat
    runtime_turn = chat_runtime.begin_turn(chat_id)
    try:
        res = engine.chat_reply(
            chat_id, body.message, agent=body.agent, novel_id=nid, selection=body.selection
        )
    except (LLMError, RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc
    finally:
        chat_runtime.end_turn(chat_id, runtime_turn["id"])
    try:
        _maybe_attach_text_proposal(res, body.message)
        if res.get("id"):
            res = store.load_chat(res["id"])
    except Exception:
        pass
    return res


@app.post("/api/chat/message/stream")
def chat_message_stream(body: ChatMessageIn) -> StreamingResponse:
    """SSE 对话流。

    - 正常：progress → meta → block*（进度条/表格/预览/确认卡）→ token* → block(执行步骤) → done
    - 回复进行中再发消息：记为排队（queued 事件），不新开并行回复；
      未开始输出最终回复时并入本轮，已开始输出时本轮说完后打包补答（followup_start）。
    - 停止：/api/chat/stop 或发送「停」「取消」，只中止当前一轮，不停后台渲染。
    """
    from app import chat_runtime, chat_tasks

    chat = _resolve_chat_for_ui(body.chat_id)
    chat_id = chat["id"]
    message = body.message
    agent = body.agent
    nid = chat_tasks.resolve_novel_id(store, body.novel_id, chat)
    if nid and not chat.get("novel_id"):
        try:
            chat = store.link_chat_novel(chat_id, nid)
        except Exception:
            pass
    if nid:
        _bind_novel_chat(nid, chat_id)

    def _sse(evt: dict) -> str:
        return f"data: {json.dumps(evt, ensure_ascii=False)}\n\n"

    headers = {
        "Cache-Control": "no-cache, no-store",
        "Connection": "keep-alive",
        "X-Accel-Buffering": "no",
        "Content-Type": "text/event-stream; charset=utf-8",
    }

    # 1) 明确停止指令
    if chat_runtime.is_stop_command(message):
        if chat_runtime.is_running(chat_id):
            chat_runtime.request_stop(chat_id)
            cur = store.load_chat(chat_id)
            return StreamingResponse(
                iter(
                    [
                        _sse(
                            {
                                "event": "stopped",
                                "message": "已停止当前回复；后台任务与渲染队列未受影响。",
                                "chat": cur,
                            }
                        ),
                        _sse({"event": "done", "chat": cur}),
                    ]
                ),
                media_type="text/event-stream; charset=utf-8",
                headers=headers,
            )
        # 没有进行中的轮次：按普通消息由 reply_stream 给出停止说明

    # 2) 进行中再发消息 → 排队
    if chat_runtime.is_running(chat_id) and not chat_runtime.is_stop_command(message):
        queued = list(chat.get("queued_messages") or [])
        queued.append({"text": message, "agent": agent, "ts": time.time()})
        chat["queued_messages"] = queued
        chat = store.save_chat(chat)
        chat_runtime.enqueue(chat_id, message, agent)
        queued_evt = {
            "event": "queued",
            "queued": chat_runtime.queue_size(chat_id),
            "note": "当前回复进行中：消息已排队，稍后并入/一次性补答。",
            "chat": chat,
        }
        return StreamingResponse(
            iter([_sse(queued_evt), _sse({"event": "done", "chat": chat, "queued_only": True})]),
            media_type="text/event-stream; charset=utf-8",
            headers=headers,
        )

    # 3) 正常开启一轮
    turn = chat_runtime.begin_turn(chat_id)

    def generate():
        try:
            for evt in engine.chat_reply_stream(
                chat_id, message, agent=agent, novel_id=nid, selection=body.selection
            ):
                if evt.get("event") == "done":
                    chat_obj = evt.get("chat") or store.load_chat(chat_id)
                    if not (chat_obj.get("messages") or [{}])[-1].get("stopped"):
                        try:
                            proposal = _maybe_attach_text_proposal(chat_obj, message)
                        except Exception:
                            proposal = None
                        if proposal is not None:
                            from app.video import project_proposal as pp

                            yield _sse(
                                {
                                    "event": "proposal",
                                    "proposal": pp.public_proposal(proposal),
                                }
                            )
                            try:
                                chat_obj = store.load_chat(chat_id)
                            except Exception:
                                pass
                    evt = {**evt, "chat": chat_obj}
                yield _sse(evt)
        except Exception as exc:  # noqa: BLE001
            yield _sse({"event": "error", "message": str(exc)[:300]})
        finally:
            chat_runtime.end_turn(chat_id, turn["id"])

    return StreamingResponse(
        generate(),
        media_type="text/event-stream; charset=utf-8",
        headers=headers,
    )


@app.post("/api/chat/proposal")
def chat_project_proposal(body: ProjectProposalIn) -> dict:
    """文件/图片/文本解析 → 在对话流生成【项目创建确认卡】，此时不创建项目。"""
    from app.video import project_proposal as pp

    try:
        chat_obj = store.load_chat(body.chat_id) if body.chat_id else store.get_or_create_active_chat()
    except FileNotFoundError:
        chat_obj = store.get_or_create_active_chat()
    try:
        proposal = pp.build_proposal(
            store.root,
            store,
            chat_id=chat_obj.get("id") or "",
            text=body.text,
            files=body.files,
            images=body.images,
            params=body.params,
        )
    except (ValueError, RuntimeError, FileNotFoundError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if body.append_messages:
        already = any(
            (m.get("project_proposal") or {}).get("id") == proposal.get("id")
            for m in (chat_obj.get("messages") or [])
            if isinstance(m, dict)
        )
        if not already:
            chat_obj = pp.append_preview_messages(store, chat_obj, proposal)
    return {
        "ok": True,
        "proposal": pp.public_proposal(proposal),
        "chat": chat_obj,
        "chat_id": chat_obj.get("id") or "",
        "reused": bool(proposal.get("reused")),
    }


@app.post("/api/chat/proposal/stream")
def chat_project_proposal_stream(body: ProjectProposalIn) -> StreamingResponse:
    """SSE：stage_start/end · skill_used · token · progress · card_new · warning/error · confirm_card。"""
    from app.video import project_proposal as pp

    def generate():
        try:
            for evt in pp.stream_proposal_events(
                store.root,
                store,
                chat_id=body.chat_id,
                text=body.text,
                files=body.files,
                images=body.images,
                params=body.params,
                append_messages=body.append_messages,
                retry_stage=body.retry_stage,
            ):
                yield f"data: {json.dumps(evt, ensure_ascii=False)}\n\n"
        except Exception as exc:  # noqa: BLE001
            yield f"data: {json.dumps({'event': 'error', 'stage': body.retry_stage or 'read', 'message': str(exc)[:300], 'retryable': True, 'retry_stage': body.retry_stage or 'read'}, ensure_ascii=False)}\n\n"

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


@app.get("/api/chat/proposal/{proposal_id}/episode/{ep}")
def get_proposal_episode_detail(proposal_id: str, ep: int) -> dict:
    """懒加载单集场次详情（首屏只出分集主卡骨架，不一次吐完整厚剧本）。"""
    from app.video import project_proposal as pp

    try:
        return pp.load_proposal_episode_detail(store.root, proposal_id, ep)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/chat/proposal/create")
def create_project_proposal(body: ProjectProposalCreateIn) -> dict:
    """点击确认卡类型按钮：幂等创建 short_drama / short_story / serial 并返回直接路由。"""
    from app.video import project_proposal as pp

    try:
        return pp.create_project_from_proposal(
            store.root,
            store,
            body.proposal_id,
            project_type=body.project_type,
            episode_count=body.episode_count,
            episode_sec=body.episode_sec,
            aspect=body.aspect,
            style=body.style,
            age_split=body.age_split,
            title=body.title,
            confirm_override=bool(body.confirm_override),
        )
    except pp.CrossIntentConfirmRequired as exc:
        raise HTTPException(status_code=409, detail=exc.payload) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/chat/proposal/{proposal_id}")
def get_project_proposal(proposal_id: str) -> dict:
    from app.video import project_proposal as pp

    try:
        proposal = pp.load_proposal(store.root, proposal_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"ok": True, "proposal": pp.public_proposal(proposal)}


@app.post("/api/chat/create-novel")
def create_novel_from_chat(body: CreateFromChatIn = CreateFromChatIn()) -> dict:
    chat = _resolve_chat_for_ui(body.chat_id)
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


@app.get("/api/novels/{novel_id}")
def get_novel(novel_id: str) -> dict:
    try:
        novel = store.load_novel(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    meta = novel.get("meta") or {}
    fmt = normalize_format(meta.get("format"))
    if fmt == FORMAT_SHORT_STORY:
        from app.fanqie_rules import as_int

        ch_n = len(novel.get("chapters") or [])
        g0 = as_int((novel.get("run") or {}).get("goal_chapters"), 0)
        tc = as_int(meta.get("target_chapters"), 0) or as_int(meta.get("book_chapters"), 0)
        if ch_n < 4 or g0 < 4 or tc < 4:
            try:
                novel = engine.sync_short_story_scale(novel_id, expand_chapters=True)
            except Exception:
                pass
    return novel


class CardsImportIn(BaseModel):
    files: list[dict] = Field(default_factory=list)
    params: dict = Field(default_factory=dict)


class CardsImagesIn(BaseModel):
    files: list[dict] = Field(default_factory=list)
    bindings: list[dict] = Field(default_factory=list)


class CardImageDiffIn(BaseModel):
    accepted: bool = True


class CardActionIn(BaseModel):
    action: str
    payload: dict = Field(default_factory=dict)


class StyleBibleSaveIn(BaseModel):
    style_bible: dict = Field(default_factory=dict)
    confirm: bool = False


class StyleBibleConfirmIn(BaseModel):
    style_bible: dict | None = None


class StyleBibleEpisodeIn(BaseModel):
    episode: int
    tweak: dict = Field(default_factory=dict)


class ChatImportDramaIn(BaseModel):
    files: list[dict] = Field(default_factory=list)
    params: dict = Field(default_factory=dict)
    chat_id: str = ""
    novel_id: str = ""


def _card_error(exc: Exception) -> HTTPException:
    """卡片/风格/闸门错误统一转中文 400。"""
    if isinstance(exc, FileNotFoundError):
        return HTTPException(status_code=404, detail="找不到这部小说")
    return HTTPException(status_code=400, detail=str(exc))


@app.get("/api/novels/{novel_id}/cards")
def get_cards(novel_id: str, ep: int | None = Query(default=None), include_dialogue: bool = Query(default=True)) -> dict:
    """对话卡片模式：与纯聊天/书桌/视频工作台共用同一 project.json 真源。"""
    try:
        return video_pipe.cards_get(novel_id, ep=ep, include_dialogue=include_dialogue)
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        raise _card_error(exc) from exc


@app.post("/api/novels/{novel_id}/cards/import-files")
def cards_import_files(novel_id: str, body: CardsImportIn) -> dict:
    """文件/剧本导入（txt/md/docx/pdf/json）：原样保留，先出卡片底稿，不自动批量生成。"""
    try:
        return video_pipe.cards_import_files(novel_id, files=body.files, params=body.params)
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        raise _card_error(exc) from exc


@app.post("/api/novels/{novel_id}/upload-script")
def upload_script(novel_id: str, body: CardsImportIn) -> dict:
    """文件上传兼容别名（对话卡片模式）。"""
    try:
        return video_pipe.cards_import_files(novel_id, files=body.files, params=body.params)
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        raise _card_error(exc) from exc


@app.post("/api/novels/{novel_id}/cards/import-images")
def cards_import_images(novel_id: str, body: CardsImagesIn) -> dict:
    """多图上传：版本号 + Diff 待确认；不自动覆盖旧资产。"""
    try:
        return video_pipe.cards_import_images(novel_id, files=body.files, bindings=body.bindings)
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        raise _card_error(exc) from exc


@app.post("/api/novels/{novel_id}/assets/upload")
def upload_assets(novel_id: str, body: CardsImagesIn) -> dict:
    """多图上传兼容别名：绑定到角色阶段卡/场景卡/道具年代画风参考卡。"""
    try:
        return video_pipe.cards_import_images(novel_id, files=body.files, bindings=body.bindings)
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        raise _card_error(exc) from exc


@app.post("/api/novels/{novel_id}/cards/image-diffs/{diff_id}")
def cards_confirm_image_diff(novel_id: str, diff_id: str, body: CardImageDiffIn = CardImageDiffIn()) -> dict:
    """图片 Diff 确认：确认才把新版本吸附到卡片（旧参考图保留不覆盖）。"""
    try:
        return video_pipe.cards_confirm_image_diff(novel_id, diff_id, accepted=bool(body.accepted))
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        raise _card_error(exc) from exc


@app.post("/api/novels/{novel_id}/cards/action")
def cards_action(novel_id: str, body: CardActionIn) -> dict:
    """卡片操作：编辑/排序/增删/确认冻结/派生分集微调/确认澄清/解冻风格等。"""
    try:
        return video_pipe.cards_action(novel_id, body.action, body.payload)
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        raise _card_error(exc) from exc


@app.post("/api/chat/import-drama")
def chat_import_drama(body: ChatImportDramaIn) -> dict:
    """对话开书：上传文档直接建 short_drama 项目 + 导入卡/风格卡/4集主卡/角色阶段卡（不自动批量）。"""
    try:
        if body.novel_id:
            store.load_novel(body.novel_id)
            return video_pipe.cards_import_files(body.novel_id, files=body.files, params=body.params)
        return video_pipe.chat_import_drama(body.files, params=body.params, chat_id=body.chat_id)
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        raise _card_error(exc) from exc


@app.post("/api/chat/upload-script")
def chat_upload_script(body: ChatImportDramaIn) -> dict:
    """对话开书文件上传别名（txt/md/docx/pdf/json）。"""
    try:
        if body.novel_id:
            store.load_novel(body.novel_id)
            return video_pipe.cards_import_files(body.novel_id, files=body.files, params=body.params)
        return video_pipe.chat_import_drama(body.files, params=body.params, chat_id=body.chat_id)
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        raise _card_error(exc) from exc


@app.get("/api/novels/{novel_id}/style-bible")
def get_style_bible(novel_id: str) -> dict:
    """项目级全局导演风格卡（style_bible）。"""
    try:
        return video_pipe.style_bible_get(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc


@app.put("/api/novels/{novel_id}/style-bible")
def put_style_bible(novel_id: str, body: StyleBibleSaveIn) -> dict:
    """保存/调整全局导演风格卡；confirm=true 时确认冻结并解锁下游继承。"""
    try:
        return video_pipe.style_bible_save(novel_id, body.style_bible, confirm=bool(body.confirm))
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        raise _card_error(exc) from exc


@app.post("/api/novels/{novel_id}/style-bible/confirm")
def confirm_style_bible(novel_id: str, body: StyleBibleConfirmIn = StyleBibleConfirmIn()) -> dict:
    """确认并冻结全局导演风格卡（项目级 style_bible）。"""
    try:
        return video_pipe.style_bible_confirm(novel_id, body.style_bible)
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        raise _card_error(exc) from exc


@app.post("/api/novels/{novel_id}/style-bible/episode")
def episode_style_bible(novel_id: str, body: StyleBibleEpisodeIn) -> dict:
    """分集微调卡：继承全局风格与红线，只允许改语气/节奏/镜头/色彩/声音。"""
    try:
        return video_pipe.style_bible_episode(novel_id, body.episode, body.tweak)
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        raise _card_error(exc) from exc


@app.get("/api/novels/{novel_id}/story-bible")
def get_story_bible(novel_id: str) -> dict:
    """故事设定库（人物卡 + 场景卡）：统一真源。"""
    try:
        return video_pipe.story_bible_get(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except ValueError as exc:
        raise _fail(exc) from exc


@app.put("/api/novels/{novel_id}/story-bible")
def put_story_bible(novel_id: str, body: StoryBibleSaveIn) -> dict:
    """保存卡片文本/英文锚点编辑；已有 face_id/scene_id/voice_id/ref_images 锁保持不变。"""
    try:
        return video_pipe.story_bible_save(
            novel_id,
            story_bible=body.story_bible,
            characters=body.characters or None,
            scenes=body.scenes or None,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except ValueError as exc:
        raise _fail(exc) from exc
    except Exception as exc:
        raise _fail(exc) from exc


# ── 200人观众模拟 + 审查后改写（文本旁路，不占 H3/Flux 显存）──────────────


@app.get("/api/novels/{novel_id}/audience/status")
def audience_status(novel_id: str) -> dict:
    """观众市场校验状态：总分/各组分布/毒点爽点/版本/gate/任务进度/可选审查范围。"""
    try:
        return video_pipe.audience_get(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except ValueError as exc:
        raise _fail(exc) from exc
    except Exception as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/audience/profiles")
def audience_profiles(novel_id: str, body: AudienceProfilesIn = AudienceProfilesIn()) -> dict:
    """固定 seed 生成/复用 200 个可复现观众画像（10组×20人，落盘 JSON）。"""
    try:
        return video_pipe.audience_profiles(novel_id, seed=body.seed, force=body.force)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except ValueError as exc:
        raise _fail(exc) from exc
    except Exception as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/audience/simulate")
def audience_simulate(novel_id: str, body: AudienceSimulateIn = AudienceSimulateIn()) -> dict:
    """启动 200 人观众审查（分层 map-reduce：分批 5–10 并发评分→10组长→1总控）。

    短剧按集/场/场景/镜头审查（ep 指定第几集）；短篇/长篇按章节/大纲审查。
    文本旁路：与 H3/Flux 错峰，不占视频显存；结果落盘可续跑/分组重跑/只让组长复核。
    """
    try:
        return video_pipe.audience_start_review(
            novel_id,
            ep=body.ep,
            chapters=body.chapters,
            seed=body.seed,
            concurrency=body.concurrency,
            batch_size=body.batch_size,
            groups=body.groups,
            leader_only=body.leader_only,
            use_llm=body.use_llm,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except ValueError as exc:
        raise _fail(exc) from exc
    except Exception as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/audience/rewrite/propose")
def audience_rewrite_propose(novel_id: str, body: AudienceRewriteProposeIn) -> dict:
    """生成人工可确认的局部/全书/全剧改写建议（不落盘正文，必须 confirm 才应用）。"""
    try:
        return video_pipe.audience_rewrite_propose(
            novel_id,
            target_id=body.target_id,
            mode=body.mode,
            episode=body.episode,
            scene_ids=body.scene_ids,
            shot_id=body.shot_id,
            chapters=body.chapters,
            outline=body.outline,
            instruction=body.instruction,
            voice_only=bool(body.voice_only),
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except ValueError as exc:
        raise _fail(exc) from exc
    except Exception as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/audience/rewrite/oneclick")
def audience_rewrite_oneclick(novel_id: str, body: AudienceRewriteOneclickIn = AudienceRewriteOneclickIn()) -> dict:
    """⚡ 一键改写：按总控优先目标依次生成建议并采用（每项生新版本 + 下游标 stale；仍受复检/人工确认闸门管控）。"""
    try:
        return video_pipe.audience_rewrite_oneclick(
            novel_id,
            max_targets=body.max_targets,
            mode=body.mode,
            instruction=body.instruction,
            note=body.note,
            episode=body.ep,
            chapters=body.chapters,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except ValueError as exc:
        raise _fail(exc) from exc
    except Exception as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/audience/rewrite/confirm")
def audience_rewrite_confirm(novel_id: str, body: AudienceRewriteConfirmIn) -> dict:
    """人工确认采用/驳回改写建议；采用后生成 v2/v3 快照并把下游切成 stale。"""
    try:
        return video_pipe.audience_rewrite_confirm(
            novel_id, body.proposal_id, accepted=body.accepted, note=body.note
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except ValueError as exc:
        raise _fail(exc) from exc
    except Exception as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/audience/rewrite/rollback")
def audience_rewrite_rollback(novel_id: str, body: AudienceRollbackIn) -> dict:
    """回滚到指定版本（v1 基线 / 上一版），恢复剧本/章节与 gate 状态。"""
    try:
        return video_pipe.audience_rewrite_rollback(novel_id, body.version_id, note=body.note)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except ValueError as exc:
        raise _fail(exc) from exc
    except Exception as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/audience/recheck")
def audience_recheck(novel_id: str, body: AudienceRecheckIn = AudienceRecheckIn()) -> dict:
    """改写后抽样复检：10组长 + 20–50 观众（不跑满 200 人）；通过后可人工确认放行。"""
    try:
        return video_pipe.audience_recheck(
            novel_id,
            sample_n=body.sample_n,
            seed=body.seed,
            groups=body.groups,
            concurrency=body.concurrency,
            use_llm=body.use_llm,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except ValueError as exc:
        raise _fail(exc) from exc
    except Exception as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/audience/confirm")
def audience_confirm(novel_id: str, body: AudienceNoteIn = AudienceNoteIn()) -> dict:
    """人工确认改写稿 + 抽样复检通过后放行闸门（下游 stale 资产仍需重生成/重审）。"""
    try:
        return video_pipe.audience_confirm(novel_id, note=body.note)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except ValueError as exc:
        raise _fail(exc) from exc
    except Exception as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/audience/force-pass")
def audience_force_pass(novel_id: str, body: AudienceNoteIn = AudienceNoteIn()) -> dict:
    """人工强制通过：复检未通过/达迭代上限时由人拍板放行。"""
    try:
        return video_pipe.audience_force_pass(novel_id, note=body.note)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except ValueError as exc:
        raise _fail(exc) from exc
    except Exception as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/story-bible/sync")
def sync_story_bible(novel_id: str, body: StoryBibleSyncIn = StoryBibleSyncIn()) -> dict:
    """校验差异（apply=false）或兼容旧小说回填（apply=true）。

    回填策略：已有核心设定与视觉资产优先、只补缺失字段、冲突不自动覆盖；
    冲突必须在前端 Diff 弹窗里以 resolutions[key]="use_source" 显式确认。
    已有定妆图/场景图的角色保留原 face_id / scene_id，绝不重新生成新 ID。
    """
    try:
        return video_pipe.story_bible_sync(
            novel_id, apply=body.apply, resolutions=body.resolutions
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except ValueError as exc:
        raise _fail(exc) from exc
    except Exception as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/story-bible/state-version")
def story_bible_state_version(novel_id: str, body: StoryBibleStateIn) -> dict:
    """追加/切换动态状态版本（换装/受伤/毁坏），不覆盖基础母版图与 ID。"""
    try:
        extra = {
            k: getattr(body, k)
            for k in ("state_en", "outfit_en", "injury_en", "damage_en", "label_en", "note_en")
            if getattr(body, k)
        }
        return video_pipe.story_bible_state_version(
            novel_id,
            kind=body.kind,
            name=body.name,
            action=body.action,
            version_id=body.version_id,
            at=body.at,
            label=body.label,
            state=body.state,
            outfit=body.outfit,
            injury=body.injury,
            damage=body.damage,
            note=body.note,
            ref_images=body.ref_images,
            activate=body.activate,
            **extra,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except ValueError as exc:
        raise _fail(exc) from exc
    except Exception as exc:
        raise _fail(exc) from exc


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
        _reject_short_drama(novel_id, '短篇规划')
        return engine.plan_short_story(novel_id)
    except (LLMError, RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/short-expand")
def short_expand(novel_id: str) -> dict:
    """一键：把已有短篇目标抬到 ≥4 章并扩细纲、同步 run.goal（不强制调 LLM 重写设定）。"""
    try:
        _reject_short_drama(novel_id, '短篇扩章规划')
        return engine.sync_short_story_scale(novel_id, expand_chapters=True)
    except (LLMError, RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/short-revise")
def short_revise(novel_id: str) -> dict:
    """按审校意见只返工有问题的章（block 级问题或字数不足），不动已经合格的章。"""
    try:
        _reject_short_drama(novel_id, '短篇返工')
        novel = engine.store.load_novel(novel_id)
        targets = engine.orch.agents.short_story.revision_targets(novel)
        if not targets:
            return novel
        engine.orch.agents.short_story.revise_chapters(novel_id, targets)
        return engine.store.load_novel(novel_id)
    except (LLMError, RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/short-review")
def short_review(novel_id: str) -> dict:
    """整篇审校短篇（同步）。返回稿子与审校结论，便于只对问题章返工。"""
    try:
        _reject_short_drama(novel_id, '短篇审校')
        engine.orch.agents.short_story.review(novel_id)
        return engine.store.load_novel(novel_id)
    except (LLMError, RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/short-fill")
def short_fill(novel_id: str) -> dict:
    """修补残章：把空章和只有几十字的残段按分章规划逐章补写。

    这是「一键写短篇」被中断、或旧版本把章节覆盖成摘要后的修复入口。
    """
    try:
        _reject_short_drama(novel_id, '短篇补章')
        store.load_novel(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc

    def worker() -> None:
        engine.fill_short_gaps(novel_id)

    _start_background(novel_id, worker)
    return _wait_run_started(novel_id)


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
        _reject_short_drama(novel_id, '逐章正文写作')
        return engine.draft_chapter(novel_id, number)
    except (LLMError, RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/chapters/{number}/review")
def review(novel_id: str, number: int) -> dict:
    try:
        _reject_short_drama(novel_id, '逐章审校')
        return engine.review_chapter(novel_id, number)
    except (LLMError, RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/chapters/{number}/revise")
def revise(novel_id: str, number: int, body: NoteIn) -> dict:
    try:
        _reject_short_drama(novel_id, '逐章返工')
        return engine.revise_chapter(novel_id, number, body.note)
    except (LLMError, RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/chapters/{number}/commit")
def commit(novel_id: str, number: int) -> dict:
    try:
        _reject_short_drama(novel_id, '章节定稿')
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
        _reject_short_drama(novel_id, '章节多轮返工')
        return engine.iterate_chapter(novel_id, number, body.note, body.rounds)
    except (LLMError, RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/auto-next")
def auto_next(novel_id: str, body: AutoIn) -> dict:
    try:
        _reject_short_drama(novel_id, '连写下一章')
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
    fmt0 = normalize_format(meta0.get("format"))
    if fmt0 == FORMAT_SHORT_STORY:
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
        state = CONTROL.request_stop(novel_id)
        runlog.log("收到停止指令", kind="system")
    elif action == "skip":
        state = CONTROL.request_skip(novel_id)
        runlog.log("收到跳过当前章指令", kind="system")
    else:
        raise HTTPException(status_code=400, detail="action 只能是 pause/resume/stop/skip")
    return {"id": novel_id, "control": state, "job_alive": _job_alive(novel_id), "relaunched": False}


@app.post("/api/novels/{novel_id}/rewrite-range")
def rewrite_range(novel_id: str, body: RewriteRangeIn) -> dict:
    try:
        _reject_short_drama(novel_id, '批量重写章节')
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
        _reject_short_drama(novel_id, '全书重写')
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
        _reject_short_drama(novel_id, '全章范围审校')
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
        _reject_short_drama(novel_id, '一键写短篇')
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
        _reject_short_drama(novel_id, "番茄发布检查")
        return engine.fanqie_checklist(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc


@app.post("/api/novels/{novel_id}/fanqie/export")
def fanqie_export(novel_id: str) -> dict:
    try:
        _reject_short_drama(novel_id, '番茄发布包')
        return engine.export_fanqie(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc


@app.get("/api/novels/{novel_id}/fanqie/export.zip")
def fanqie_export_zip(novel_id: str) -> FileResponse:
    try:
        _reject_short_drama(novel_id, '番茄发布包下载')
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
        _reject_short_drama(novel_id, '自动连写多章')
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
        _reject_short_drama(novel_id, '一键写完全书')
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
def video_status(novel_id: str) -> dict:
    try:
        store.load_novel(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    data = video_pipe.status(novel_id)
    data["job_alive"] = _job_alive(novel_id)
    return data


@app.post("/api/novels/{novel_id}/video/open")
def video_open(novel_id: str) -> dict:
    try:
        return video_pipe.create_or_open(novel_id)
    except (RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/video/adapt-drama")
def video_adapt_drama(novel_id: str, body: AdaptDramaIn = AdaptDramaIn()) -> dict:
    """显式改编：把短篇/长篇改编为新的 short_drama 项目（derived_project_type=short_drama），不覆盖原项目。

    返回新项目 novel/project；原项目保持原类型与内容不变。
    """
    try:
        return video_pipe.adapt_to_short_drama(
            novel_id,
            episode_count=body.episode_count,
            episode_sec=body.episode_sec,
            title=body.title or "",
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except (RuntimeError, ValueError) as exc:
        raise _fail(exc) from exc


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
            director_note=body.director_note,
        )
    except (RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc



@app.post("/api/novels/{novel_id}/video/analyze-novel")
def video_analyze_novel(novel_id: str, force: bool = False) -> dict:
    """模块一：分析小说（世界观/冲突/人物场景清单）— 提纯前置。"""
    try:
        store.load_novel(novel_id)
        return video_pipe.analyze_novel(novel_id, force=force)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except Exception as exc:
        from app.video.workflow import WorkflowGateError

        if isinstance(exc, WorkflowGateError):
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/video/scene-refs")
def video_scene_refs(novel_id: str, body: VideoSceneRefsIn = VideoSceneRefsIn(), force: bool = False) -> dict:
    """模块二：场景参考图入库（视觉宪法）。人物定妆未完成则 409。

    body.names 非空时只重绘这些场景（场景卡「重绘」按钮）。
    """
    try:
        store.load_novel(novel_id)
        return video_pipe.generate_scene_refs(
            novel_id, force=bool(body.force or force), only=body.names or None
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except Exception as exc:
        from app.video.workflow import WorkflowGateError

        if isinstance(exc, WorkflowGateError):
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/video/episode-parse")
def video_episode_parse(novel_id: str, force: bool = False) -> dict:
    """③集解析：提纯之后生成大纲+主资产+原文切分（script_extractor）。不拆镜头。"""
    try:
        store.load_novel(novel_id)
        return video_pipe.parse_episodes(novel_id, force=force)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except Exception as exc:
        from app.video.workflow import WorkflowGateError

        if isinstance(exc, WorkflowGateError):
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/video/source-split")
def video_source_split(novel_id: str) -> dict:
    """只重切原文（不调模型）：按当前集数把正文重分到各集，修脏边界。"""
    try:
        store.load_novel(novel_id)
        return video_pipe.resplit_source_text(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except Exception as exc:
        from app.video.workflow import WorkflowGateError

        if isinstance(exc, WorkflowGateError):
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/video/analyze-episodes")
def video_analyze_episodes(novel_id: str, force: bool = False) -> dict:
    """⑥切片对镜：微观分镜（shot_director，按集调用，单镜 3–5 秒，2 分钟 20–40 条）。需集解析 + 场景入库。"""
    try:
        store.load_novel(novel_id)
        return video_pipe.analyze_episodes(novel_id, force=force)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except Exception as exc:
        from app.video.workflow import WorkflowGateError

        if isinstance(exc, WorkflowGateError):
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/video/director")
def video_director(novel_id: str, body: VideoDirectorIn = VideoDirectorIn()) -> dict:
    try:
        store.load_novel(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc

    def worker() -> None:
        ep_sec = body.episode_sec
        if body.episode_min is not None:
            ep_sec = int(body.episode_min) * 60
        try:
            video_pipe.run_director(
                novel_id,
                episode_count=body.episode_count,
                episode_sec=ep_sec,
                clip_sec=body.clip_sec,
                note=body.note or "",
            )
        except Exception as exc:
            # 闸门等异常原先只写任务流，run 仍是上一次的 idle，前端会误报「导演提纯完成」
            msg = str(exc) or exc.__class__.__name__
            video_pipe._set_run(
                novel_id,
                status="error",
                step="director",
                error=msg,
                message=f"导演提纯失败：{msg}",
            )
            raise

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
    except Exception as exc:
        from app.video.workflow import WorkflowGateError

        if isinstance(exc, WorkflowGateError):
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if isinstance(exc, (RuntimeError, ValueError)):
            raise _fail(exc) from exc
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
        from app.video.pipeline import costume_view_project

        return {"project": costume_view_project(proj), "progress": proj and video_pipe.status(novel_id).get("progress")}
    except (RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/video/storyboards")
def video_enqueue_storyboards(novel_id: str, ep: int | None = None, force: bool = False) -> dict:
    """批量排首帧（只跑 storyboard→image_review，后台 Flux 出图）。"""
    try:
        store.load_novel(novel_id)
        res = video_pipe.enqueue_storyboards(novel_id, ep=ep, force=force)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except (RuntimeError, ValueError) as exc:
        raise _fail(exc) from exc

    if not res.get("queued"):
        return res
    if _job_alive(novel_id):
        res["job_alive"] = True
        return res

    def worker() -> None:
        try:
            video_pipe.drain_queue(novel_id)
        except StopJob:
            runlog.log("首帧队列已停止", kind="system")

    _start_background(novel_id, worker)
    return _wait_run_started(novel_id)


@app.post("/api/novels/{novel_id}/video/renders")
def video_enqueue_renders(novel_id: str, ep: int | None = None, force: bool = False) -> dict:
    """批量排「成片」（缺配音自动先补 TTS）。"""
    try:
        store.load_novel(novel_id)
        res = video_pipe.enqueue_renders(novel_id, ep=ep, force=force)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except (RuntimeError, ValueError) as exc:
        raise _fail(exc) from exc

    if not res.get("queued"):
        return res
    if _job_alive(novel_id):
        res["job_alive"] = True
        return res

    def worker() -> None:
        try:
            video_pipe.drain_queue(novel_id)
        except StopJob:
            runlog.log("成片队列已停止", kind="system")

    _start_background(novel_id, worker)
    return _wait_run_started(novel_id)


@app.post("/api/novels/{novel_id}/video/queue/clear")
def video_queue_clear(novel_id: str, ep: int | None = None) -> dict:
    """清空待执行队列（可只清某一集）：卡死/重复任务一键复位。"""
    try:
        store.load_novel(novel_id)
        return video_pipe.clear_queue(novel_id, ep=ep)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except Exception as exc:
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
    except Exception as exc:
        from app.video.workflow import WorkflowGateError

        if isinstance(exc, WorkflowGateError):
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if isinstance(exc, (RuntimeError, ValueError)):
            raise _fail(exc) from exc
        raise _fail(exc) from exc

    if _job_alive(novel_id):
        return video_pipe.status(novel_id)

    def worker() -> None:
        try:
            video_pipe.drain_queue(novel_id)
        except StopJob:
            runlog.log("视频队列已停止", kind="system")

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
            note=body.note or "",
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


@app.post("/api/novels/{novel_id}/video/episode/script")
def video_episode_script(novel_id: str, body: VideoEpisodeRewriteIn) -> dict:
    """✨ 生成本集剧本并切片：本集原文 + 大纲 → 导演扩写台词动作 → 拆成 3–5 秒的片。

    与 /episode/rewrite 同一条管线，但语义明确：0 片时点它就该长出切片。
    """
    try:
        store.load_novel(novel_id)
        return video_pipe.rewrite_episode(novel_id, ep=body.ep, note=body.note or "")
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except (RuntimeError, ValueError) as exc:
        raise _fail(exc) from exc


@app.get("/api/novels/{novel_id}/short-drama")
def get_short_drama(novel_id: str) -> dict:
    """短剧项目分集底稿（书桌/提纯页可见可改）。"""
    try:
        novel = store.load_novel(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    if normalize_format((novel.get("meta") or {}).get("format")) != FORMAT_SHORT_DRAMA:
        raise HTTPException(status_code=400, detail="仅短剧（short_drama）项目支持分集底稿；短篇/长篇请先显式改编为短剧")
    proj = video_pipe.load_project_public(novel_id) if video_pipe._has_project(novel_id) else None
    return {
        "ok": True,
        "novel": novel,
        "short_drama": novel.get("short_drama") or {},
        "story_bible": novel.get("story_bible") or {},
        "project": proj,
    }


@app.put("/api/novels/{novel_id}/short-drama")
def put_short_drama(novel_id: str, body: ShortDramaUpdateIn) -> dict:
    """保存短剧分集底稿 / 角色场景清单 / 画幅风格集数时长的修改。

    保留已锁定的 face_id / voice_id / scene_id / ref_images 与已有剪辑；
    已有逐场剧本标记待重新确认（不自动清空）。
    """
    try:
        return video_pipe.update_short_drama(novel_id, body.draft or {})
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except (RuntimeError, ValueError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/video/episode-script/generate")
def video_episode_script_generate(novel_id: str, body: EpisodeScriptGenerateIn) -> dict:
    """生成单集逐场剧本（集解析后、切片对镜前；120秒逐场稿，含台词/动作起势/倾听/站位/情绪/环境音）。"""
    try:
        store.load_novel(novel_id)
        return video_pipe.generate_episode_script(
            novel_id, ep=body.ep, note=body.note or "", force=body.force
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except (RuntimeError, ValueError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/video/episode-script/confirm")
def video_episode_script_confirm(novel_id: str, body: EpisodeScriptConfirmIn) -> dict:
    """保存/人工确认单集逐场剧本；确认后才能切片对镜，切片硬继承表演字段。"""
    try:
        store.load_novel(novel_id)
        return video_pipe.confirm_episode_script(
            novel_id,
            ep=body.ep,
            accepted=bool(body.accepted),
            script=body.script,
            note=body.note or "",
        )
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


class VideoCharacterAddIn(BaseModel):
    name: str
    appearance: str = ""
    role: str = ""
    gender: str = ""
    clothing: str = ""


@app.post("/api/novels/{novel_id}/video/characters")
def video_add_character(novel_id: str, body: VideoCharacterAddIn) -> dict:
    """手动添加角色到角色清单（集解析 / 定妆页）。不删除已有角色。"""
    try:
        store.load_novel(novel_id)
        return video_pipe.add_character(
            novel_id,
            name=body.name,
            appearance=body.appearance or "",
            role=body.role or "",
            gender=body.gender or "",
            clothing=body.clothing or "",
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    except (RuntimeError, ValueError) as exc:
        raise _fail(exc) from exc



class VideoPromptCharacterIn(BaseModel):
    name: str
    appearance: str = ""
    description_en: str = ""
    clothing: str = ""
    prompt_en: str = ""


class VideoPromptLocationIn(BaseModel):
    name: str = ""
    visual: str = ""
    lighting: str = ""
    time_of_day: str = ""
    prompt_en: str = ""


class VideoPromptsIn(BaseModel):
    characters: list[VideoPromptCharacterIn] = []
    locations: list[VideoPromptLocationIn] = []


@app.post("/api/novels/{novel_id}/video/prompts")
def video_update_prompts(novel_id: str, body: VideoPromptsIn) -> dict:
    """保存确认闸 / 定妆页手改的英文生图 Prompt（定妆与场景 BG 生成时生效）。"""
    try:
        store.load_novel(novel_id)
        return video_pipe.update_prompts(
            novel_id,
            characters=[c.model_dump() for c in body.characters],
            locations=[l.model_dump() for l in body.locations],
        )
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
        )
    except (RuntimeError, FileNotFoundError) as exc:
        raise _fail(exc) from exc


@app.post("/api/novels/{novel_id}/video/cast-review")
def video_cast_review(novel_id: str, body: VideoCastReviewIn) -> dict:
    """奶奶/爷爷等老年定妆人工核对闸：通过入库 / 退回重抽。"""
    try:
        store.load_novel(novel_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="找不到这部小说") from exc
    try:
        return video_pipe.resolve_cast_review(novel_id, name=body.name, approve=body.approve)
    except (RuntimeError, ValueError, FileNotFoundError) as exc:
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
