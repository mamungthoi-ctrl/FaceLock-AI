"""Model downloader & memory-buffer loader (immune to Windows Unicode path issues)."""

from __future__ import annotations

from pathlib import Path
from typing import Callable
import urllib.request

from .paths import app_root, data_root, is_frozen

YUNET_MODEL = "face_detection_yunet_2023mar.onnx"
SFACE_MODEL = "face_recognition_sface_2021dec.onnx"
FACE_LANDMARKER_MODEL = "face_landmarker.task"
HAND_LANDMARKER_MODEL = "hand_landmarker.task"
ANTISPOOF_V2_MODEL = "MiniFASNetV2.onnx"
ANTISPOOF_V1SE_MODEL = "MiniFASNetV1SE.onnx"

MODEL_URLS: dict[str, tuple[str, int]] = {
    YUNET_MODEL: (
        "https://github.com/opencv/opencv_zoo/raw/main/models/"
        "face_detection_yunet/face_detection_yunet_2023mar.onnx",
        100_000,
    ),
    SFACE_MODEL: (
        "https://github.com/opencv/opencv_zoo/raw/main/models/"
        "face_recognition_sface/face_recognition_sface_2021dec.onnx",
        10_000_000,
    ),
    FACE_LANDMARKER_MODEL: (
        "https://storage.googleapis.com/mediapipe-models/"
        "face_landmarker/face_landmarker/float16/latest/face_landmarker.task",
        1_000_000,
    ),
    HAND_LANDMARKER_MODEL: (
        "https://storage.googleapis.com/mediapipe-models/"
        "hand_landmarker/hand_landmarker/float16/latest/hand_landmarker.task",
        2_000_000,
    ),
    ANTISPOOF_V2_MODEL: (
        "https://github.com/yakhyo/face-anti-spoofing/releases/download/weights/MiniFASNetV2.onnx",
        1_000_000,
    ),
    ANTISPOOF_V1SE_MODEL: (
        "https://github.com/yakhyo/face-anti-spoofing/releases/download/weights/MiniFASNetV1SE.onnx",
        1_000_000,
    ),
}


def models_dir() -> Path:
    bundled = app_root() / "models"
    if bundled.exists() or not is_frozen():
        return bundled
    return data_root() / "models"


def model_path(name: str) -> Path:
    bundled = app_root() / "models" / name
    if bundled.exists():
        return bundled
    if is_frozen():
        return data_root() / "models" / name
    return bundled


def ensure_model(
    name: str,
    progress_cb: Callable[[str, float], None] | None = None,
) -> Path:
    url, min_bytes = MODEL_URLS[name]
    path = model_path(name)
    if path.exists() and path.stat().st_size >= min_bytes:
        return path

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")

    req = urllib.request.Request(url, headers={"User-Agent": "FaceLockAI/1.0"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        total = int(resp.headers.get("Content-Length") or 0)
        downloaded = 0
        with tmp_path.open("wb") as out:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                out.write(chunk)
                downloaded += len(chunk)
                if progress_cb and total > 0:
                    progress_cb(name, min(1.0, downloaded / total))

    if tmp_path.stat().st_size < min_bytes:
        tmp_path.unlink(missing_ok=True)
        raise RuntimeError(f"Tải mô hình {name} thất bại (kích thước không hợp lệ).")

    tmp_path.replace(path)
    if progress_cb:
        progress_cb(name, 1.0)
    return path


def ensure_all_models(
    progress_cb: Callable[[str, float], None] | None = None,
) -> tuple[Path, Path, Path, Path, Path]:
    return (
        ensure_model(YUNET_MODEL, progress_cb=progress_cb),
        ensure_model(SFACE_MODEL, progress_cb=progress_cb),
        ensure_model(FACE_LANDMARKER_MODEL, progress_cb=progress_cb),
        ensure_model(ANTISPOOF_V2_MODEL, progress_cb=progress_cb),
        ensure_model(ANTISPOOF_V1SE_MODEL, progress_cb=progress_cb),
    )


def load_model_bytes(name: str) -> bytes:
    return ensure_model(name).read_bytes()
