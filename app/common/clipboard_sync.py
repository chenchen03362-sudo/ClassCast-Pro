"""控屏双向剪贴板共享公共模块 (ClassCast Pro v7.45)

仅在教师主动远程控制学生（共同操作 / 全权控制）期间启用，
观看模式及非控屏时段严格禁止读写与同步。

支持内容：
- 文件 / 文件夹 (Windows CF_HDROP / QMimeData URLs，流式分块传输，单次上限 1 GB / 500 项，自动保留目录结构与修改时间)
- 截图 / 图片 (支持 image/png、PNG、QImage、Windows PIL.ImageGrab 兜底，上限 15 MB，超大 4K 截图自动等比压缩)
- 纯文本 (UTF-8，上限 512K 字符；Word/Excel 富文本选区优先同步文本)

线程安全约束：
- read_qt_clipboard_payload / write_qt_clipboard_payload 只能在 Qt 主线程 (GUI 线程) 调用。
"""
from __future__ import annotations

import base64
import ctypes
import hashlib
import io
import json
import os
import shutil
import tempfile
import time
import uuid
from pathlib import Path
from typing import Callable, Optional

MAX_CLIP_TEXT_CHARS = 512_000
MAX_CLIP_IMAGE_BYTES = 15 * 1024 * 1024
MAX_CLIP_IMAGE_B64_LEN = int(MAX_CLIP_IMAGE_BYTES * 4 / 3) + 128
MAX_CLIP_FILES_BYTES = 1024 * 1024 * 1024  # 1 GB per clipboard file copy
MAX_CLIP_REV_FILES_BYTES = 250 * 1024 * 1024  # 250 MB over Wi-Fi reverse relay
MAX_CLIP_FILE_COUNT = 500
# 学生端剪贴板租约默认有效期（秒）：仅教师处于 共同操作/全权控制 时每 1.5s 续期一次；
# 若教师切到观看模式、关闭控屏窗口或异常断网，最迟 6 秒内学生端自动硬关闭剪贴板接口。
CLIP_LEASE_TTL_SEC = 6.0

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_IMAGE_FILE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".bmp", ".webp", ".gif"})
_OFFICE_TEXT_FORMATS = (
    "Rich Text Format",
    "Biff8",
    "Biff12",
    "XML Spreadsheet",
    "Csv",
    "application/x-qt-windows-mime;value=\"XML Spreadsheet\"",
    "application/x-qt-windows-mime;value=\"Rich Text Format\"",
)


def compute_clip_hash(kind: str, data_bytes: bytes) -> str:
    """生成 24 位稳定内容指纹，用于防回环去重。"""
    h = hashlib.sha256()
    h.update(str(kind or "").encode("ascii", errors="ignore"))
    h.update(b":")
    h.update(data_bytes or b"")
    return h.hexdigest()[:24]


def format_clip_size(num_bytes: int) -> str:
    b = max(0, int(num_bytes or 0))
    if b >= 1024 * 1024 * 1024:
        return f"{b / (1024 ** 3):.2f} GB"
    if b >= 1024 * 1024:
        return f"{b / (1024 ** 2):.1f} MB"
    if b >= 1024:
        return f"{b / 1024:.0f} KB"
    return f"{b} B"


def get_clip_cache_root() -> Path:
    """选择本地剪贴板文件暂存目录（优先可用非 C 盘，其次系统临时目录），支持测试环境变量隔离。"""
    override = (os.environ.get("CLASSCAST_CLIP_CACHE_DIR") or "").strip()
    if override:
        p = Path(override)
        p.mkdir(parents=True, exist_ok=True)
        return p

    if os.name == "nt":
        best_drive: Optional[Path] = None
        best_free = -1
        try:
            k32 = ctypes.windll.kernel32
            for letter in "DEFGHIJKLMNOPQRSTUVWXYZ":
                root_s = f"{letter}:\\"
                if not os.path.exists(root_s):
                    continue
                # DRIVE_FIXED == 3
                if int(k32.GetDriveTypeW(root_s)) != 3:
                    continue
                try:
                    usage = shutil.disk_usage(root_s)
                    if usage.free > best_free and usage.free > 512 * 1024 * 1024:
                        cand = Path(root_s) / "ClassCastPro_ClipCache"
                        cand.mkdir(parents=True, exist_ok=True)
                        best_free = usage.free
                        best_drive = cand
                except Exception:
                    continue
        except Exception:
            pass
        if best_drive is not None:
            return best_drive

    p = Path(tempfile.gettempdir()) / "ClassCastPro_ClipCache"
    p.mkdir(parents=True, exist_ok=True)
    return p


