import copy, json, tempfile, time
import unittest
from pathlib import Path
from app.store import Store
from app.video import pipeline as plmod
from app.video.pipeline import VideoPipeline
from app.video.project import load_project, save_project

class FakeWriteLLM:
    model = "fake-local"
    def chat(self, system, user, temperature=0.6, max_tokens=2048, **kw):
        if "观众模拟评分器" in system:
            import re as _re
            ids = _re.findall(r'"audience_id":\s*"([^"]+)"', user)
            return json.dumps({"results": [
                {"audience_id": aid, "continue_watch": True, "score": 7.8, "hook_score": 7.6,
                 "pacing_score": 7.7, "logic_score": 7.5, "toxins": ["结尾钩子还可再强"],
                 "highlights": ["对峙冲突升级", "台词更直接"], "comment": "比改写前更有冲突感"}
                for aid in ids
            ]}, ensure_ascii=False)
        if "大纲精修编辑" in system:
            if "长篇" in user:
                plan = [{"number": i, "title": f"第{i}章", "focus": f"第{i}章核心事件", "beats": ["起", "承", "转"], "hook": f"章末钩子{i}"} for i in range(1, 6)]
                return json.dumps({"chapter_plan": plan, "architecture_note": "", "change_summary": "强化长篇每章钩子"}, ensure_ascii=False)
            return json.dumps({
                "outline": {
                    "premise": "旧案重启：林澈发现录音笔线索",
                    "positioning": {"genre": "悬疑", "tone": "冷峻"},
                    "chapter_plan": [
                        {"number": 1, "title": "旧案", "focus": "雨夜发现线索", "beats": ["雨夜", "线索", "钩子"], "hook": "录音响起"},
                        {"number": 2, "title": "对峙", "focus": "当面对峙", "beats": ["对峙", "揭秘"], "hook": "真相反转"},
                    ],
                },
                "change_summary": "强化短篇大纲钩子与冲突",
            }, ensure_ascii=False)
        if "小说精修编辑" in system:
            import re as _re
            m = _re.search(r"【第(\d+)章】", user)
            num = int(m.group(1)) if m else 1
            return json.dumps({
                "number": num, "title": "旧案" if num == 1 else "对峙",
                "text": ("改写后的第%d章正文：雨夜旧案线索提前抛出，林澈与苏婉对峙冲突升级，章末留下录音笔钩子。" % num) * 12,
                "summary": "第%d章强化开篇冲突与章末钩子" % num,
                "change_summary": "加强开篇冲突与章末钩子",
            }, ensure_ascii=False)
        if "短剧逐场剧本的精修编剧" in system:
            # return a local rewrite of first shot with same shot_id; editable only
            return json.dumps({
                "scene": {
                    "summary": "林澈当众揭穿合同陷阱，冲突升级",
                    "shots": [
                        {
                            "shot_id": "E01_S01_01",
                            "dialogue": "你终于来了，今天必须把话说清楚！",
                            "visual": "林澈猛地起身，手指点在合同上逼近苏婉，目光锋利",
                            "emotion": "压迫、愤怒",
                            "body_motion_en": "stands up abruptly and points at the contract while stepping closer",
                            "camera_motion_en": "slow push-in",
                        }
                    ],
                },
                "change_summary": "第1场第1镜加强冲突台词与起身压迫动作",
            }, ensure_ascii=False)
        return "{}"

def wait_job(pipe, nid, timeout=20):
    t0=time.time()
    while time.time()-t0 < timeout:
        st=pipe.audience_get(nid)
        j=st.get("job") or {}
        if not j.get("running") and j.get("phase") in {"done","error"}:
            return st, j
        time.sleep(0.1)
    raise TimeoutError(pipe.audience_get(nid).get("job"))


