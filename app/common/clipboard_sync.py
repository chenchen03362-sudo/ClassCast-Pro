"""控屏双向剪贴板共享公共模块 (ClassCast Pro v7.42)

仅在教师主动远程控制学生（共同操作 / 全权控制）期间启用，
观看模式及非控屏时段严格禁止读写与同步。

支持内容：
- 纯文本 (UTF-8，上限 512K 字符；若剪贴板同时包含文本和图片如 Word/Excel 选区，优先同步文本)
- 图片 (PNG via QImage，上限 6 MB；超大 4K 截图自动等比压缩以便顺利同步)

线程安全约束：
- read_qt_clipboard_payload / write_qt_clipboard_payload 只能在 Qt 主线程 (GUI 线程) 调用。
"""
import base64
import hashlib
import time

MAX_CLIP_TEXT_CHARS = 512_000
MAX_CLIP_IMAGE_BYTES = 6 * 1024 * 1024
MAX_CLIP_IMAGE_B64_LEN = int(MAX_CLIP_IMAGE_BYTES * 4 / 3) + 64
# 学生端剪贴板租约默认有效期（秒）：仅教师处于 共同操作/全权控制 时每 1.5s 续期一次；
# 若教师切到观看模式、关闭控屏窗口或异常断网，最迟 6 秒内学生端自动硬关闭剪贴板接口。
CLIP_LEASE_TTL_SEC = 6.0

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def compute_clip_hash(kind: str, data_bytes: bytes) -> str:
    """生成 24 位稳定内容指纹，用于防回环去重。"""
    h = hashlib.sha256()
    h.update(str(kind or "").encode("ascii", errors="ignore"))
    h.update(b":")
    h.update(data_bytes or b"")
    return h.hexdigest()[:24]


def normalize_clip_payload(raw) -> dict | None:
    """校验并规范化剪贴板载荷（纯文本或 PNG 图片）。无效/超限时返回 None。"""
    if not isinstance(raw, dict):
        return None
    kind = str(raw.get("kind") or "").strip().lower()
    if kind == "text":
        text = raw.get("text")
        if not isinstance(text, str) or not text:
            return None
        if len(text) > MAX_CLIP_TEXT_CHARS:
            return None
        data_bytes = text.encode("utf-8", errors="replace")
        return {
            "kind": "text",
            "text": text,
            "hash": compute_clip_hash("text", data_bytes),
            "size": len(data_bytes),
        }
    if kind == "image":
        b64 = raw.get("image_b64")
        if not isinstance(b64, str) or not b64 or len(b64) > MAX_CLIP_IMAGE_B64_LEN:
            return None
        try:
            raw_bytes = base64.b64decode(b64, validate=True)
        except Exception:
            try:
                raw_bytes = base64.b64decode(b64)
            except Exception:
                return None
        if not raw_bytes or len(raw_bytes) > MAX_CLIP_IMAGE_BYTES:
            return None
        if not raw_bytes.startswith(_PNG_MAGIC):
            return None
        clean_b64 = base64.b64encode(raw_bytes).decode("ascii")
        return {
            "kind": "image",
            "image_b64": clean_b64,
            "hash": compute_clip_hash("image", raw_bytes),
            "size": len(raw_bytes),
        }
    return None


def _encode_qimage_png(img) -> bytes | None:
    """将 QImage 编码为不超过 MAX_CLIP_IMAGE_BYTES 的 PNG 字节流。"""
    from PySide6.QtCore import QBuffer, QIODevice, Qt

    if img is None or img.isNull():
        return None

    def _to_png(qimg) -> bytes | None:
        buf = QBuffer()
        if not buf.open(QIODevice.WriteOnly):
            return None
        try:
            if not qimg.save(buf, "PNG"):
                return None
            return bytes(buf.data())
        finally:
            buf.close()

    raw = _to_png(img)
    if raw and len(raw) <= MAX_CLIP_IMAGE_BYTES:
        return raw

    # 超大高分屏截图按边长逐步等比缩放，保证仍能同步
    for max_dim in (2560, 1920, 1280, 960):
        w, h = img.width(), img.height()
        if w <= 0 or h <= 0:
            return None
        if max(w, h) <= max_dim:
            continue
        scaled = img.scaled(
            max_dim,
            max_dim,
            Qt.KeepAspectRatio,
            Qt.SmoothTransformation,
        )
        raw = _to_png(scaled)
        if raw and len(raw) <= MAX_CLIP_IMAGE_BYTES:
            return raw
    return None


def read_qt_clipboard_payload(retries: int = 3) -> dict | None:
    """读取当前 Qt 系统剪贴板（必须在 Qt 主线程调用）。

    优先级：
    1. 非空纯文本（兼容 Word/Excel/浏览器选区，避免被转成位图）
    2. 剪贴板图片（截图 / 复制图片），自动转 PNG
    3. 其他类型（如资源管理器复制的大文件句柄）不通过剪贴板同步，返回 None
    """
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        return None
    cb = app.clipboard()
    if cb is None:
        return None

    for attempt in range(max(1, int(retries))):
        try:
            md = cb.mimeData()
            if md is not None:
                if md.hasText():
                    text = md.text()
                    if isinstance(text, str) and text:
                        if len(text) > MAX_CLIP_TEXT_CHARS:
                            return None
                        data_bytes = text.encode("utf-8", errors="replace")
                        return {
                            "kind": "text",
                            "text": text,
                            "hash": compute_clip_hash("text", data_bytes),
                            "size": len(data_bytes),
                        }
                if md.hasImage():
                    img = cb.image()
                    raw = _encode_qimage_png(img)
                    if raw:
                        return {
                            "kind": "image",
                            "image_b64": base64.b64encode(raw).decode("ascii"),
                            "hash": compute_clip_hash("image", raw),
                            "size": len(raw),
                        }
            return None
        except Exception:
            if attempt + 1 < retries:
                time.sleep(0.03)
    return None


def write_qt_clipboard_payload(payload: dict, retries: int = 3) -> str | None:
    """将规范化载荷写入 Qt 系统剪贴板（必须在 Qt 主线程调用）。

    成功返回内容 hash，失败或载荷无效返回 None。
    """
    norm = normalize_clip_payload(payload)
    if norm is None:
        return None

    from PySide6.QtGui import QImage
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        return None
    cb = app.clipboard()
    if cb is None:
        return None

    kind = norm["kind"]
    for attempt in range(max(1, int(retries))):
        try:
            if kind == "text":
                cb.setText(norm["text"])
                return norm["hash"]
            if kind == "image":
                raw = base64.b64decode(norm["image_b64"])
                img = QImage()
                if not img.loadFromData(raw, "PNG") or img.isNull():
                    return None
                cb.setImage(img)
                return norm["hash"]
            return None
        except Exception:
            if attempt + 1 < retries:
                time.sleep(0.03)
    return None