def prune_clip_cache(max_age_sec: float = 6 * 3600) -> None:
    """清理超过 6 小时的历史剪贴板暂存目录，避免占用磁盘空间。"""
    try:
        root = get_clip_cache_root()
        now = time.time()
        for child in root.iterdir():
            if not child.is_dir():
                continue
            try:
                if (now - child.stat().st_mtime) > max_age_sec:
                    shutil.rmtree(child, ignore_errors=True)
            except Exception:
                pass
    except Exception:
        pass


def sanitize_clip_rel_path(rel: str) -> Optional[Path]:
    """校验剪贴板清单中的相对路径，严防目录穿越或绝对路径写入。"""
    raw = str(rel or "").replace("\\", "/").strip()
    if not raw or raw.startswith("/") or ":" in raw:
        return None
    parts = [seg for seg in raw.split("/") if seg not in ("", ".")]
    if not parts or any(seg == ".." for seg in parts):
        return None
    return Path(*parts)


def _compute_files_manifest_hash(entries: list[dict]) -> str:
    canon = [
        [str(e.get("rel") or ""), bool(e.get("is_dir", False)), int(e.get("size", 0) or 0), int(e.get("mtime_ns", 0) or 0)]
        for e in entries
    ]
    raw = json.dumps(canon, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return compute_clip_hash("files", raw)


def build_files_clip_payload(
    paths: list,
    token: str = "",
    max_total_bytes: int = MAX_CLIP_FILES_BYTES,
    max_file_count: int = MAX_CLIP_FILE_COUNT,
) -> tuple[Optional[dict], dict[int, Path]]:
    """根据本地文件/文件夹路径列表构建轻量剪贴板清单与 {entry_id -> Path} 映射。"""
    if not paths:
        return None, {}
    unique_roots: list[Path] = []
    seen_real: set[str] = set()
    for raw_p in paths:
        try:
            p = Path(str(raw_p))
            if not p.exists() or p.is_symlink():
                continue
            key = os.path.normcase(str(p.resolve()))
            if key in seen_real:
                continue
            seen_real.add(key)
            unique_roots.append(p)
        except Exception:
            continue
    if not unique_roots:
        return None, {}

    entries: list[dict] = []
    file_map: dict[int, Path] = {}
    root_names: list[str] = []
    used_root_lower: set[str] = set()
    total_size = 0
    file_count = 0

    def _alloc_root_name(p: Path) -> str:
        base = p.name or "file"
        safe = "".join(c for c in base if c not in r'\/:*?"<>|').strip() or "file"
        if safe.lower() not in used_root_lower:
            used_root_lower.add(safe.lower())
            return safe
        stem = p.stem if p.is_file() else safe
        suf = p.suffix if p.is_file() else ""
        for idx in range(2, 1000):
            cand = f"{stem}_{idx}{suf}"
            if cand.lower() not in used_root_lower:
                used_root_lower.add(cand.lower())
                return cand
        return f"{safe}_{uuid.uuid4().hex[:4]}"

    for root_p in unique_roots:
        rname = _alloc_root_name(root_p)
        root_names.append(rname)
        if root_p.is_file():
            try:
                st = root_p.stat()
            except Exception:
                continue
            fsize = int(st.st_size)
            total_size += fsize
            file_count += 1
            if total_size > max_total_bytes or len(entries) >= max_file_count:
                return None, {}
            eid = len(entries)
            entries.append(
                {
                    "id": eid,
                    "rel": rname,
                    "size": fsize,
                    "is_dir": False,
                    "mtime_ns": int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))),
                }
            )
            file_map[eid] = root_p
        elif root_p.is_dir():
            if len(entries) >= max_file_count:
                return None, {}
            entries.append({"id": len(entries), "rel": rname, "size": 0, "is_dir": True, "mtime_ns": 0})
            for cur_dir, sub_dirs, sub_files in os.walk(root_p, followlinks=False):
                sub_dirs.sort()
                sub_files.sort()
                cur_p = Path(cur_dir)
                rel_dir = cur_p.relative_to(root_p)
                for sd in sub_dirs:
                    dp = cur_p / sd
                    if dp.is_symlink():
                        continue
                    if len(entries) >= max_file_count:
                        return None, {}
                    rel_posix = (Path(rname) / rel_dir / sd).as_posix()
                    entries.append({"id": len(entries), "rel": rel_posix, "size": 0, "is_dir": True, "mtime_ns": 0})
                for sf in sub_files:
                    fp = cur_p / sf
                    if fp.is_symlink():
                        continue
                    try:
                        st = fp.stat()
                    except Exception:
                        continue
                    fsize = int(st.st_size)
                    total_size += fsize
                    file_count += 1
                    if total_size > max_total_bytes or len(entries) >= max_file_count:
                        return None, {}
                    rel_posix = (Path(rname) / rel_dir / sf).as_posix()
                    eid = len(entries)
                    entries.append(
                        {
                            "id": eid,
                            "rel": rel_posix,
                            "size": fsize,
                            "is_dir": False,
                            "mtime_ns": int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))),
                        }
                    )
                    file_map[eid] = fp

    if not entries:
        return None, {}

    tok = str(token or "").strip() or uuid.uuid4().hex[:12]
    h = _compute_files_manifest_hash(entries)
    payload = {
        "kind": "files",
        "token": tok,
        "hash": h,
        "roots": root_names,
        "entries": entries,
        "total_size": total_size,
        "file_count": file_count,
        "size": total_size,
    }
    return payload, file_map


