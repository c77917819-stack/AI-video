"""Per-novel background job control: pause / stop / skip."""

from __future__ import annotations

import threading
import time


class StopJob(Exception):
    """User requested stop; abort the whole background task."""


class SkipChapter(Exception):
    """User requested skipping the current chapter."""


class JobControl:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state: dict[str, dict] = {}

    def _entry(self, novel_id: str) -> dict:
        item = self._state.get(novel_id)
        if item is None:
            item = {"pause": False, "stop": False, "skip": False}
            self._state[novel_id] = item
        return item

    def reset(self, novel_id: str) -> None:
        with self._lock:
            self._state[novel_id] = {"pause": False, "stop": False, "skip": False}

    def clear(self, novel_id: str) -> None:
        with self._lock:
            self._state.pop(novel_id, None)

    def snapshot(self, novel_id: str) -> dict:
        with self._lock:
            item = dict(self._entry(novel_id))
            return item

    def set_pause(self, novel_id: str, paused: bool) -> dict:
        with self._lock:
            item = self._entry(novel_id)
            item["pause"] = bool(paused)
            if not paused:
                # resuming clears a dangling skip intent unless stop is set
                pass
            return dict(item)

    def request_stop(self, novel_id: str) -> dict:
        with self._lock:
            item = self._entry(novel_id)
            item["stop"] = True
            item["pause"] = False
            return dict(item)

    def request_skip(self, novel_id: str) -> dict:
        with self._lock:
            item = self._entry(novel_id)
            item["skip"] = True
            item["pause"] = False
            return dict(item)

    def should_stop(self, novel_id: str) -> bool:
        with self._lock:
            return bool(self._entry(novel_id)["stop"])

    def consume_skip(self, novel_id: str) -> bool:
        with self._lock:
            item = self._entry(novel_id)
            if item["skip"]:
                item["skip"] = False
                return True
            return False

    def wait_while_paused(self, novel_id: str, *, poll: float = 0.4) -> None:
        from app import runlog

        announced = False
        while True:
            with self._lock:
                item = self._entry(novel_id)
                if item["stop"]:
                    raise StopJob("用户停止任务")
                if item["skip"]:
                    item["skip"] = False
                    raise SkipChapter("用户跳过当前章")
                paused = item["pause"]
            if not paused:
                if announced:
                    runlog.log("▶ 任务已继续", kind="system")
                return
            if not announced:
                runlog.log("⏸ 任务已暂停，等待继续…", kind="system")
                announced = True
            time.sleep(poll)

    def checkpoint(self, novel_id: str) -> None:
        """Call between phases/chapters."""
        self.wait_while_paused(novel_id)
        if self.should_stop(novel_id):
            raise StopJob("用户停止任务")
        if self.consume_skip(novel_id):
            raise SkipChapter("用户跳过当前章")


CONTROL = JobControl()
