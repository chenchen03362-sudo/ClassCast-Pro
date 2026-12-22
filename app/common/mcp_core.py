"""Zero-dependency, ultra-low-token MCP Server core for ClassCast Pro.

Supports BOTH Stdio (app/mcp_server.py) and Streamable HTTP (/mcp inside TeacherHttpServer)
following MCP protocol 2025-03-26 & 2024-11-05.

Design principles for minimal workflow steps & token consumption:
1. Only 4 compact tools (total schema ~500 tokens) + 1 prompt template.
2. Markdown output instead of verbose JSON (~40% fewer tokens).
3. Single-call `get_day_brief` bundles messages, Q&A, URLs, polls, sent file excerpts, and cached transcripts.
4. Local free `faster-whisper` transcription with 60s-paragraph compaction & permanent disk caching (>95% token savings vs raw video).
"""
from __future__ import annotations

import ctypes
import datetime as _dt
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Optional

from common.daily_archive import (
    DailyClassroomArchive,
    format_duration,
    format_size_short,
    get_data_dir,
    get_default_notes_dir,
    read_mp4_duration_seconds,
    resolve_date_str,
)
from common.protocol import APP_VERSION, get_app_root, load_config

SUPPORTED_PROTOCOL_VERSIONS = ("2025-03-26", "2024-11-05")

_TEXT_EXTS = {
    ".txt", ".md", ".markdown", ".rst", ".csv", ".tsv", ".json", ".jsonl",
    ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".env", ".url",
    ".html", ".htm", ".xml", ".svg", ".css", ".js", ".ts", ".jsx", ".tsx",
    ".py", ".java", ".c", ".cpp", ".h", ".hpp", ".cs", ".go", ".rs", ".php",
    ".rb", ".sh", ".bat", ".cmd", ".ps1", ".sql", ".srt", ".vtt", ".log",
}
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".ico", ".tif", ".tiff"}
_MEDIA_EXTS = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".ts", ".mp3", ".wav", ".m4a", ".flac", ".aac", ".ogg"}

_WHISPER_LOCK = threading.Lock()
_WHISPER_MODELS: dict[tuple[str, str, str], Any] = {}


def _find_ffmpeg() -> Optional[str]:
    roots = [
        get_app_root() / "bin" / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg"),
        Path(__file__).resolve().parent.parent.parent / "bin" / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg"),
    ]
    for p in roots:
        if p.exists():
            return str(p)
    return shutil.which("ffmpeg")


def _find_system_python() -> Optional[str]:
    """Locate an unfrozen Python 3 interpreter (for running faster_whisper / fitz when Teacher runs frozen)."""
    if not getattr(sys, "frozen", False):
        return sys.executable
    cands: list[str] = []
    for name in ("python.exe", "python3.exe", "python", "python3"):
        hit = shutil.which(name)
        if hit:
            cands.append(hit)
    if os.name == "nt":
        local_py = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Python"
        if local_py.exists():
            for p in sorted(local_py.glob("Python3*/python.exe"), reverse=True):
                cands.append(str(p))
    for c in cands:
        if c and Path(c).exists() and "WindowsApps" not in c:
            return c
    return None


def _cuda_runtime_available() -> bool:
    """Verify CUDA + cuBLAS + cuDNN DLLs actually load (prevents ctranslate2 CUDA DLL crash on Windows)."""
    try:
        import ctranslate2
        if ctranslate2.get_cuda_device_count() <= 0:
            return False
    except Exception:
        return False
    if os.name != "nt":
        return True
    try:
        ctypes.WinDLL("cublas64_12.dll")
    except Exception:
        return False
    for cudnn in ("cudnn_ops64_9.dll", "cudnn64_8.dll"):
        try:
            ctypes.WinDLL(cudnn)
            return True
        except Exception:
            continue
    return False


def _detect_local_proxy() -> Optional[str]:
    for env_k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        v = os.environ.get(env_k, "").strip()
        if v:
            return v
    for port in (7897, 7890, 10809):
        try:
            s = socket.create_connection(("127.0.0.1", port), timeout=0.15)
            s.close()
            return f"http://127.0.0.1:{port}"
        except Exception:
            continue
    return None