def normalize_clip_payload(raw) -> Optional[dict]:
    """校验并规范化剪贴板载荷（纯文本 / PNG 图片 / 文件清单）。无效或超限时返回 None。"""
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
    if kind == "files":
        tok = str(raw.get("token") or "").strip()
        roots_in = raw.get("roots")
        entries_in = raw.get("entries")
        if not tok or not isinstance(roots_in, list) or not isinstance(entries_in, list):
            return None
        if not roots_in or not entries_in or len(entries_in) > MAX_CLIP_FILE_COUNT:
            return None
        clean_roots: list[str] = []
        for r in roots_in:
            sp = sanitize_clip_rel_path(str(r or ""))
            if sp is None or len(sp.parts) != 1:
                return None
            clean_roots.append(sp.parts[0])
        clean_entries: list[dict] = []
        total_size = 0
        file_count = 0
        for e in entries_in:
            if not isinstance(e, dict):
                return None
            sp = sanitize_clip_rel_path(str(e.get("rel") or ""))
            if sp is None:
                return None
            is_dir = bool(e.get("is_dir", False))
            sz = max(0, int(e.get("size", 0) or 0))
            if not is_dir:
                total_size += sz
                file_count += 1
            if total_size > MAX_CLIP_FILES_BYTES:
                return None
            clean_entries.append(
                {
                    "id": int(e.get("id", len(clean_entries))),
                    "rel": sp.as_posix(),
                    "size": 0 if is_dir else sz,
                    "is_dir": is_dir,
                    "mtime_ns": max(0, int(e.get("mtime_ns", 0) or 0)),
                }
            )
        out = {
            "kind": "files",
            "token": tok,
            "hash": _compute_files_manifest_hash(clean_entries),
            "roots": clean_roots,
            "entries": clean_entries,
            "total_size": total_size,
            "file_count": file_count,
            "size": total_size,
        }
        if raw.get("download_base"):
            out["download_base"] = str(raw.get("download_base")).strip()
        if raw.get("via_rev"):
            out["via_rev"] = True
        return out
    return None


