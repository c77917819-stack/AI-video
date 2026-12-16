"""集解析无模型强拦截 + 定妆页脏角色过滤。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from app.store import Store
from app.video import crew as crew_mod
from app.video.pipeline import VideoPipeline, costume_view_project, filter_costume_characters
from app.video.project import ensure_project, load_project, save_project
from app.video.workflow import mark_completed, sync_workflow

MSG = "未检测到本地大模型（Qwen），无法进行智能剧情提炼。请在设置中配置模型，或连接 11434 端口。"


class FakeLLM:
    def __init__(self, model: str, replies: list[dict] | None = None):
        self.model = model
        self.replies = list(replies or [])
        self.calls = 0

    def chat_json(self, messages, temperature=None, max_tokens=None):
        self.calls += 1
        if not self.model:
            raise RuntimeError("还没有选择模型")
        if self.replies:
            return self.replies.pop(0)
        return {}


def _outline(n: int) -> dict:
    return {
        "logline": "测试",
        "episodes": [
            {"index": i, "title": f"第{i}集标题", "summary": f"第{i}集剧情摘要，主角反击。", "hook": "钩子"}
            for i in range(1, n + 1)
        ],
    }


ASSETS = {
    "characters": [{"name": "林晚", "role": "主角", "appearance": "长发"}],
    "locations": [{"name": "旧码头", "visual": "雨夜码头"}],
}


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir="/tmp/aivideo-nofb")
        self.store = Store(Path(self.tmp.name))
        novel = self.store.create_novel({"title": "测试短剧", "format": "short_drama"})
        self.nid = novel["id"] if "id" in novel else novel["meta"]["id"]
        novel = self.store.load_novel(self.nid)
        novel["chapters"] = [
            {"number": i, "title": f"第{i}章", "text": f"第{i}章正文。" * 30} for i in range(1, 5)
        ]
        self.store.save_novel(novel)
        proj = ensure_project(self.store.root, self.nid, title="测试短篇")
        proj["novel_analysis"] = {"done": True, "characters": [{"name": "林夏"}]}
        mark_completed(proj, "analyze_novel")
        proj["episode_count_locked"] = True
        proj["episode_count_target"] = 3
        proj["episode_sec"] = 60
        proj["episode_plan"] = {"episode_count": 3, "episode_sec": 60, "user_locked": True}
        mark_completed(proj, "purify")
        sync_workflow(proj)
        save_project(self.store.root, proj)

    def tearDown(self):
        self.tmp.cleanup()

    def pipe(self, llm: FakeLLM) -> VideoPipeline:
        return VideoPipeline(self.store, llm_factory=lambda role: llm)

    def proj(self) -> dict:
        return load_project(self.store.root, self.nid)


class NoModelEpisodeParseTests(_Base):
    def test_message_exact(self):
        self.assertEqual(crew_mod.NO_LOCAL_MODEL_MSG, MSG)

    def test_no_model_errors_and_writes_no_outline(self):
        llm = FakeLLM("")
        with self.assertRaises(crew_mod.LocalModelUnavailable) as cm:
            self.pipe(llm).parse_episodes(self.nid)
        self.assertEqual(str(cm.exception), MSG)
        p = self.proj()
        self.assertFalse((p.get("episode_outline") or {}).get("episodes"))
        self.assertNotIn("覆盖第", json.dumps(p, ensure_ascii=False))

    def test_model_set_but_returns_nothing_errors_no_outline(self):
        llm = FakeLLM("qwen", replies=[{}])
        with self.assertRaises(crew_mod.LocalModelUnavailable) as cm:
            self.pipe(llm).parse_episodes(self.nid)
        self.assertEqual(str(cm.exception), MSG)
        self.assertFalse((self.proj().get("episode_outline") or {}).get("episodes"))

    def test_partial_outline_not_filled_from_ledger(self):
        partial = _outline(3)
        partial["episodes"] = partial["episodes"][:2]
        with self.assertRaises(crew_mod.LocalModelUnavailable):
            self.pipe(FakeLLM("qwen", replies=[partial])).parse_episodes(self.nid)
        self.assertFalse((self.proj().get("episode_outline") or {}).get("episodes"))

    def test_outline_ok_but_no_assets_errors(self):
        with self.assertRaises(crew_mod.LocalModelUnavailable):
            self.pipe(FakeLLM("qwen", replies=[_outline(3), {}])).parse_episodes(self.nid)
        self.assertFalse((self.proj().get("episode_outline") or {}).get("episodes"))

    def test_partial_assets_allowed(self):
        only_chars = {"characters": [{"name": "林晚", "appearance": "长发"}]}
        out = self.pipe(FakeLLM("qwen", replies=[_outline(3), only_chars])).parse_episodes(self.nid)
        self.assertTrue(out["ok"])
        self.assertEqual([c["name"] for c in out["characters"]], ["林晚"])
        self.assertEqual(out["locations"], [])

    def test_full_llm_success(self):
        out = self.pipe(FakeLLM("qwen", replies=[_outline(3), ASSETS])).parse_episodes(self.nid)
        self.assertTrue(out["episode_outline"]["llm_used"])
        self.assertEqual(len(out["episode_outline"]["episodes"]), 3)

    def test_stale_fallback_outline_not_skipped(self):
        p = self.proj()
        p["episode_outline"] = {
            "done": True,
            "llm_used": False,
            "episodes": [{"index": 1, "summary": "覆盖第1–1章"}],
        }
        save_project(self.store.root, p)
        with self.assertRaises(crew_mod.LocalModelUnavailable):
            self.pipe(FakeLLM("")).parse_episodes(self.nid)


class CostumeFilterTests(_Base):
    def _dirty(self):
        p = self.proj()
        p["episode_outline"] = {"done": True, "llm_used": True, "episodes": [{"index": 1, "title": "a"}]}
        p["purify"] = {
            "characters": [
                {"name": "林晚"},
                {"name": "陈默"},
                {"name": "账本主人", "manual": True},
            ],
            "purify_steps": {"assets_from_outline": True},
        }
        p["setting_confirmed"] = True
        mark_completed(p, "episode_parse")
        p["locks"] = {
            "style": {},
            "characters": [
                {"name": "林夏"},
                {"name": "程远"},
                {"name": "林晚"},
                {"name": "陈默"},
                {"name": "账本主人", "manual": True, "source": "manual"},
                {"name": "主角", "source": "fallback"},
                {"name": "母亲", "manual": True, "source": "manual"},
            ],
        }
        sync_workflow(p)
        save_project(self.store.root, p)

    def test_status_filters_dirty_keeps_confirmed_and_manual(self):
        self._dirty()
        st = self.pipe(FakeLLM("")).status(self.nid)
        names = [c["name"] for c in st["project"]["locks"]["characters"]]
        self.assertEqual(names, ["林晚", "陈默", "账本主人", "母亲"])
        # 磁盘文件不被改写
        disk = [c["name"] for c in self.proj()["locks"]["characters"]]
        self.assertIn("主角", disk)
        self.assertIn("林夏", disk)

    def test_manual_added_after_freeze_kept(self):
        self._dirty()
        pipe = self.pipe(FakeLLM(""))
        pipe.add_character(self.nid, name="老周", appearance="码头看守")
        st = pipe.status(self.nid)
        names = [c["name"] for c in st["project"]["locks"]["characters"]]
        self.assertIn("老周", names)
        self.assertNotIn("主角", names)
        self.assertNotIn("程远", names)

    def test_confirmed_character_named_protagonist_kept(self):
        proj = {
            "setting_confirmed": True,
            "episode_outline": {"done": True},
            "purify": {"characters": [{"name": "主角"}, {"name": "陌生人"}]},
            "locks": {"characters": [{"name": "李明"}, {"name": "主角"}, {"name": "陌生人"}]},
        }
        names = [c["name"] for c in filter_costume_characters(proj, proj["locks"]["characters"])]
        self.assertEqual(names, ["主角", "陌生人"])

    def test_legacy_project_untouched_except_placeholder(self):
        proj = {"locks": {"characters": [{"name": "李明", "appearance": "x"}, {"name": "主角", "source": "fallback"}]}}
        view = costume_view_project(proj)
        self.assertEqual([c["name"] for c in view["locks"]["characters"]], ["李明"])


if __name__ == "__main__":
    unittest.main()
