"""High-speed threaded webcam capture for FaceLock AI (fast MJPG boot + zero-poll frame wakeup)."""

from __future__ import annotations

from dataclasses import dataclass
import threading
import time

import cv2
import numpy as np


@dataclass
class CameraFrame:
    frame_bgr: np.ndarray
    timestamp: float
    frame_id: int


class FaceCamera:
    """On-demand low-latency camera reader with backend caching and instant frame signaling."""

    # Remember the fastest working (camera_index, backend) across on-demand scan bursts!
    _cached_backend: dict[int, int] = {}

    def __init__(
        self,
        camera_index: int = 0,
        width: int = 640,
        height: int = 480,
        flip_horizontal: bool = True,
    ) -> None:
        self.camera_index = camera_index
        self.width = width
        self.height = height
        self.flip_horizontal = flip_horizontal

        self._cap: cv2.VideoCapture | None = None
        self._thread: threading.Thread | None = None
        self._stop_evt = threading.Event()
        self._cond = threading.Condition()
        self._latest: CameraFrame | None = None
        self._frame_id = 0
        self._running = False
        self._error: str | None = None

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def error(self) -> str | None:
        return self._error

    def start(self) -> bool:
        if self._running:
            return True
        self.stop()
        self._error = None
        self._stop_evt.clear()

        cap = None
        # Try configured camera first, then safely fall back to Camera #0 / #1
        indices_to_try = [self.camera_index]
        for fallback_idx in (0, 1):
            if fallback_idx not in indices_to_try:
                indices_to_try.append(fallback_idx)

        # Up to 2 full attempts: if Windows USB selective-suspend put the webcam to sleep,
        # attempt #2 after a 350ms USB resume pause cleanly wakes the hardware!
        for attempt in range(2):
            for try_idx in indices_to_try:
                default_backends = [cv2.CAP_DSHOW, cv2.CAP_MSMF, cv2.CAP_ANY]
                cached = self._cached_backend.get(try_idx) if attempt == 0 else None
                if cached in default_backends:
                    backends = [cached] + [b for b in default_backends if b != cached]
                else:
                    backends = default_backends

                for backend in backends:
                    # Try fast MJPG first; if driver rejects MJPG on wake, fall back to native format
                    for use_mjpg in (True, False):
                        c = None
                        try:
                            c = cv2.VideoCapture(try_idx, backend)
                            if c is not None and c.isOpened():
                                if use_mjpg:
                                    c.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
                                c.set(cv2.CAP_PROP_FRAME_WIDTH, float(self.width))
                                c.set(cv2.CAP_PROP_FRAME_HEIGHT, float(self.height))
                                c.set(cv2.CAP_PROP_FPS, 30.0)
                                c.set(cv2.CAP_PROP_BUFFERSIZE, 1)
                                # Gently re-trigger hardware autofocus on webcams that woke up soft/blurry
                                try:
                                    c.set(cv2.CAP_PROP_AUTOFOCUS, 1.0)
                                except Exception:
                                    pass

                                # Let auto-exposure ramp up out of dark cold-start frames (0ms extra in bright rooms!)
                                first_frame = None
                                for _ in range(8):
                                    ok, frame = c.read()
                                    if ok and frame is not None and frame.size > 0:
                                        first_frame = frame
                                        if float(np.mean(frame)) >= 26.0:
                                            break
                                if first_frame is not None:
                                    if self.flip_horizontal:
                                        first_frame = cv2.flip(first_frame, 1)
                                    with self._cond:
                                        self._frame_id += 1
                                        self._latest = CameraFrame(
                                            first_frame, time.monotonic(), self._frame_id
                                        )
                                        self._cond.notify_all()
                                    cap = c
                                    self.camera_index = try_idx
                                    self._cached_backend[try_idx] = backend
                                    break
                            if c is not None:
                                c.release()
                        except Exception:
                            if c is not None:
                                try:
                                    c.release()
                                except Exception:
                                    pass
                            continue
                    if cap is not None:
                        break
                if cap is not None:
                    break
            if cap is not None:
                break
            self._cached_backend.clear()
            if attempt == 0:
                time.sleep(0.35)

        if cap is None:
            self._error = (
                f"Không thể mở Camera #{self.camera_index}. "
                "Hãy kiểm tra webcam hoặc đóng ứng dụng khác đang dùng camera (như CamControl/Zoom)."
            )
            self._running = False
            return False

        self._cap = cap
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        return True

    def _loop(self) -> None:
        fails = 0
        while not self._stop_evt.is_set() and self._cap is not None:
            ok, frame = self._cap.read()
            if not ok or frame is None or frame.size == 0:
                fails += 1
                if fails > 45:
                    self._error = "Mất kết nối camera."
                    self._running = False
                    with self._cond:
                        self._cond.notify_all()
                    break
                time.sleep(0.010)
                continue
            fails = 0
            if self.flip_horizontal:
                frame = cv2.flip(frame, 1)
            with self._cond:
                self._frame_id += 1
                self._latest = CameraFrame(frame, time.monotonic(), self._frame_id)
                self._cond.notify_all()

    def read_latest(self, last_id: int = -1) -> CameraFrame | None:
        with self._cond:
            if self._latest is None or self._latest.frame_id == last_id:
                return None
            return self._latest

    def wait_for_frame(self, last_id: int = -1, timeout: float = 0.06) -> CameraFrame | None:
        """Block efficiently until a newer camera frame arrives (0ms polling latency!)."""
        with self._cond:
            if self._latest is not None and self._latest.frame_id != last_id:
                return self._latest
            self._cond.wait(timeout=timeout)
            if self._latest is not None and self._latest.frame_id != last_id:
                return self._latest
            return None

    def stop(self) -> None:
        self._stop_evt.set()
        with self._cond:
            self._cond.notify_all()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.2)
        self._thread = None
        if self._cap is not None:
            try:
                self._cap.release()
            except Exception:
                pass
            self._cap = None
        self._running = False