def _encode_qimage_png(img) -> Optional[bytes]:
    """将 QImage 编码为不超过 MAX_CLIP_IMAGE_BYTES 的 PNG 字节流。"""
    from PySide6.QtCore import QBuffer, QIODevice, Qt

    if img is None or img.isNull():
        return None

    def _to_png(qimg) -> Optional[bytes]:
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
    for max_dim in (2560, 1920, 1440, 1080):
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


def _extract_clipboard_png_bytes(cb, md) -> Optional[bytes]:
    """尽可能无损且全面地提取剪贴板图片（兼容 Win+Shift+S / 微信 / QQ / Snipaste / Chrome / PS）。"""
    # 1) 优先直接读取原生 PNG 字节（零重编码、保留透明通道）
    for fmt in ("image/png", "PNG", "application/x-qt-windows-mime;value=\"PNG\""):
        try:
            if md.hasFormat(fmt):
                raw = bytes(md.data(fmt))
                if raw.startswith(_PNG_MAGIC):
                    if len(raw) <= MAX_CLIP_IMAGE_BYTES:
                        return raw
                    from PySide6.QtGui import QImage

                    qimg = QImage()
                    if qimg.loadFromData(raw, "PNG") and not qimg.isNull():
                        enc = _encode_qimage_png(qimg)
                        if enc:
                            return enc
        except Exception:
            pass

    # 2) Qt 原生 cb.image()
    try:
        qimg = cb.image()
        if qimg is not None and not qimg.isNull():
            enc = _encode_qimage_png(qimg)
            if enc:
                return enc
    except Exception:
        pass

    # 3) QMimeData.imageData() (兼容 QImage / QPixmap)
    try:
        from PySide6.QtGui import QImage, QPixmap

        idata = md.imageData()
        if isinstance(idata, QImage) and not idata.isNull():
            enc = _encode_qimage_png(idata)
            if enc:
                return enc
        if isinstance(idata, QPixmap) and not idata.isNull():
            enc = _encode_qimage_png(idata.toImage())
            if enc:
                return enc
    except Exception:
        pass

    # 4) Windows 兜底：PIL.ImageGrab.grabclipboard() 捕获 Qt6 偶发漏读的 CF_DIBV5 / CF_BITMAP
    if os.name == "nt":
        try:
            from PIL import Image, ImageGrab

            grabbed = ImageGrab.grabclipboard()
            if isinstance(grabbed, Image.Image):
                buf = io.BytesIO()
                grabbed.save(buf, format="PNG")
                raw = buf.getvalue()
                if raw.startswith(_PNG_MAGIC) and len(raw) <= MAX_CLIP_IMAGE_BYTES:
                    return raw
                for max_dim in (2560, 1920, 1440, 1080):
                    if max(grabbed.size) <= max_dim:
                        continue
                    im2 = grabbed.copy()
                    im2.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
                    buf = io.BytesIO()
                    im2.save(buf, format="PNG")
                    raw = buf.getvalue()
                    if raw.startswith(_PNG_MAGIC) and len(raw) <= MAX_CLIP_IMAGE_BYTES:
                        return raw
        except Exception:
            pass
    return None


def _is_office_rich_text_copy(md) -> bool:
    """判断剪贴板是否属于 Word/Excel 富文本选区（这类选区常附带缩略位图，应优先同步文字）。"""
    if not md.hasText():
        return False
    txt = (md.text() or "").strip()
    if not txt:
        return False
    for fmt in _OFFICE_TEXT_FORMATS:
        try:
            if md.hasFormat(fmt):
                return True
        except Exception:
            pass
    # 浏览器“复制图片”常附带图片 URL 或极短空文本，不视作文档文字选区
    if md.hasFormat("text/html") and not (md.hasFormat("PNG") or md.hasFormat("image/png")):
        if not txt.lower().startswith(("http://", "https://", "file:///")):
            return True
    return False