def _compact_whitespace(text: str) -> str:
    lines = [ln.rstrip() for ln in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    out: list[str] = []
    blank = 0
    for ln in lines:
        if not ln.strip():
            blank += 1
            if blank <= 1:
                out.append("")
        else:
            blank = 0
            out.append(ln)
    return "\n".join(out).strip()


def _truncate_budget(text: str, max_chars: int, offset: int = 0) -> tuple[str, bool, int]:
    total = len(text)
    start = max(0, int(offset))
    lim = max(200, int(max_chars))
    if start >= total:
        return "", False, total
    chunk = text[start : start + lim]
    truncated = (start + lim) < total
    return chunk, truncated, total


def _extract_docx(path: Path) -> str:
    with zipfile.ZipFile(path, "r") as zf:
        xml_bytes = zf.read("word/document.xml")
    root = ET.fromstring(xml_bytes)
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    paras: list[str] = []
    for p in root.iter(f"{ns}p"):
        parts = [t.text for t in p.iter(f"{ns}t") if t.text]
        if parts:
            paras.append("".join(parts))
    return _compact_whitespace("\n".join(paras))


def _extract_pptx(path: Path) -> str:
    slides: list[tuple[int, str]] = []
    with zipfile.ZipFile(path, "r") as zf:
        for name in zf.namelist():
            m = re.match(r"^ppt/slides/slide(\d+)\.xml$", name)
            if not m:
                continue
            idx = int(m.group(1))
            root = ET.fromstring(zf.read(name))
            texts = [el.text.strip() for el in root.iter() if el.tag.endswith("}t") and el.text and el.text.strip()]
            if texts:
                slides.append((idx, " ".join(texts)))
    slides.sort(key=lambda x: x[0])
    return "\n".join(f"[P{idx}] {txt}" for idx, txt in slides)


def _extract_xlsx(path: Path) -> str:
    out_lines: list[str] = []
    with zipfile.ZipFile(path, "r") as zf:
        shared: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            sroot = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in sroot.iter():
                if si.tag.endswith("}si"):
                    parts = [t.text for t in si.iter() if t.tag.endswith("}t") and t.text]
                    shared.append("".join(parts))
        sheets = sorted(n for n in zf.namelist() if re.match(r"^xl/worksheets/sheet\d+\.xml$", n))
        for si_idx, sname in enumerate(sheets[:6], 1):
            root = ET.fromstring(zf.read(sname))
            rows: list[str] = []
            for row in root.iter():
                if not row.tag.endswith("}row"):
                    continue
                vals: list[str] = []
                for c in row:
                    if not c.tag.endswith("}c"):
                        continue
                    ctype = c.attrib.get("t", "")
                    val = ""
                    for child in c:
                        if child.tag.endswith("}v") and child.text:
                            if ctype == "s":
                                try:
                                    val = shared[int(child.text)]
                                except Exception:
                                    val = child.text
                            else:
                                val = child.text
                        elif child.tag.endswith("}is"):
                            val = "".join(t.text for t in child.iter() if t.tag.endswith("}t") and t.text)
                    if val != "":
                        vals.append(val.replace("\n", " ").strip())
                if vals:
                    rows.append(" | ".join(vals))
            if rows:
                out_lines.append(f"[Sheet {si_idx}]\n" + "\n".join(rows[:150]))
    return _compact_whitespace("\n\n".join(out_lines))


def _extract_pdf(path: Path) -> str:
    try:
        import fitz  # PyMuPDF
        doc = fitz.open(str(path))
        try:
            pages: list[str] = []
            for idx, page in enumerate(doc, 1):
                txt = (page.get_text("text") or "").strip()
                if txt:
                    pages.append(f"[P{idx}] {txt}")
                if sum(len(x) for x in pages) > 80000:
                    break
            return _compact_whitespace("\n\n".join(pages))
        finally:
            doc.close()
    except ImportError:
        pass
    # Frozen fallback via system Python if PyMuPDF is installed there
    py = _find_system_python()
    if py and getattr(sys, "frozen", False):
        code = (
            "import sys, fitz; d=fitz.open(sys.argv[1]); "
            "print('\\n\\n'.join(f'[P{i}] '+(p.get_text('text') or '').strip() for i,p in enumerate(d,1) if (p.get_text('text') or '').strip()))"
        )
        try:
            r = subprocess.run([py, "-c", code, str(path)], capture_output=True, text=True, encoding="utf-8", errors="ignore", timeout=20)
            if r.returncode == 0 and r.stdout.strip():
                return _compact_whitespace(r.stdout)
        except Exception:
            pass
    return f"[PDF 文件，大小 {format_size_short(path.stat().st_size)}，未检测到 PyMuPDF 解析库，路径：{path}]"


def extract_file_text(path: Path, max_chars: int = 8000, offset: int = 0) -> dict:
    """Universal, zero-bloat text/structure extractor for sent files & folders."""
    p = Path(path)
    if not p.exists():
        return {"ok": False, "error": f"路径不存在：{p}", "text": "", "truncated": False, "total_chars": 0}

    if p.is_dir():
        entries: list[str] = []
        try:
            for item in sorted(p.rglob("*")):
                rel = item.relative_to(p).as_posix()
                if item.is_file():
                    entries.append(f"- {rel} ({format_size_short(item.stat().st_size)})")
                if len(entries) >= 80:
                    entries.append("...（仅列出前 80 项）")
                    break
        except Exception as e:
            return {"ok": False, "error": str(e), "text": "", "truncated": False, "total_chars": 0}
        full = f"目录：{p}\n" + ("\n".join(entries) if entries else "（空目录）")
        chunk, trunc, tot = _truncate_budget(full, max_chars, offset)
        return {"ok": True, "kind": "dir", "text": chunk, "truncated": trunc, "total_chars": tot}

    ext = p.suffix.lower()
    size_b = p.stat().st_size
    try:
        if ext in _TEXT_EXTS:
            raw = p.read_bytes()[: 512 * 1024]  # cap 512KB raw read
            text = None
            for enc in ("utf-8-sig", "utf-8", "gb18030"):
                try:
                    text = raw.decode(enc)
                    break
                except Exception:
                    continue
            if text is None:
                text = raw.decode("utf-8", errors="ignore")
            if ext in (".html", ".htm"):
                text = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", text)
                text = re.sub(r"(?s)<[^>]+>", " ", text)
            text = _compact_whitespace(text)
            chunk, trunc, tot = _truncate_budget(text, max_chars, offset)
            return {"ok": True, "kind": "text", "text": chunk, "truncated": trunc, "total_chars": tot}

        if ext == ".docx":
            text = _extract_docx(p)
            chunk, trunc, tot = _truncate_budget(text, max_chars, offset)
            return {"ok": True, "kind": "docx", "text": chunk, "truncated": trunc, "total_chars": tot}

        if ext == ".pptx":
            text = _extract_pptx(p)
            chunk, trunc, tot = _truncate_budget(text, max_chars, offset)
            return {"ok": True, "kind": "pptx", "text": chunk, "truncated": trunc, "total_chars": tot}

        if ext == ".xlsx":
            text = _extract_xlsx(p)
            chunk, trunc, tot = _truncate_budget(text, max_chars, offset)
            return {"ok": True, "kind": "xlsx", "text": chunk, "truncated": trunc, "total_chars": tot}

        if ext == ".pdf":
            text = _extract_pdf(p)
            chunk, trunc, tot = _truncate_budget(text, max_chars, offset)
            return {"ok": True, "kind": "pdf", "text": chunk, "truncated": trunc, "total_chars": tot}

        if ext == ".zip":
            with zipfile.ZipFile(p, "r") as zf:
                infos = zf.infolist()[:80]
                lines = [f"- {i.filename} ({format_size_short(i.file_size)})" for i in infos if not i.is_dir()]
                if len(zf.infolist()) > 80:
                    lines.append(f"...（共 {len(zf.infolist())} 项）")
            text = f"ZIP 压缩包（{format_size_short(size_b)}）：\n" + "\n".join(lines)
            chunk, trunc, tot = _truncate_budget(text, max_chars, offset)
            return {"ok": True, "kind": "zip", "text": chunk, "truncated": trunc, "total_chars": tot}

        if ext in _IMAGE_EXTS:
            dim = ""
            try:
                from PIL import Image
                with Image.open(p) as im:
                    dim = f"{im.width}x{im.height}, "
            except Exception:
                pass
            text = f"[图片文件：{p.name} ({dim}{format_size_short(size_b)})，本地路径：{p}]"
            return {"ok": True, "kind": "image", "text": text, "truncated": False, "total_chars": len(text)}

        if ext in _MEDIA_EXTS:
            dur = read_mp4_duration_seconds(p) if ext in (".mp4", ".mov") else 0.0
            d_part = f"时长 {format_duration(dur)}, " if dur > 0 else ""
            text = f"[音视频文件：{p.name} ({d_part}{format_size_short(size_b)})，路径：{p}。若需语音转文字请调用 read_recording]"
            return {"ok": True, "kind": "media", "text": text, "truncated": False, "total_chars": len(text)}

        text = f"[二进制/素材文件：{p.name} ({ext or '无后缀'}, {format_size_short(size_b)})，路径：{p}]"
        return {"ok": True, "kind": "binary", "text": text, "truncated": False, "total_chars": len(text)}
    except Exception as e:
        return {"ok": False, "error": f"解析失败：{e}", "text": "", "truncated": False, "total_chars": 0}


def compact_transcript_segments(segments: list[tuple[float, float, str]], para_sec: float = 60.0, gap_sec: float = 4.0) -> str:
    """Merge fine-grained ASR segments into clean, token-efficient [MM:SS] paragraphs (~45% fewer tokens than SRT)."""
    paras: list[str] = []
    cur_start: Optional[float] = None
    last_end: float = 0.0
    cur_parts: list[str] = []
    prev_clean = ""
    dup_run = 0

    def _flush() -> None:
        nonlocal cur_start, cur_parts
        if cur_parts and cur_start is not None:
            joined = ""
            for frag in cur_parts:
                if not joined:
                    joined = frag
                elif joined[-1] in "。！？!?；;，,：:.":
                    joined += frag
                elif re.match(r"^[A-Za-z0-9]", frag) and re.search(r"[A-Za-z0-9]$", joined):
                    joined += " " + frag
                else:
                    joined += "，" + frag
            paras.append(f"[{format_duration(cur_start)}] {joined}")
        cur_start = None
        cur_parts = []

    for st, en, raw_txt in segments:
        txt = re.sub(r"\s+", " ", str(raw_txt or "")).strip()
        if not txt or len(txt.strip(".,，。!！?？…- ")) == 0:
            continue
        # Suppress Whisper silence-hallucination repetition loops (e.g. same short phrase repeated 3+ times)
        norm = re.sub(r"[\s，。！？,.!?]+", "", txt).lower()
        if norm == prev_clean and len(norm) <= 18:
            dup_run += 1
            if dup_run >= 1:
                continue
        else:
            prev_clean = norm
            dup_run = 0

        if cur_start is None:
            cur_start = max(0.0, float(st))
            cur_parts.append(txt)
            last_end = max(last_end, float(en))
            continue

        cur_len = sum(len(x) for x in cur_parts)
        if (float(st) - last_end) >= gap_sec or (float(st) - cur_start) >= para_sec or cur_len >= 360:
            _flush()
            cur_start = max(0.0, float(st))
        cur_parts.append(txt)
        last_end = max(last_end, float(en))

    _flush()
    return "\n".join(paras)


def condense_long_text_budget(text: str, max_chars: int) -> tuple[str, bool]:
    """Fit long transcript within max_chars while preserving timeline coverage (start + evenly sampled middle + end)."""
    lim = max(400, int(max_chars))
    if len(text) <= lim:
        return text, False
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if len(lines) <= 4:
        return text[:lim] + "\n...[已按字数预算截断]", True
    # Keep proportional stride of timestamped paragraphs so full lecture structure stays intact!
    avg_len = max(20, len(text) // len(lines))
    keep_n = max(3, (lim - 60) // avg_len)
    if keep_n >= len(lines):
        return text[:lim] + "\n...[已按字数预算截断]", True
    idxs = sorted({int(round(i * (len(lines) - 1) / float(keep_n - 1))) for i in range(keep_n)})
    picked: list[str] = []
    prev_i = -1
    for i in idxs:
        if prev_i >= 0 and i > prev_i + 1:
            picked.append(f"  （...略去 {i - prev_i - 1} 段...）")
        picked.append(lines[i])
        prev_i = i
    out = "\n".join(picked)
    if len(out) > lim:
        out = out[:lim] + "\n...[已按预算精简]"
    return out, True


class RecordingTranscriber:
    """Free local faster-whisper speech-to-text + ffmpeg scene-change keyframe extractor with permanent disk cache."""

    def __init__(self, data_dir: Optional[Path] = None, cfg: Optional[dict] = None):
        self.data_dir = Path(data_dir) if data_dir is not None else get_data_dir()
        self.cfg = cfg if cfg is not None else load_config(self.data_dir / "classcast_config.json")
        self.cache_root = self.data_dir / "mcp_cache"
        self.transcript_dir = self.cache_root / "transcripts"
        self.keyframe_dir = self.cache_root / "keyframes"

    @property
    def model_name(self) -> str:
        return str(self.cfg.get("mcp_whisper_model") or "small").strip() or "small"

    def _cache_key(self, video_path: Path, model_name: Optional[str] = None) -> str:
        st = video_path.stat()
        m = model_name or self.model_name
        raw = f"{str(video_path.resolve()).lower()}|{int(st.st_size)}|{int(st.st_mtime)}|{m}"
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]

    def get_cached_transcript(self, video_path: Path, model_name: Optional[str] = None) -> Optional[dict]:
        try:
            key = self._cache_key(video_path, model_name)
            jp = self.transcript_dir / f"{key}.json"
            if jp.exists():
                data = json.loads(jp.read_text(encoding="utf-8"))
                if isinstance(data, dict) and "compact_text" in data:
                    return data
        except Exception:
            pass
        return None

    def _save_cache(self, video_path: Path, payload: dict, model_name: Optional[str] = None) -> None:
        try:
            key = self._cache_key(video_path, model_name)
            self.transcript_dir.mkdir(parents=True, exist_ok=True)
            jp = self.transcript_dir / f"{key}.json"
            tmp = jp.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, jp)
        except Exception:
            pass

    @staticmethod
    def _load_whisper_model(model_name: str):
        from faster_whisper import WhisperModel

        use_cuda = _cuda_runtime_available()
        device = "cuda" if use_cuda else "cpu"
        compute_type = "int8_float16" if use_cuda else "int8"
        cpu_threads = min(8, max(4, os.cpu_count() or 4))
        cache_k = (model_name, device, compute_type)

        with _WHISPER_LOCK:
            if cache_k in _WHISPER_MODELS:
                return _WHISPER_MODELS[cache_k], device

            proxy = _detect_local_proxy()
            if proxy and not os.environ.get("HTTPS_PROXY"):
                os.environ["HTTP_PROXY"] = proxy
                os.environ["HTTPS_PROXY"] = proxy

            last_err: Optional[Exception] = None
            # Try default HF hub first (works fast if cached or proxy is active), then hf-mirror.com for China users without proxy
            endpoints = [os.environ.get("HF_ENDPOINT", ""), "https://hf-mirror.com"]
            for ep in endpoints:
                try:
                    if ep:
                        os.environ["HF_ENDPOINT"] = ep
                    model = WhisperModel(model_name, device=device, compute_type=compute_type, cpu_threads=cpu_threads)
                    _WHISPER_MODELS[cache_k] = model
                    return model, device
                except Exception as e:
                    last_err = e
                    # If CUDA failed mid-load, immediately retry on CPU int8
                    if device == "cuda":
                        try:
                            device = "cpu"
                            compute_type = "int8"
                            model = WhisperModel(model_name, device="cpu", compute_type="int8", cpu_threads=cpu_threads)
                            _WHISPER_MODELS[(model_name, "cpu", "int8")] = model
                            return model, "cpu"
                        except Exception as e2:
                            last_err = e2
            raise RuntimeError(f"无法加载本地 Whisper 模型 ({model_name})：{last_err}")

    def _transcribe_in_process(self, video_path: Path, model_name: str) -> dict:
        t0 = time.monotonic()
        model, device = self._load_whisper_model(model_name)
        segs_iter, info = model.transcribe(
            str(video_path),
            language="zh",
            beam_size=1,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 600},
            condition_on_previous_text=False,
            initial_prompt="以下是中文课堂讲解内容，请使用简体中文和规范标点。",
        )
        raw_segs: list[tuple[float, float, str]] = []
        for s in segs_iter:
            raw_segs.append((float(s.start), float(s.end), str(s.text or "")))
        compact = compact_transcript_segments(raw_segs)
        dur = float(getattr(info, "duration", 0.0) or 0.0) or read_mp4_duration_seconds(video_path)
        return {
            "ok": True,
            "path": str(video_path.resolve()),
            "filename": video_path.name,
            "model": model_name,
            "device": device,
            "duration_sec": round(dur, 1),
            "segments_count": len(raw_segs),
            "compact_text": compact or "（本段录屏未检测到有效人声，可能为静音或纯软件画面演示）",
            "elapsed_sec": round(time.monotonic() - t0, 2),
            "created_at": _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

    def transcribe(self, video_path: Path, force_refresh: bool = False) -> dict:
        vp = Path(video_path)
        if not vp.exists():
            return {"ok": False, "error": f"录屏文件不存在：{vp}"}
        m_name = self.model_name
        if not force_refresh:
            cached = self.get_cached_transcript(vp, m_name)
            if cached is not None:
                res = dict(cached)
                res["cached"] = True
                return res

        # 1) Direct in-process faster_whisper
        try:
            import faster_whisper  # noqa: F401
            res = self._transcribe_in_process(vp, m_name)
            self._save_cache(vp, res, m_name)
            res["cached"] = False
            return res
        except ImportError:
            pass
        except Exception as e:
            return {"ok": False, "error": f"本地语音转写失败：{e}", "path": str(vp)}

        # 2) Frozen EXE fallback: invoke self-contained system Python worker (zero _internal import; keeps Teacher EXE lean!)
        py = _find_system_python()
        if py:
            out_tmp = Path(tempfile.gettempdir()) / f"cc_asr_{os.getpid()}_{int(time.time() * 1000)}.json"
            worker_code = (
                "import ctypes, json, os, socket, sys, time\n"
                "from pathlib import Path\n"
                "from faster_whisper import WhisperModel\n"
                "vp, m_name, out_p = sys.argv[1], sys.argv[2], sys.argv[3]\n"
                "t0 = time.monotonic()\n"
                "def _has_cuda():\n"
                "    try:\n"
                "        import ctranslate2\n"
                "        if ctranslate2.get_cuda_device_count() <= 0: return False\n"
                "    except Exception: return False\n"
                "    if os.name != 'nt': return True\n"
                "    try: ctypes.WinDLL('cublas64_12.dll')\n"
                "    except Exception: return False\n"
                "    for d in ('cudnn_ops64_9.dll','cudnn64_8.dll'):\n"
                "        try: ctypes.WinDLL(d); return True\n"
                "        except Exception: pass\n"
                "    return False\n"
                "if not os.environ.get('HTTPS_PROXY'):\n"
                "    for pt in (7897, 7890, 10809):\n"
                "        try:\n"
                "            s = socket.create_connection(('127.0.0.1', pt), timeout=0.15); s.close()\n"
                "            os.environ['HTTP_PROXY'] = os.environ['HTTPS_PROXY'] = f'http://127.0.0.1:{pt}'; break\n"
                "        except Exception: pass\n"
                "dev = 'cuda' if _has_cuda() else 'cpu'\n"
                "ctype = 'int8_float16' if dev == 'cuda' else 'int8'\n"
                "thr = min(8, max(4, os.cpu_count() or 4))\n"
                "model = None; last_e = None\n"
                "for ep in (os.environ.get('HF_ENDPOINT', ''), 'https://hf-mirror.com'):\n"
                "    try:\n"
                "        if ep: os.environ['HF_ENDPOINT'] = ep\n"
                "        model = WhisperModel(m_name, device=dev, compute_type=ctype, cpu_threads=thr); break\n"
                "    except Exception as e:\n"
                "        last_e = e\n"
                "        if dev == 'cuda':\n"
                "            dev, ctype = 'cpu', 'int8'\n"
                "            try: model = WhisperModel(m_name, device='cpu', compute_type='int8', cpu_threads=thr); break\n"
                "            except Exception as e2: last_e = e2\n"
                "if model is None: raise RuntimeError(str(last_e))\n"
                "segs, info = model.transcribe(vp, language='zh', beam_size=1, vad_filter=True,\n"
                "    vad_parameters={'min_silence_duration_ms': 600}, condition_on_previous_text=False,\n"
                "    initial_prompt='以下是中文课堂讲解内容，请使用简体中文和规范标点。')\n"
                "raw = [[float(s.start), float(s.end), str(s.text or '')] for s in segs]\n"
                "Path(out_p).write_text(json.dumps({'device': dev, 'duration': float(getattr(info, 'duration', 0.0) or 0.0), 'elapsed': round(time.monotonic()-t0, 2), 'segments': raw}, ensure_ascii=False), encoding='utf-8')\n"
            )
            try:
                proc = subprocess.run(
                    [py, "-c", worker_code, str(vp), m_name, str(out_tmp)],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="ignore",
                    timeout=900,
                )
                if proc.returncode == 0 and out_tmp.exists():
                    raw_obj = json.loads(out_tmp.read_text(encoding="utf-8"))
                    out_tmp.unlink(missing_ok=True)
                    raw_segs = [(float(a), float(b), str(c)) for a, b, c in (raw_obj.get("segments") or [])]
                    compact = compact_transcript_segments(raw_segs)
                    dur = float(raw_obj.get("duration") or 0.0) or read_mp4_duration_seconds(vp)
                    res = {
                        "ok": True,
                        "path": str(vp.resolve()),
                        "filename": vp.name,
                        "model": m_name,
                        "device": str(raw_obj.get("device") or "cpu"),
                        "duration_sec": round(dur, 1),
                        "segments_count": len(raw_segs),
                        "compact_text": compact or "（本段录屏未检测到有效人声，可能为静音或纯软件画面演示）",
                        "elapsed_sec": float(raw_obj.get("elapsed") or 0.0),
                        "created_at": _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    }
                    self._save_cache(vp, res, m_name)
                    res["cached"] = False
                    return res
                err_msg = (proc.stderr or proc.stdout or "").strip()[-300:]
                return {"ok": False, "error": f"外部 Python 语音转写失败：{err_msg}", "path": str(vp)}
            except Exception as e:
                return {"ok": False, "error": f"外部 Python 转写异常：{e}", "path": str(vp)}
            finally:
                try:
                    out_tmp.unlink(missing_ok=True)
                except Exception:
                    pass

        return {
            "ok": False,
            "error": "未检测到 faster-whisper 语音转写库（可执行 pip install faster-whisper 启用免费本地转写）。",
            "path": str(vp),
        }

    def extract_keyframes(self, video_path: Path, max_frames: int = 6, force_refresh: bool = False) -> dict:
        """Extract distinct slide/screen-change JPEG keyframes via ffmpeg (returns compact local file paths, zero base64)."""
        vp = Path(video_path)
        if not vp.exists():
            return {"ok": False, "error": f"录屏文件不存在：{vp}", "frames": []}
        ff = _find_ffmpeg()
        if not ff:
            return {"ok": False, "error": "未找到 ffmpeg 可执行文件", "frames": []}

        cap = max(1, min(12, int(max_frames)))
        key = self._cache_key(vp, f"kf_{cap}")
        out_dir = self.keyframe_dir / key
        if not force_refresh and out_dir.exists():
            existing = sorted(out_dir.glob("frame_*.jpg"))
            if existing:
                return {"ok": True, "cached": True, "frames": [str(p) for p in existing[:cap]]}

        out_dir.mkdir(parents=True, exist_ok=True)
        for old in out_dir.glob("frame_*.jpg"):
            old.unlink(missing_ok=True)

        dur = read_mp4_duration_seconds(vp)
        # Prefer scene-change detection; fallback to uniform interval if presentation is mostly static
        pattern = str(out_dir / "frame_%02d.jpg")
        cmd_scene = [
            ff, "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(vp),
            "-vf", "select='gt(scene,0.28)',scale=960:-2",
            "-vsync", "vfr",
            "-frames:v", str(cap),
            "-q:v", "5",
            pattern,
        ]
        try:
            subprocess.run(cmd_scene, capture_output=True, timeout=120)
        except Exception:
            pass
        frames = sorted(out_dir.glob("frame_*.jpg"))
        if len(frames) < 2 and dur > 10:
            interval = max(5.0, dur / float(cap + 1))
            cmd_uni = [
                ff, "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(vp),
                "-vf", f"fps=1/{interval:.2f},scale=960:-2",
                "-frames:v", str(cap),
                "-q:v", "5",
                pattern,
            ]
            try:
                subprocess.run(cmd_uni, capture_output=True, timeout=120)
            except Exception:
                pass
            frames = sorted(out_dir.glob("frame_*.jpg"))
        return {"ok": True, "cached": False, "frames": [str(p) for p in frames[:cap]]}


class ClassCastMcpEngine:
    """Protocol-agnostic MCP JSON-RPC 2.0 handler with 4 ultra-lean tools + 1 prompt + 2 resources."""

    TOOLS = [
        {
            "name": "get_day_brief",
            "description": (
                "一次获取某天课堂的全部素材摘要（精炼 Markdown，极省 Token）：发送的消息/聊天问答、推送网址、投票、"
                "发送文件及正文摘录、当天录屏列表与已缓存语音文稿。传 date='list' 可查看最近有内容的日期。"
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "date": {"type": "string", "description": "日期 YYYY-MM-DD（默认今天；支持 yesterday 或 list）"},
                    "include_files": {"type": "boolean", "description": "是否内联发送文件的正文摘录（默认 true）"},
                    "include_transcripts": {"type": "boolean", "description": "是否内联已缓存的录屏文稿（默认 true）"},
                    "auto_transcribe": {"type": "boolean", "description": "是否对未转写录屏直接本地转写（总时长短时可一步到位，默认 false）"},
                    "include_short": {"type": "boolean", "description": "是否包含 <20秒 测试短录屏（默认 false）"},
                    "max_chars": {"type": "integer", "description": "输出字数上限预算（默认 16000）"},
                },
            },
        },
        {
            "name": "read_recording",
            "description": (
                "读取并本地免费转写当天指定或全部录屏（带永久磁盘缓存与段落压缩，省 95% Token），可选提取关键画面路径。"
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "date": {"type": "string", "description": "日期 YYYY-MM-DD（默认今天）"},
                    "target": {"type": "string", "description": "录屏编号如 R1 / R1,R2、文件名、完整路径或 all（默认 all）"},
                    "mode": {"type": "string", "enum": ["transcript", "keyframes", "both"], "description": "读取模式（默认 transcript 最省 Token）"},
                    "max_chars": {"type": "integer", "description": "输出字数预算（默认 14000）"},
                    "force_refresh": {"type": "boolean", "description": "是否忽略缓存重新转写（默认 false）"},
                },
            },
        },
        {
            "name": "read_sent_file",
            "description": "按路径或文件名深读某份课堂发送的文件/文件夹/作业正文（支持 txt/md/pdf/docx/pptx/xlsx/代码/zip）。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "文件或文件夹路径，或 get_day_brief 中的文件名"},
                    "date": {"type": "string", "description": "仅传文件名时指定日期 YYYY-MM-DD（可选）"},
                    "offset": {"type": "integer", "description": "分页起始字符偏移（默认 0）"},
                    "max_chars": {"type": "integer", "description": "返回字数上限（默认 8000）"},
                },
                "required": ["path"],
            },
        },
        {
            "name": "save_knowledge_note",
            "description": "将整理好的课堂知识笔记 Markdown 直接保存到笔记目录并返回文件路径。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "date": {"type": "string", "description": "课程日期 YYYY-MM-DD（默认今天）"},
                    "title": {"type": "string", "description": "笔记主题标题（用于文件名）"},
                    "content": {"type": "string", "description": "完整的 Markdown 知识笔记正文"},
                    "output_dir": {"type": "string", "description": "可选自定义保存目录，不填则使用默认课堂笔记目录"},
                },
                "required": ["title", "content"],
            },
        },
    ]

    PROMPTS = [
        {
            "name": "make_daily_knowledge_note",
            "description": "极简低 Token 流程：读取某天课堂发送内容、文件与录屏，生成结构化知识笔记并落盘保存。",
            "arguments": [
                {"name": "date", "description": "日期 YYYY-MM-DD（默认今天）", "required": False},
                {"name": "focus", "description": "可选侧重点（如 实操步骤 / 核心概念 / 避坑指南）", "required": False},
            ],
        }
    ]

    def __init__(self, data_dir: Optional[Path] = None, cfg_override: Optional[dict] = None):
        self.data_dir = Path(data_dir) if data_dir is not None else get_data_dir()
        self._cfg_override = cfg_override
        self.archive = DailyClassroomArchive(self.data_dir)

    def _cfg(self) -> dict:
        if self._cfg_override is not None:
            return dict(self._cfg_override)
        return load_config(self.data_dir / "classcast_config.json")

    def _transcriber(self, cfg: dict) -> RecordingTranscriber:
        return RecordingTranscriber(self.data_dir, cfg)

    # ---------- Tool Implementations ----------

    def tool_get_day_brief(self, args: dict) -> str:
        raw_date = str(args.get("date") or "").strip()
        cfg = self._cfg()

        if raw_date.lower() in ("list", "dates", "列表"):
            dates = self.archive.list_available_dates(cfg, limit=25)
            if not dates:
                return "# ClassCast Pro 可用课堂日期\n暂无记录或录屏。"
            lines = ["# ClassCast Pro 最近有记录的日期", "| 日期 | 录屏数 | 事件/日志数 |", "| --- | ---: | ---: |"]
            for d in dates:
                lines.append(f"| {d['date']} | {d['recordings']} | {d['events']} |")
            return "\n".join(lines)

        include_files = bool(args.get("include_files", True))
        include_transcripts = bool(args.get("include_transcripts", True))
        auto_transcribe = bool(args.get("auto_transcribe", False))
        include_short = bool(args.get("include_short", False))
        max_chars = max(2000, min(60000, int(args.get("max_chars") or 16000)))

        day = self.archive.collect_day(raw_date, cfg, include_short_recordings=include_short)
        d_str = day["date"]
        rt = self._transcriber(cfg)

        out: list[str] = [
            f"# 课堂素材汇总 ({d_str})",
            f"- 笔记默认保存目录：`{day['notes_dir']}`",
            f"- 统计：消息 {len(day['messages'])} 条 | 发送文件 {len(day['sent_files'])} 份 | 网址/操作 {len(day['urls_targets'])} 条 | 投票 {len(day['polls'])} 次 | 作业 {len(day['homework'])} 份 | 有效录屏 {len(day['recordings'])} 段"
            + (f"（已过滤 {day['filtered_short_recordings']} 个 <20s 短片段）" if day["filtered_short_recordings"] else ""),
        ]

        # 1) Messages & Q&A
        if day["messages"]:
            out.append("\n## 1. 发送消息与课堂问答")
            for m in day["messages"][:120]:
                t_hm = (m.get("time") or "")[:5]
                ch = m.get("channel") or ""
                sender = m.get("sender") or ""
                txt = str(m.get("text") or "").replace("\n", " ").strip()
                out.append(f"- [{t_hm}] ({ch}) {sender}：{txt}")

        # 2) URLs / Folders / Polls / Homework
        if day["urls_targets"] or day["polls"] or day["homework"]:
            out.append("\n## 2. 推送网址 / 投票 / 作业")
            for u in day["urls_targets"]:
                t_hm = (u.get("time") or "")[:5]
                lbl = "网址" if u["mode"] == "url" else ("文件夹" if u["mode"] == "folder" else "命令")
                out.append(f"- [{t_hm}] 推送{lbl}({u['scope']})：{u['value']}")
            for p in day["polls"]:
                t_hm = (p.get("time") or "")[:5]
                opts = " / ".join(p.get("options") or [])
                res_s = f" | 结果：{json.dumps(p['results'], ensure_ascii=False)}" if p.get("results") else ""
                out.append(f"- [{t_hm}] 投票：{p['question']}" + (f" [{opts}]" if opts else "") + res_s)
            if day["homework"]:
                hw_names = [f"{h['student']}/{h['filename']}" if h.get("student") else h["filename"] for h in day["homework"][:30]]
                more = f" 等共 {len(day['homework'])} 份" if len(day["homework"]) > 30 else ""
                out.append(f"- 收到作业：{', '.join(hw_names)}{more}")

        # 3) Sent Files + Inline Excerpts (saves extra tool calls!)
        if day["sent_files"]:
            out.append("\n## 3. 当天发送的文件")
            file_budget_each = max(400, min(1800, (max_chars // 4) // max(1, len(day["sent_files"]))))
            for idx, f in enumerate(day["sent_files"], 1):
                t_hm = (f.get("time") or "")[:5]
                sz = f.get("size_text") or format_size_short(f.get("size") or 0)
                fp = f.get("path") or ""
                out.append(f"- **F{idx}** [{t_hm}] `{f['filename']}` ({sz}, {f.get('source', '')})" + (f" | `{fp}`" if fp else ""))
                if include_files and fp and Path(fp).exists():
                    ext_res = extract_file_text(Path(fp), max_chars=file_budget_each)
                    if ext_res.get("ok") and ext_res.get("text"):
                        excerpt = ext_res["text"].replace("\n", "\n  ")
                        tail = "\n  ...（可调 read_sent_file 读全文）" if ext_res.get("truncated") else ""
                        out.append(f"  > {excerpt}{tail}")

        # 4) Recordings + Cached (or Auto-Transcribed) Transcripts
        if day["recordings"]:
            out.append("\n## 4. 当天录屏与语音文稿")
            uncached_ids: list[str] = []
            # Compute remaining budget for transcripts
            used_chars = sum(len(x) + 1 for x in out)
            rem_budget = max(1200, max_chars - used_chars - 300)
            per_rec_budget = max(800, rem_budget // max(1, len(day["recordings"])))

            for r in day["recordings"]:
                vp = Path(r["path"])
                dur_s = format_duration(r["duration_sec"]) if r["duration_sec"] > 0 else "未知时长"
                sz_s = format_size_short(r["size_bytes"])
                cached = rt.get_cached_transcript(vp)
                if cached is None and auto_transcribe:
                    tr_res = rt.transcribe(vp, force_refresh=False)
                    if tr_res.get("ok"):
                        cached = tr_res
                status = "已转写缓存" if cached is not None else "未转写"
                out.append(f"- **{r['id']}** [{r['time'][:5]}] `{r['filename']}` ({dur_s}, {sz_s}, {status}) | `{r['path']}`")
                if include_transcripts and cached is not None:
                    body, _ = condense_long_text_budget(str(cached.get("compact_text") or ""), per_rec_budget)
                    out.append(body)
                elif cached is None:
                    uncached_ids.append(r["id"])

            if uncached_ids:
                out.append(
                    f"\n> 提示：录屏 {', '.join(uncached_ids)} 尚未转写，调用 "
                    f"`read_recording(date=\"{d_str}\", target=\"all\")` 即可免费本地转写并永久缓存。"
                )

        if not (day["messages"] or day["sent_files"] or day["urls_targets"] or day["polls"] or day["homework"] or day["recordings"]):
            out.append(f"\n当天 ({d_str}) 暂未检测到消息、发送文件或有效录屏。可调用 `get_day_brief(date=\"list\")` 查看最近有内容的日期。")

        full_md = "\n".join(out)
        if len(full_md) > max_chars:
            full_md = full_md[: max_chars - 40] + "\n\n...[已按 max_chars 预算截断]"
        return full_md

    def tool_read_recording(self, args: dict) -> str:
        cfg = self._cfg()
        d_str = resolve_date_str(args.get("date"))
        target = str(args.get("target") or "all").strip()
        mode = str(args.get("mode") or "transcript").strip().lower()
        if mode not in ("transcript", "keyframes", "both"):
            mode = "transcript"
        max_chars = max(1000, min(60000, int(args.get("max_chars") or 14000)))
        force = bool(args.get("force_refresh", False))

        # Resolve target video paths
        selected: list[dict] = []
        if target and Path(target).exists() and Path(target).is_file():
            vp = Path(target).resolve()
            selected.append({
                "id": "R1",
                "path": str(vp),
                "filename": vp.name,
                "duration_sec": read_mp4_duration_seconds(vp),
                "size_bytes": vp.stat().st_size,
                "time": "",
            })
        else:
            day = self.archive.collect_day(d_str, cfg, include_short_recordings=False)
            recs = day["recordings"]
            if not recs:
                # Retry including short recordings if user explicitly targets a recording on a day with only short clips
                recs = self.archive.collect_day(d_str, cfg, include_short_recordings=True)["recordings"]
            if not recs:
                return f"未找到 {d_str} 的录屏文件。请调用 `get_day_brief(date=\"list\")` 确认日期。"
            if not target or target.lower() == "all":
                selected = recs
            else:
                tokens = [t.strip().lower() for t in re.split(r"[,，\s]+", target) if t.strip()]
                for r in recs:
                    if any(
                        tok == r["id"].lower()
                        or tok == r["filename"].lower()
                        or tok in r["filename"].lower()
                        for tok in tokens
                    ):
                        selected.append(r)
                if not selected:
                    avail = ", ".join(f"{r['id']}({r['filename']})" for r in recs)
                    return f"未匹配到目标录屏 `{target}`。{d_str} 可用录屏：{avail}"

        rt = self._transcriber(cfg)
        per_budget = max(1000, (max_chars - 300) // max(1, len(selected)))
        out: list[str] = [f"# 录屏内容读取 ({d_str} · 共 {len(selected)} 段)"]

        for r in selected:
            vp = Path(r["path"])
            dur_s = format_duration(r["duration_sec"]) if r["duration_sec"] > 0 else "未知时长"
            out.append(f"\n## {r['id']} {r['filename']} ({dur_s}, {format_size_short(r['size_bytes'])})")
            if mode in ("transcript", "both"):
                res = rt.transcribe(vp, force_refresh=force)
                if res.get("ok"):
                    tag = "缓存命中" if res.get("cached") else f"新转写 {res.get('elapsed_sec', 0)}s · {res.get('model')}/{res.get('device')}"
                    out.append(f"_({tag})_")
                    body, _ = condense_long_text_budget(str(res.get("compact_text") or ""), per_budget)
                    out.append(body)
                else:
                    out.append(f"转写失败：{res.get('error', '未知错误')}")
            if mode in ("keyframes", "both"):
                kf = rt.extract_keyframes(vp, max_frames=6, force_refresh=force)
                if kf.get("ok") and kf.get("frames"):
                    out.append("关键画面截图（按需查看）：\n" + "\n".join(f"- `{fp}`" for fp in kf["frames"]))
                elif not kf.get("ok"):
                    out.append(f"关键帧提取失败：{kf.get('error')}")

        full_md = "\n".join(out)
        if len(full_md) > max_chars:
            full_md = full_md[: max_chars - 30] + "\n...[已按预算精简]"
        return full_md

    def tool_read_sent_file(self, args: dict) -> str:
        raw_path = str(args.get("path") or "").strip()
        if not raw_path:
            return "错误：必须提供 path 参数。"
        offset = max(0, int(args.get("offset") or 0))
        max_chars = max(500, min(40000, int(args.get("max_chars") or 8000)))

        target_p = Path(raw_path)
        if not target_p.exists():
            # Try matching filename against day's sent files or homework
            cfg = self._cfg()
            day = self.archive.collect_day(args.get("date"), cfg)
            q = raw_path.lower()
            for item in day["sent_files"] + day["homework"]:
                fp = str(item.get("path") or "")
                fn = str(item.get("filename") or "")
                if fp and Path(fp).exists() and (fn.lower() == q or q in fn.lower()):
                    target_p = Path(fp)
                    break

        res = extract_file_text(target_p, max_chars=max_chars, offset=offset)
        if not res.get("ok"):
            return f"读取失败：{res.get('error')}"
        header = f"# 文件内容：`{target_p.name}` ({res.get('kind')}, 总计 {res.get('total_chars')} 字"
        if offset > 0:
            header += f", 偏移 {offset}"
        if res.get("truncated"):
            header += f", 后续可传 offset={offset + len(res['text'])}"
        header += ")\n"
        return header + res["text"]

    def tool_save_knowledge_note(self, args: dict) -> str:
        cfg = self._cfg()
        d_str = resolve_date_str(args.get("date"))
        title = str(args.get("title") or "课堂知识笔记").strip() or "课堂知识笔记"
        content = str(args.get("content") or "").strip()
        if not content:
            return "错误：content 不能为空。"

        out_dir_raw = str(args.get("output_dir") or "").strip()
        out_dir = Path(out_dir_raw) if out_dir_raw else get_default_notes_dir(cfg)
        out_dir.mkdir(parents=True, exist_ok=True)

        safe_title = re.sub(r'[\\/:*?"<>|\r\n]+', "_", title).strip(" ._")[:80] or "课堂知识笔记"
        fname = f"{d_str}_{safe_title}.md" if not safe_title.startswith(d_str) else f"{safe_title}.md"
        dest = out_dir / fname
        tmp = dest.with_suffix(".md.tmp")
        tmp.write_text(content + "\n", encoding="utf-8")
        os.replace(tmp, dest)

        return f"知识笔记已保存：`{dest}`（{len(content)} 字，{format_size_short(dest.stat().st_size)}）"

    # ---------- Prompt & Resource Handlers ----------

    def get_prompt(self, name: str, arguments: dict) -> dict:
        if name != "make_daily_knowledge_note":
            raise KeyError(f"Unknown prompt: {name}")
        d_str = resolve_date_str(arguments.get("date"))
        focus = str(arguments.get("focus") or "").strip()
        focus_line = f"\n重点侧重：{focus}" if focus else ""
        text = (
            f"请为 {d_str} 的课堂生成一份高质量、结构清晰的 Markdown 知识笔记，要求极简流程与低 Token 消耗：\n"
            f"1. 先只调用 1 次 `get_day_brief(date=\"{d_str}\")` 获取当天全部消息、文件摘要与录屏清单。\n"
            f"2. 若存在未转写的有效录屏，再调用 1 次 `read_recording(date=\"{d_str}\", target=\"all\")` 获取本地压缩语音文稿（仅在必要时用 `read_sent_file` 补读关键文件）。\n"
            f"3. 提炼结构化笔记（核心知识点、操作步骤/工作流、常用工具/网址、课堂问答与避坑要点、课后作业），调用 `save_knowledge_note` 保存落盘。{focus_line}"
        )
        return {
            "description": f"生成 {d_str} 课堂知识笔记",
            "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
        }

    def list_resources(self) -> list[dict]:
        return [
            {
                "uri": "classcast://dates",
                "name": "课堂可用日期列表",
                "description": "最近有录屏或课堂消息记录的日期",
                "mimeType": "text/markdown",
            },
            {
                "uri": "classcast://day/today",
                "name": "今日课堂素材汇总",
                "description": "今天发送的消息、文件摘要与录屏状态",
                "mimeType": "text/markdown",
            },
        ]

    def read_resource(self, uri: str) -> dict:
        u = str(uri or "").strip()
        if u == "classcast://dates":
            txt = self.tool_get_day_brief({"date": "list"})
            return {"contents": [{"uri": u, "mimeType": "text/markdown", "text": txt}]}
        if u.startswith("classcast://day/"):
            d_part = urllib.parse.unquote(u[len("classcast://day/"):]).strip() or "today"
            txt = self.tool_get_day_brief({"date": d_part})
            return {"contents": [{"uri": u, "mimeType": "text/markdown", "text": txt}]}
        raise KeyError(f"Unknown resource URI: {u}")

    # ---------- JSON-RPC 2.0 Dispatcher ----------

    def handle_jsonrpc(self, msg: Any) -> Optional[dict]:
        """Process a single JSON-RPC 2.0 message; returns response dict or None for notifications."""
        if not isinstance(msg, dict):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}

        req_id = msg.get("id")
        is_notification = "id" not in msg
        method = str(msg.get("method") or "")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

        def _ok(result: Any) -> Optional[dict]:
            if is_notification:
                return None
            return {"jsonrpc": "2.0", "id": req_id, "result": result}

        def _err(code: int, message: str) -> Optional[dict]:
            if is_notification:
                return None
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}

        try:
            if method == "initialize":
                req_ver = str(params.get("protocolVersion") or SUPPORTED_PROTOCOL_VERSIONS[0])
                ver = req_ver if req_ver in SUPPORTED_PROTOCOL_VERSIONS else SUPPORTED_PROTOCOL_VERSIONS[0]
                return _ok({
                    "protocolVersion": ver,
                    "capabilities": {
                        "tools": {},
                        "prompts": {},
                        "resources": {},
                    },
                    "serverInfo": {
                        "name": "classcast-pro",
                        "version": APP_VERSION,
                    },
                    "instructions": (
                        "ClassCast Pro 课堂知识笔记 MCP（极简低 Token）：优先只调 1 次 get_day_brief 获取当天全部消息、文件摘要与已缓存文稿；"
                        "若有未转写录屏再调 1 次 read_recording；最后调 save_knowledge_note 保存 Markdown 笔记。"
                    ),
                })

            if method in ("notifications/initialized", "notifications/cancelled"):
                return None

            if method == "ping":
                return _ok({})

            if method == "tools/list":
                return _ok({"tools": self.TOOLS})

            if method == "tools/call":
                tname = str(params.get("name") or "")
                targs = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
                dispatch = {
                    "get_day_brief": self.tool_get_day_brief,
                    "read_recording": self.tool_read_recording,
                    "read_sent_file": self.tool_read_sent_file,
                    "save_knowledge_note": self.tool_save_knowledge_note,
                }
                fn = dispatch.get(tname)
                if fn is None:
                    return _err(-32602, f"Unknown tool: {tname}")
                try:
                    text = fn(targs)
                    return _ok({"content": [{"type": "text", "text": text}], "isError": False})
                except Exception as exc:
                    return _ok({"content": [{"type": "text", "text": f"工具执行失败：{exc}"}], "isError": True})

            if method == "prompts/list":
                return _ok({"prompts": self.PROMPTS})

            if method == "prompts/get":
                pname = str(params.get("name") or "")
                pargs = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
                return _ok(self.get_prompt(pname, pargs))

            if method == "resources/list":
                return _ok({"resources": self.list_resources()})

            if method == "resources/read":
                return _ok(self.read_resource(str(params.get("uri") or "")))

            return _err(-32601, f"Method not found: {method}")
        except KeyError as ke:
            return _err(-32602, str(ke))
        except Exception as exc:
            return _err(-32603, f"Internal error: {exc}")