class AudienceClosedLoopTests(unittest.TestCase):
    def test_closed_loop(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=Store(Path(tmp))
            novel=store.create_novel({"title":"雨夜对峙·测试短剧","topic":"职场合同对峙","format":"short_drama","genre":"都市/职场"})
            nid=novel["id"]
            novel["short_drama"]={
                "episode_count":1,"episode_sec":120,"aspect":"9:16","style":"live",
                "episodes":[{"index":1,"title":"第1集 合同陷阱","summary":"林澈发现合同被调包当众对峙。","core_conflict":"合同陷阱","hook":"苏婉亮出录音笔","visual_anchor":"雨夜出租屋","key_props":["合同","录音笔"],"target_sec":120}],
                "characters":[{"name":"林澈","role":"男主","identity":"程序员","face_id":"face_lin_001","voice_id":"voice_lin_001"}],
                "locations":[{"name":"出租屋","scene_id":"scene_room_001","lighting":"冷白顶灯","time_of_day":"夜"}],
            }
            store.save_novel(novel)
            pipe=VideoPipeline(store, llm_factory=lambda role: FakeWriteLLM())
            proj=pipe.create_or_open(nid)
            proj=load_project(store.root, nid)
            scene1={
                "scene_no":1,"scene_id":"E01_S01","title":"合同对峙","location":"出租屋","time_of_day":"夜","lighting":"冷白顶灯",
                "summary":"林澈拿出合同质问苏婉，气氛紧张","emotion":"紧张","ambient_sfx":"雨声",
                "composition_layout":"林澈左前，苏婉右后，二人过肩对峙",
                "cast":["林澈","苏婉"],
                "continuity":{"screen_direction":"林澈始终在画面左侧，苏婉在右侧","position_match":"林澈左、苏婉右"},
                "shots":[
                    {"shot_id":"E01_S01_01","shot_no":1,"target_sec":4.0,"framing":"medium","performance_type":"dialogue","scene_need":"推进冲突","shot_size":"medium shot","dialogue_mode":"on_screen","audio_policy":"sync","cast":["林澈","苏婉"],"speakers":["林澈"],"listeners":["苏婉"],"composition_layout":"林澈左、苏婉右","continuity":{"screen_direction":"左到右","position_match":"左林澈右苏婉"},"needs_lipsync":True,"lipsync_target":"林澈","start_pose_en":"holding the contract on the left","end_pose_en":"pointing at the contract","dialogue":"你来了。","visual":"林澈站在左侧举起合同，苏婉在右侧后退半步","action_desc_en":"a young man on the left holds up a contract while a woman on the right steps back in a rainy rented room","emotion":"压抑","ambient_sfx":"雨声","body_motion_en":"raises the contract and steps forward","camera_motion_en":"steady medium shot"},
                    {"shot_id":"E01_S01_02","shot_no":2,"target_sec":4.0,"framing":"close_up","performance_type":"reaction","scene_need":"情绪反应","shot_size":"close-up","dialogue_mode":"none","audio_policy":"ambient","cast":["苏婉"],"speakers":[],"listeners":[],"composition_layout":"苏婉居中","continuity":{"screen_direction":"右","position_match":"右侧"},"needs_lipsync":False,"lipsync_target":"","start_pose_en":"standing on the right","end_pose_en":"lowering her eyes","dialogue":"","visual":"苏婉冷静看着合同，手指轻轻敲击桌面","action_desc_en":"a calm woman on the right looks at the contract and taps the table","emotion":"冷静","ambient_sfx":"雨声与钟表声","body_motion_en":"taps the table slowly","camera_motion_en":"subtle push-in"},
                ],
            }
            script1={
                "episode":1,"title":"第1集 合同陷阱","source":"manual","generated_at":"2026-12-17T00:00:00+00:00",
                "confirmed":True,"confirmed_at":"2026-12-17T00:10:00+00:00","target_sec":120,"duration_sec":8.0,
                "strict_scene_bindings":True,"scenes":[scene1],
            }
            proj["episode_scripts"]=[script1]
            proj["episodes"]=[{
                "index":1,"status":"approved","assemble":"episodes/E01/episode.mp4",
                "clips":[
                    {"id":"E01_S01_01","scene_id":"E01_S01","shot_id":"E01_S01_01","status":"approved","assets":{"storyboard":"episodes/E01/clips/E01_S01_01/storyboard.png","tts":"episodes/E01/clips/E01_S01_01/voice.wav","clip":"episodes/E01/clips/E01_S01_01/clip.mp4"},"shot":copy.deepcopy(scene1["shots"][0])},
                    {"id":"E01_S01_02","scene_id":"E01_S01","shot_id":"E01_S01_02","status":"approved","assets":{"storyboard":"episodes/E01/clips/E01_S01_02/storyboard.png","tts":"episodes/E01/clips/E01_S01_02/voice.wav","clip":"episodes/E01/clips/E01_S01_02/clip.mp4"},"shot":copy.deepcopy(scene1["shots"][1])},
                ],
            }]
            proj["status"]="done"
            save_project(store.root, proj)

            # 1) run 200-audience review using deterministic fallback (use_llm=False for speed)
            r=pipe.audience_start_review(nid, ep=1, use_llm=False, concurrency=4)
            assert r["ok"] and r["job"]["running"]
            st, job=wait_job(pipe,nid)
            assert job["phase"]=="done", job
            run=st["latest_run"]
            assert run["kind"]=="full" and run["audience_count"]==200, (run.get("kind"), run.get("audience_count"))
            assert len(run["groups"])==10
            assert "overall_score" in run and "priority_targets" in run
            print("STEP1 full review OK", run["overall_score"], run["verdict_label"], "targets=", [t.get("target_id") for t in run.get("priority_targets") or []])

            # 2) propose targeted rewrite for scene E01_S01
            prop_res=pipe.audience_rewrite_propose(nid, target_id="E01_S01", instruction="加强第1场对峙冲突和台词压迫感，不改场地/光线/构图")
            prop=prop_res["proposal"]
            assert prop["target"]["mode"] == "scenes", prop["target"]
            assert prop["diff"]["change_count"] > 0
            assert prop["locks_preserved"] is True
            print("STEP2 propose OK", prop["proposal_id"], "changes=", prop["diff"]["change_count"])

            # 3) apply only after confirm; verify locks + stale + gate
            before=load_project(store.root, nid)
            orig_scene=before["episode_scripts"][0]["scenes"][0]
            res=pipe.audience_rewrite_confirm(nid, prop["proposal_id"], accepted=True, note="测试采用")
            after=load_project(store.root, nid)
            new_scene=after["episode_scripts"][0]["scenes"][0]
            for lf in ("scene_no","scene_id","location","time_of_day","lighting","composition_layout","continuity","cast"):
                assert new_scene.get(lf)==orig_scene.get(lf), (lf,new_scene.get(lf),orig_scene.get(lf))
            for i,(osh,nsh) in enumerate(zip(orig_scene["shots"], new_scene["shots"])):
                for lf in ("shot_id","shot_no","target_sec","framing","performance_type","scene_need","shot_size","dialogue_mode","audio_policy","cast","speakers","listeners","needs_lipsync","lipsync_target","start_pose_en","end_pose_en","composition_layout","continuity"):
                    assert nsh.get(lf)==osh.get(lf), (nsh.get("shot_id"), lf)
            assert new_scene["shots"][0]["dialogue"] != orig_scene["shots"][0]["dialogue"]
            assert after["episode_scripts"][0]["confirmed"] is False
            assert after["episode_scripts"][0]["stale"] is True
            clips=after["episodes"][0]["clips"]
            assert all(c.get("stale") is True for c in clips), clips
            assert clips[0]["shot"]["dialogue"] == new_scene["shots"][0]["dialogue"], clips[0]["shot"]
            assert clips[0]["scene_id"] == "E01_S01"
            assert after["episodes"][0]["stale"] is True
            g=after["audience"]["gate"]
            assert g["blocked"] is True and g["version_id"]=="v2" and g["affected_episodes"]==[1]
            assert res["stale_marked"]["clips"]==2
            print("STEP3 apply OK version=", g["version_id"], "clips stale=", res["stale_marked"])

            # 4) gate blocks storyboard/H3 enqueue
            blocked=False
            try:
                pipe.enqueue_storyboards(nid, ep=1)
            except Exception as e:
                blocked="观众审查改写闸门已锁定" in str(e)
                print("STEP4 gate block OK:", str(e)[:80])
            assert blocked

            # 5) sample recheck (10 leaders + 20-50 audience), using fallback for deterministic fast test
            r2=pipe.audience_recheck(nid, sample_n=20, use_llm=True, concurrency=4)
            assert r2["ok"]
            st2, job2=wait_job(pipe,nid)
            assert job2["phase"]=="done", job2
            lr=st2["last_recheck"]
            assert lr["sample_count"]==20 and lr["baseline_score"]>0
            print("STEP5 recheck OK", "passed=", lr["passed"], "score=", lr["overall_score"], "delta=", lr["score_delta"], "reasons=", lr["pass_reasons"])
            gate=st2["gate"]
            assert lr["passed"] is True and gate.get("recheck_passed") is True, (lr, gate)
            pipe.audience_confirm(nid, note="复检通过后人工确认")
            st3=pipe.audience_get(nid)
            assert st3["gate"]["blocked"] is False
            print("STEP5 release gate OK", st3["gate"]["reason"][:40])

            # 6) rollback to v1 restores baseline snapshot (scripts/clips/gate)
            rb=pipe.audience_rewrite_rollback(nid, "v1", note="测试回滚")
            after_rb=load_project(store.root, nid)
            assert after_rb["episode_scripts"][0]["confirmed"] is True
            assert after_rb["episodes"][0]["clips"][0].get("stale") is not True
            assert after_rb["episode_scripts"][0]["scenes"][0]["shots"][0]["dialogue"]==orig_scene["shots"][0]["dialogue"]
            assert rb["active_version"]=="v1"
            print("STEP6 rollback OK")

            # 7) short_story chapter + outline support smoke (no LLM fallback)
            story=store.create_novel({"title":"短篇测试","topic":"雨夜旧案","format":"short_story","genre":"悬疑"})
            sid=story["id"]
            story=store.load_novel(sid)
            story["chapters"]=[
                {"number":1,"title":"旧案","status":"committed","text":"林澈在雨夜发现旧案线索。"*20,"summary":"发现线索","outline":{"summary":"发现线索","beats":["雨夜","线索"],"hook":"录音响起"}},
                {"number":2,"title":"对峙","status":"committed","text":"林澈与苏婉对峙。"*20,"summary":"对峙","outline":{"summary":"对峙","beats":["对峙","揭秘"],"hook":"真相"}},
            ]
            story["short_story"]={"premise":"旧案重启","chapter_count":2,"chapter_plan":[{"number":1,"title":"旧案","summary":"发现线索"},{"number":2,"title":"对峙","summary":"对峙"}]}
            store.save_novel(story)
            r3=pipe.audience_start_review(sid, use_llm=False, concurrency=2)
            st_s, job_s=wait_job(pipe,sid)
            assert job_s["phase"]=="done" and st_s["latest_run"]["project_type"]=="short_story"
            assert st_s["latest_run"]["audience_count"]==200
            print("STEP7 short_story review OK", st_s["latest_run"]["overall_score"], st_s["latest_run"]["verdict_label"])

            # 8) short_story local chapter rewrite + confirm + rollback
            p_res=pipe.audience_rewrite_propose(sid, target_id="CH001", instruction="第1章加强开篇冲突与章末钩子")
            prop_s=p_res["proposal"]
            assert prop_s["target"]["mode"]=="chapters", prop_s["target"]
            pipe.audience_rewrite_confirm(sid, prop_s["proposal_id"], accepted=True, note="测试采用短篇章节改写")
            st_ch=store.load_novel(sid)
            ch1=st_ch["chapters"][0]
            if not ("改写后的第1章正文" in ch1["text"] and ch1.get("stale") is True):
                print("DEBUG prop target", prop_s["target"], "summary", prop_s.get("summary"))
                print("DEBUG ch1 keys", ch1.keys(), "text head", ch1["text"][:80], "stale", ch1.get("stale"))
                print("DEBUG gate", st_s.get("gate"))
            assert "改写后的第1章正文" in ch1["text"] and ch1.get("stale") is True
            assert ch1.get("audience_rewrite", {}).get("version_id") == "v2"
            assert len(st_ch["chapters"]) == 2
            print("STEP8 short_story chapter rewrite/confirm OK")
            pipe.audience_rewrite_rollback(sid, "v1", note="回滚")
            st_rb=store.load_novel(sid)
            assert "林澈在雨夜发现旧案线索" in st_rb["chapters"][0]["text"]
            print("STEP8 short_story rollback OK")

            # 8b) short_story outline rewrite
            p_out=pipe.audience_rewrite_propose(sid, target_id="OUTLINE", mode="outline", instruction="强化大纲钩子")
            assert p_out["proposal"]["target"]["mode"] == "outline"
            pipe.audience_rewrite_confirm(sid, p_out["proposal"]["proposal_id"], accepted=True, note="采用大纲改写")
            st_out=store.load_novel(sid)
            assert st_out["short_story"]["premise"] == "旧案重启：林澈发现录音笔线索"
            assert all(c.get("stale") is True for c in st_out["chapters"])
            print("STEP8b short_story outline rewrite OK")

            # 9) serial review smoke (same chapter/outline granularity)
            serial=store.create_novel({"title":"长篇测试","topic":"旧案","format":"serial","genre":"悬疑"})
            rid=serial["id"]
            serial=store.load_novel(rid)
            serial["chapters"]=[{"number":i,"title":f"第{i}章","status":"committed","text":"长篇正文段落。"*120,"outline":{"summary":f"第{i}章摘要","hook":f"钩子{i}","beats":["起","承","转"]}} for i in range(1,6)]
            store.save_novel(serial)
            r4=pipe.audience_start_review(rid, chapters=[1,2,3], use_llm=False, concurrency=2)
            st_serial, job_serial=wait_job(pipe,rid)
            assert job_serial["phase"]=="done" and st_serial["latest_run"]["project_type"]=="serial"
            assert st_serial["latest_run"]["audience_count"]==200
            print("STEP9 serial review OK", st_serial["latest_run"]["overall_score"], st_serial["latest_run"]["verdict_label"])
            # 10) serial outline rewrite + full_book chapter rewrite
            p_so=pipe.audience_rewrite_propose(rid, target_id="OUTLINE", mode="outline", instruction="强化长篇钩子")
            assert p_so["proposal"]["target"]["mode"] == "outline"
            pipe.audience_rewrite_confirm(rid, p_so["proposal"]["proposal_id"], accepted=True, note="长篇大纲改写")
            sr_out=store.load_novel(rid)
            assert all(c.get("stale") is True for c in sr_out["chapters"])
            p_fb=pipe.audience_rewrite_propose(rid, target_id="FULL_BOOK", mode="full_book", instruction="全书加强钩子")
            assert p_fb["proposal"]["target"]["mode"] == "full_book" and p_fb["proposal"]["diff"]["change_count"] >= 5
            pipe.audience_rewrite_confirm(rid, p_fb["proposal"]["proposal_id"], accepted=True, note="全书改写")
            sr_fb=store.load_novel(rid)
            assert all("改写后的第" in c["text"] for c in sr_fb["chapters"])
            print("STEP10 serial outline + full_book rewrite OK")
            print("ALL TESTS PASSED")


if __name__ == "__main__":
    unittest.main()