def read_qt_clipboard_payload(retries: int = 3, return_file_map: bool = False):
    """读取当前 Qt 系统剪贴板（必须在 Qt 主线程调用）。

    优先级：
    1. 本地文件 / 文件夹（CF_HDROP / file:// URLs） -> kind='files'
    2. 截图 / 复制图片（非 Office 富文本选区） -> kind='image' (PNG)
    3. 非空纯文本 -> kind='text'

    当 return_file_map=True 时返回 (payload, file_map)；否则保持兼容仅返回 payload。
    """
    from PySide6.QtWidgets import QApplication

    def _ret(payload, fmap=None):
        return (payload, fmap or {}) if return_file_map else payload

    app = QApplication.instance()
    if app is None:
        return _ret(None)
    cb = app.clipboard()
    if cb is None:
        return _ret(None)

    for attempt in range(max(1, int(retries))):
        try:
            md = cb.mimeData()
            if md is not None:
                # 1) 文件 / 文件夹 (CF_HDROP)
                if md.hasUrls():
                    local_paths = []
                    for u in md.urls():
                        if u.isLocalFile():
                            lp = u.toLocalFile()
                            if lp and os.path.exists(lp):
                                local_paths.append(lp)
                    if local_paths:
                        f_payload, fmap = build_files_clip_payload(local_paths)
                        if f_payload is not None:
                            return _ret(f_payload, fmap)

                # 2) 图片 / 截图（跳过 Word/Excel 富文本自带的缩略位图）
                has_any_img = bool(
                    md.hasImage()
                    or md.hasFormat("image/png")
                    or md.hasFormat("PNG")
                    or md.hasFormat("image/bmp")
                    or md.hasFormat("application/x-qt-image")
                )
                if has_any_img and not _is_office_rich_text_copy(md):
                    raw_png = _extract_clipboard_png_bytes(cb, md)
                    if raw_png:
                        return _ret(
                            {
                                "kind": "image",
                                "image_b64": base64.b64encode(raw_png).decode("ascii"),
                                "hash": compute_clip_hash("image", raw_png),
                                "size": len(raw_png),
                            }
                        )

                # 3) 纯文本
                if md.hasText():
                    text = md.text()
                    if isinstance(text, str) and text:
                        if len(text) > MAX_CLIP_TEXT_CHARS:
                            return _ret(None)
                        data_bytes = text.encode("utf-8", errors="replace")
                        return _ret(
                            {
                                "kind": "text",
                                "text": text,
                                "hash": compute_clip_hash("text", data_bytes),
                                "size": len(data_bytes),
                            }
                        )
            return _ret(None)
        except Exception:
            if attempt + 1 < retries:
                time.sleep(0.03)
    return _ret(None)


def write_qt_clipboard_payload(
    payload: dict,
    retries: int = 3,
    local_file_roots: Optional[list] = None,
) -> Optional[str]:
    """将规范化载荷写入 Qt 系统剪贴板（必须在 Qt 主线程调用）。

    - text: 纯文本
    - image: 同时写入 QImage (CF_DIB) 与原生 PNG MIME（保留透明通道，适配微信/PS/画图/Word）
    - files: 写入 file:/// URLs (Windows CF_HDROP) + Preferred DropEffect=COPY（始终复制不移走缓存），
             若为单个图片文件且 <=15MB，额外附带图像数据以兼容微信/Word/画图直接粘贴！
    """
    norm = normalize_clip_payload(payload)
    if norm is None:
        return None

    from PySide6.QtCore import QByteArray, QMimeData, QUrl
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
                md = QMimeData()
                md.setImageData(img)
                ba = QByteArray(raw)
                md.setData("image/png", ba)
                md.setData("PNG", ba)
                cb.setMimeData(md)
                return norm["hash"]
            if kind == "files":
                if not local_file_roots:
                    return None
                resolved: list[Path] = []
                for rp in local_file_roots:
                    p = Path(str(rp))
                    if p.exists():
                        resolved.append(p.resolve())
                if not resolved:
                    return None
                md = QMimeData()
                md.setUrls([QUrl.fromLocalFile(str(p)) for p in resolved])
                # Explicitly set Windows DROPEFFECT_COPY (1) so pasting on the same drive copies instead of moving!
                md.setData("Preferred DropEffect", QByteArray(b"\x01\x00\x00\x00"))
                # If user copied a single image file, also attach image data for apps expecting CF_DIB (Paint/Word/WeChat)
                if len(resolved) == 1 and resolved[0].is_file() and resolved[0].suffix.lower() in _IMAGE_FILE_EXTS:
                    try:
                        if resolved[0].stat().st_size <= MAX_CLIP_IMAGE_BYTES:
                            qimg = QImage(str(resolved[0]))
                            if not qimg.isNull():
                                md.setImageData(qimg)
                    except Exception:
                        pass
                cb.setMimeData(md)
                return norm["hash"]
            return None
        except Exception:
            if attempt + 1 < retries:
                time.sleep(0.03)
    return None


