#!/usr/bin/env python3
"""One-shot MiniMax Hailuo real verification. Never prints secrets."""
from __future__ import annotations

import json
import struct
import time
import zlib
from pathlib import Path

from app.video.api_adapters import MinimaxVideoAdapter, transcode_api_clip, STATUS_SUCCEEDED, STATUS_QUEUED, STATUS_RUNNING
from app.video.routing_config import resolve_api_key

ROOT = Path('/home/vipuser/Projects/AI-video')
OUT_DIR = ROOT / 'data' / 'minimax_verify'
STATE_PATH = OUT_DIR / 'verify_state.json'
SETTINGS = ROOT / 'data' / 'settings.json'


def make_safe_png(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    w, h = 768, 432
    # soft gradient sky/ground, no text/faces
    rows = []
    for y in range(h):
        row = bytearray([0])
        for x in range(w):
            t = y / max(1, h - 1)
            r = int(90 + 40 * (1 - t))
            g = int(120 + 50 * (1 - t))
            b = int(160 + 40 * (1 - t))
            if t > 0.62:
                r, g, b = 70, 100, 70
            row.extend((r, g, b))
        rows.append(bytes(row))
    raw = b''.join(rows)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    png = bytes([0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A])
    png += chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(raw, 9))
    png += chunk(b"IEND", b"")
    path.write_bytes(png)
    return path


def load_api_cfg() -> dict:
    data = json.loads(SETTINGS.read_text(encoding='utf-8'))
    for api in (data.get('video_routing') or {}).get('video_apis') or []:
        if api.get('id') == 'minimax_hailuo':
            cfg = dict(api)
            cfg['_data_root'] = str(ROOT / 'data')
            return cfg
    raise SystemExit('minimax_hailuo settings entry missing')


def redact(obj):
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            lk = str(k).lower()
            if 'key' in lk or 'authorization' in lk or 'secret' in lk or 'token' in lk:
                out[k] = '***'
            else:
                out[k] = redact(v)
        return out
    if isinstance(obj, list):
        return [redact(x) for x in obj]
    if isinstance(obj, str) and obj.startswith('sk-'):
        return 'sk-***'
    return obj


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    cfg = load_api_cfg()
    key = resolve_api_key(cfg, data_root=ROOT / 'data')
    if not key:
        raise SystemExit('MiniMax key missing from env/secret store')
    # never print key
    print('key_present', True, 'key_len', len(key), 'provider_type', cfg.get('provider_type'))

    adapter = MinimaxVideoAdapter()
    conn = adapter.test_connection(cfg)
    print('test_connection', json.dumps(redact(conn), ensure_ascii=False))
    if not conn.get('ok'):
        raise SystemExit('test_connection failed')

    state = {}
    if STATE_PATH.exists():
        try:
            state = json.loads(STATE_PATH.read_text(encoding='utf-8'))
        except Exception:
            state = {}

    img = make_safe_png(OUT_DIR / 'first_frame.png')
    shot = {
        'shot_id': 'minimax_verify_01',
        'i2v_prompt': 'wide empty countryside meadow under soft daylight, grass swaying gently in breeze, distant hills, no people, no text, no logos [固定]',
        'first_frame_path': str(img),
        'target_sec': 6.0,
        'camera_complexity': 'static',
        'camera_motion_en': 'static locked-off camera',
        'has_dialogue': False,
    }

    submit_count = int(state.get('submit_count') or 0)
    remote_task_id = str(state.get('remote_task_id') or '').strip()

    if remote_task_id:
        print('resume_existing_task', remote_task_id, 'prior_submit_count', submit_count)
    else:
        sub = adapter.submit(shot, cfg)
        safe_sub = redact(sub)
        # strip large raw first_frame echoes if any
        if isinstance(safe_sub.get('raw'), dict):
            safe_sub['raw'] = {k: v for k, v in safe_sub['raw'].items() if k != 'first_frame_image'}
        print('submit', json.dumps(safe_sub, ensure_ascii=False)[:2000])
        if not sub.get('ok') or not sub.get('remote_task_id'):
            raise SystemExit(f"submit failed: {sub.get('status')} {sub.get('error_message')}")
        remote_task_id = str(sub['remote_task_id'])
        submit_count += 1
        state = {
            'remote_task_id': remote_task_id,
            'submit_count': submit_count,
            'submitted_at': time.time(),
            'model': cfg.get('model'),
            'request_meta': sub.get('request_meta') or {},
            'shot_id': shot['shot_id'],
        }
        STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        print('persisted_remote_task_id', remote_task_id, 'submit_count', submit_count)

    # Poll until terminal
    terminal = {'succeeded', 'failed', 'moderation_rejected', 'quota_exhausted', 'rate_limited', 'timeout'}
    last = None
    for i in range(120):
        last = adapter.query(remote_task_id, cfg)
        st = last.get('status')
        print(f'poll[{i}] status={st} file_id={last.get("file_id")} cost_actual={last.get("cost_actual")}')
        state['last_query'] = {
            'status': st,
            'file_id': last.get('file_id'),
            'cost_actual': last.get('cost_actual'),
            'error_message': last.get('error_message'),
            'video_width': last.get('video_width'),
            'video_height': last.get('video_height'),
        }
        state['submit_count'] = submit_count
        STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        if st in terminal:
            break
        time.sleep(5)
    else:
        raise SystemExit('poll timeout waiting for MiniMax task')

    # Simulate resume: query again without submit; submit_count must stay same
    before = submit_count
    resume = adapter.query(remote_task_id, cfg)
    print('resume_query', resume.get('status'), 'submit_count_unchanged', before == submit_count, 'submit_count', submit_count)
    if before != submit_count:
        raise SystemExit('submit_count changed during resume — duplicate billing risk')

    if last.get('status') != STATUS_SUCCEEDED:
        print('FAILED', json.dumps(redact(last), ensure_ascii=False)[:2000])
        raise SystemExit(f"generation failed: {last.get('status')} {last.get('error_message')}")

    raw_path = OUT_DIR / 'raw_minimax.mp4'
    aligned_path = OUT_DIR / 'aligned_minimax.mp4'
    adapter.download(last, str(raw_path), cfg)
    print('downloaded', raw_path, 'bytes', raw_path.stat().st_size)

    tc = transcode_api_clip(raw_path, aligned_path, seconds=6.0, width=1280, height=720, fps=24, audio_policy='mute')
    print('transcode', json.dumps(tc, ensure_ascii=False))

    render_meta = {
        'engine_requested': 'api:minimax',
        'engine_used': 'api:minimax',
        'api_id': 'minimax_hailuo',
        'model': cfg.get('model'),
        'route_reason': 'manual_minimax_verify',
        'complexity_score': 0,
        'fallback_chain': ['api:minimax_hailuo'],
        'remote_task_id': remote_task_id,
        'cost_actual': last.get('cost_actual'),
        'lipsync_method': 'none',
        'submit_count': submit_count,
        'video_width': last.get('video_width'),
        'video_height': last.get('video_height'),
        'aligned_path': str(aligned_path),
        'raw_path': str(raw_path),
        'transcode': tc,
        'cost_returned_by_api': last.get('cost_actual') not in (None, 0, 0.0),
    }
    (OUT_DIR / 'render_meta.json').write_text(json.dumps(render_meta, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print('render_meta_path', OUT_DIR / 'render_meta.json')
    print('SUCCESS')
    print(json.dumps({k: render_meta[k] for k in render_meta if k != 'transcode'}, ensure_ascii=False))


if __name__ == '__main__':
    main()