def download_clip_files(
    manifest: dict,
    fetch_entry_to_path: Callable[[int, Path], bool],
    is_still_allowed: Callable[[], bool],
    on_progress: Optional[Callable[[int, int], None]] = None,
    prefix: str = "dl",
) -> Optional[list[Path]]:
    """按清单流式下载全部剪贴板文件至本地暂存目录，保持目录层级与 mtime_ns（防回环）。

    若传输途中控屏权限被撤销（切观看模式/关闭控屏），立刻中止并删除未完成临时目录。
    """
    norm = normalize_clip_payload(manifest)
    if norm is None or norm.get("kind") != "files":
        return None
    if not is_still_allowed():
        return None

    prune_clip_cache()
    cache_root = get_clip_cache_root()
    h12 = str(norm["hash"])[:12]
    final_dir = cache_root / f"{prefix}_{h12}"
    ok_marker = final_dir / ".cc_clip_complete"

    # 若相同指纹目录已完整缓存，直接秒级复用
    if ok_marker.exists():
        roots_ok = [final_dir / r for r in norm["roots"]]
        if all(p.exists() for p in roots_ok):
            try:
                os.utime(final_dir, None)
            except Exception:
                pass
            return roots_ok

    tmp_dir = cache_root / f".tmp_{prefix}_{h12}_{uuid.uuid4().hex[:6]}"
    try:
        tmp_dir.mkdir(parents=True, exist_ok=True)
        total_bytes = max(1, int(norm.get("total_size", 0) or 0))
        done_bytes = 0

        # 1) 先创建全部目录
        for entry in norm["entries"]:
            if not is_still_allowed():
                return None
            if entry.get("is_dir"):
                rel_p = sanitize_clip_rel_path(entry["rel"])
                if rel_p is None:
                    return None
                (tmp_dir / rel_p).mkdir(parents=True, exist_ok=True)

        # 2) 流式下载每个文件并还原 mtime_ns（使本机重算的清单指纹与源端完全一致！）
        for entry in norm["entries"]:
            if not is_still_allowed():
                return None
            if entry.get("is_dir"):
                continue
            rel_p = sanitize_clip_rel_path(entry["rel"])
            if rel_p is None:
                return None
            dst = tmp_dir / rel_p
            dst.parent.mkdir(parents=True, exist_ok=True)
            ok = fetch_entry_to_path(int(entry["id"]), dst)
            if not ok or not is_still_allowed() or not dst.exists():
                return None
            mtime_ns = int(entry.get("mtime_ns", 0) or 0)
            if mtime_ns > 0:
                try:
                    os.utime(dst, ns=(mtime_ns, mtime_ns))
                except Exception:
                    pass
            done_bytes += int(entry.get("size", 0) or 0)
            if callable(on_progress):
                try:
                    on_progress(done_bytes, total_bytes)
                except Exception:
                    pass

        (tmp_dir / ".cc_clip_complete").write_text(norm["hash"], encoding="utf-8")
        if final_dir.exists():
            shutil.rmtree(final_dir, ignore_errors=True)
        try:
            tmp_dir.rename(final_dir)
        except Exception:
            # Windows fallback if final_dir locked: use tmp_dir directly
            final_dir = tmp_dir
        roots_out = [final_dir / r for r in norm["roots"]]
        return roots_out if all(p.exists() for p in roots_out) else None
    except Exception:
        return None
    finally:
        if tmp_dir.exists() and tmp_dir != final_dir:
            shutil.rmtree(tmp_dir, ignore_errors=True)
