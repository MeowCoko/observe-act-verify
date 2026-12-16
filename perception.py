#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""perception.py - 感知层：将 WGC 帧、UIA 树与 OCR 结果融合为带编号的元素记录。

仅负责数据采集、遍历、融合、坐标计算、差异分析与压缩投影，不包含动作选择与业务阈值。
"""
from __future__ import annotations

import ctypes
import functools
import hashlib
import json
import re
import sys
from pathlib import Path

from contract import GuiError

DWMWA_EXTENDED_FRAME_BOUNDS = 9

# ---------------------------- 通用 ----------------------------

ALWAYS_KEEP_TYPES = {
    "Button", "Hyperlink", "MenuItem", "ListItem", "TreeItem", "TabItem",
    "CheckBox", "RadioButton", "ComboBox", "Edit", "Slider", "Spinner",
    "DataItem", "Document",
}
ACTION_PATTERNS = ("Invoke", "Value", "Toggle", "ExpandCollapse",
                   "SelectionItem", "RangeValue")
PATTERN_ATTRS = tuple((p, f"Is{p}PatternAvailable") for p in ACTION_PATTERNS)
NO_DESCEND_TYPES = {"Text", "Image"}
PATTERN_ORDER = ("Invoke", "Toggle", "SelectionItem", "Value", "ExpandCollapse")


def ensure_dpi_aware() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def load_capture():
    """加载同目录 screenshot.py（仅 WGC 平台库）。"""
    here = Path(__file__).resolve().parent
    if str(here) not in sys.path:
        sys.path.insert(0, str(here))
    try:
        import screenshot  # noqa: F401
        return screenshot
    except ImportError as e:
        raise GuiError("E_DEP_MISSING", f"无法导入 screenshot.py: {e}",
                       hint="确认 screenshot.py 与本文件同目录")


def save_png(img, path) -> int:
    import cv2
    ok, buf = cv2.imencode(".png", img)
    if not ok:
        raise RuntimeError("PNG 编码失败")
    p = Path(path)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(buf.tobytes())
    except OSError as e:
        raise GuiError("E_INVALID_ARG", f"无法写入 {p}: {e}",
                       hint="检查输出路径与权限")
    return int(len(buf))


def save_json(obj, path) -> None:
    p = Path(path)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(obj, ensure_ascii=False,
                                separators=(",", ":")),
                     encoding="utf-8")
    except OSError as e:
        raise GuiError("E_INVALID_ARG", f"无法写入 {p}: {e}",
                       hint="检查输出路径与权限")


# ---------------------------- 指纹 ----------------------------

def state_hash(frame) -> str:
    import numpy as np
    return hashlib.sha1(np.ascontiguousarray(frame).tobytes()).hexdigest()


def elements_sig(records) -> list:
    sig = []
    for r in records:
        sig.append([r.get("id"), r.get("type"), r.get("label"),
                    r.get("enabled"), sorted(_norm_patterns(r.get("patterns"))),
                    r.get("center_screen")])
    return sig


def state_fingerprint(frame, records) -> str:
    import numpy as np
    h = hashlib.sha1()
    h.update(np.ascontiguousarray(frame).tobytes())
    h.update(json.dumps(elements_sig(records), ensure_ascii=False,
                        sort_keys=True).encode("utf-8"))
    return h.hexdigest()


# ---------------------------- 坐标 ----------------------------

def screen_to_frame(rect_xywh, origin_xy, offset_xy=(0, 0)):
    x, y, w, h = rect_xywh
    ox, oy = origin_xy
    fx, fy = offset_xy
    return [int(x - ox - fx), int(y - oy - fy), int(w), int(h)]


class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


def get_window_origin(hwnd: int):
    """窗口屏幕矩形 (x,y,w,h) 与回退标记；优先使用 DWM 扩展边框。"""
    if sys.platform != "win32":
        raise GuiError("E_UNSUPPORTED_PLATFORM", "窗口原点仅支持 Windows")
    rc = _RECT()
    hr = ctypes.windll.dwmapi.DwmGetWindowAttribute(
        ctypes.c_void_p(hwnd), DWMWA_EXTENDED_FRAME_BOUNDS,
        ctypes.byref(rc), ctypes.sizeof(rc))
    if hr == 0 and rc.right > rc.left:
        return (rc.left, rc.top, rc.right - rc.left, rc.bottom - rc.top), False
    r2 = _RECT()
    ctypes.windll.user32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(r2))
    return (r2.left, r2.top, r2.right - r2.left, r2.bottom - r2.top), True


def list_monitors(shot) -> list:
    try:
        return shot.list_monitors()
    except Exception as e:
        code = ("E_UNSUPPORTED_PLATFORM" if sys.platform != "win32"
                else "E_CAPTURE_FAILED")
        raise GuiError(code, f"显示器枚举失败: {e}")


def monitor_origin(index: int, shot) -> tuple:
    monitors = list_monitors(shot)
    if not 1 <= int(index) <= len(monitors):
        raise GuiError("E_TARGET_NOT_FOUND",
                       f"显示器编号 {index} 超出范围（1..{len(monitors)}）",
                       hint="look --targets 查看编号")
    m = monitors[int(index) - 1]
    return (int(m["x"]), int(m["y"]), int(m["w"]), int(m["h"]))


def parse_hwnd(s) -> int:
    try:
        v = int(str(s), 0)
    except ValueError:
        raise GuiError("E_INVALID_ARG", f"无效 hwnd: {s!r}", hint="如 0x1A0B2C")
    if v <= 0:
        raise GuiError("E_INVALID_ARG", "hwnd 必须为正整数")
    return v


def parse_rect(s):
    """x,y,w,h（支持中文逗号与空格）。"""
    if isinstance(s, (list, tuple)):
        parts = list(s)
    else:
        parts = [p for p in re.split(r"[,，\s]+", str(s).strip()) if p]
    if len(parts) != 4:
        raise GuiError("E_INVALID_ARG", f"需要 4 个整数 x,y,w,h，收到 {s!r}")
    try:
        x, y, w, h = (int(p) for p in parts)
    except (TypeError, ValueError):
        raise GuiError("E_INVALID_ARG", f"需要 4 个整数 x,y,w,h，收到 {s!r}")
    if w <= 0 or h <= 0:
        raise GuiError("E_INVALID_ARG", "宽高必须 > 0")
    return x, y, w, h


def parse_xy(s):
    if isinstance(s, (list, tuple)):
        parts = list(s)
    else:
        parts = [p.strip() for p in str(s).replace("，", ",").split(",")]
    if len(parts) != 2 or not all(str(p) for p in parts):
        raise GuiError("E_INVALID_ARG", f"需要 x,y，收到 {s!r}")
    try:
        return int(parts[0]), int(parts[1])
    except (TypeError, ValueError):
        raise GuiError("E_INVALID_ARG", f"需要 x,y，收到 {s!r}")


def target_label(target) -> str | None:
    """内部 target -> 规范字符串（输出用）。"""
    if not target:
        return None
    if isinstance(target, str):
        return target
    kind = target.get("kind")
    if kind == "hwnd":
        return f"hwnd:{target['hwnd']}"
    if kind == "title":
        return f"title:{target['title']}"
    if kind == "monitor":
        return f"monitor:{target['index']}"
    return None


def parse_target(spec) -> dict:
    """hwnd:0x1A0B2C | title:标题 | monitor:1"""
    if isinstance(spec, dict):
        return dict(spec)
    s = str(spec or "").strip()
    low = s.lower()
    if low.startswith("hwnd:"):
        hwnd = parse_hwnd(s[5:])
        return {"kind": "hwnd", "hwnd": f"0x{hwnd:X}"}
    if low.startswith("title:"):
        title = s[6:].strip()
        if not title:
            raise GuiError("E_INVALID_ARG", "title 不能为空")
        return {"kind": "title", "title": title}
    if low.startswith("monitor:"):
        try:
            idx = int(s[8:])
        except ValueError:
            raise GuiError("E_INVALID_ARG", f"无效显示器编号: {s[8:]!r}")
        if idx <= 0:
            raise GuiError("E_INVALID_ARG", "显示器编号从 1 开始")
        return {"kind": "monitor", "index": idx}
    raise GuiError("E_INVALID_ARG", f"无法解析 target: {spec!r}",
                   hint="hwnd:0x1A0B2C | title:标题 | monitor:1")


# ---------------------------- 窗口 ----------------------------

def resolve_window(title: str):
    """根据标题解析窗口 (hwnd, 精确标题)：优先精确匹配，其次唯一子串匹配。"""
    try:
        import uiautomation as uia
    except ImportError:
        raise GuiError("E_DEP_MISSING", "按标题解析窗口需要 uiautomation",
                       hint="用 look --targets 取 hwnd 后传 hwnd:0x...")
    root = uia.GetRootControl()
    visible = []
    for c in root.GetChildren():
        try:
            n = c.Name or ""
            h = c.NativeWindowHandle
        except Exception:
            continue
        if n and h:
            visible.append((h, n))
    t = str(title).lower()
    exact = [(h, n) for h, n in visible if n.lower() == t]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        raise GuiError("E_WINDOW_AMBIGUOUS", "匹配到多个同名窗口",
                       hint="改用 hwnd:0x...")
    partial = [(h, n) for h, n in visible if t in n.lower()]
    if len(partial) == 1:
        return partial[0]
    if len(partial) > 1:
        raise GuiError("E_WINDOW_AMBIGUOUS", "匹配到多个相似标题窗口",
                       hint="; ".join(f"0x{h:X} {n}" for h, n in partial[:8]))
    raise GuiError("E_TARGET_NOT_FOUND", f"未找到标题含 {title!r} 的窗口",
                   hint="look --targets 查看窗口")


def list_targets(shot) -> dict:
    monitors = list_monitors(shot)
    windows = []
    try:
        raw = shot.list_windows()
    except Exception as e:
        raise GuiError("E_CAPTURE_FAILED", f"窗口枚举失败: {e}")
    clean = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2028\u2029\ufeff\u00ad]")
    for w in raw:
        windows.append({"hwnd": f"0x{w['hwnd']:X}",
                        "title": clean.sub("", w["title"]),
                        "min": bool(w["minimized"])})
    return {"ok": True, "monitors": [
        {"i": i + 1, "rect": [m["x"], m["y"], m["w"], m["h"]],
         "primary": bool(m.get("primary"))}
        for i, m in enumerate(monitors)], "windows": windows}


# ---------------------------- UIA ----------------------------

def _pattern_avail(ctrl, attr: str) -> bool:
    v = getattr(ctrl, attr, None)
    if v is not None:
        try:
            return bool(v() if callable(v) else v)
        except Exception:
            return False
    try:
        import uiautomation as uia
        pid = getattr(uia.PropertyId, f"{attr}Property", None)
        if pid is None:
            return False
        return bool(ctrl.GetPropertyValue(pid))
    except Exception:
        return False


def extract_uia(frame_screen_rect, *, hwnd=None, max_depth=8, max_visit=4000,
                min_size=8, keep_ctrl=False):
    """UIA 树 -> (elements, info)。坐标 rect_screen；frame_screen_rect 用于剪枝。"""
    import uiautomation as uia

    fx0, fy0, fw, fh = frame_screen_rect
    if hwnd:
        root = uia.ControlFromHandle(hwnd)
        if root is None:
            raise RuntimeError(f"UIA: 无法从句柄定位窗口 0x{hwnd:X}")
        roots = [root]
    else:
        root = uia.GetRootControl()
        if root is None:
            raise RuntimeError("UIA: 无法获取桌面根控件")
        roots = root.GetChildren()

    out, visited, truncated = [], 0, False
    stack = [(c, 0) for c in roots]
    while stack:
        if visited >= max_visit or len(out) >= max_visit:
            truncated = True
            break
        ctrl, depth = stack.pop()
        visited += 1
        try:
            rect = ctrl.BoundingRectangle
        except Exception:
            continue
        if rect is None:
            continue
        x, y = int(rect.left), int(rect.top)
        w, h = int(rect.right - rect.left), int(rect.bottom - rect.top)
        if w < min_size or h < min_size:
            continue
        if x + w <= fx0 or x >= fx0 + fw or y + h <= fy0 or y >= fy0 + fh:
            continue
        try:
            tname = (ctrl.ControlTypeName or "").replace("Control", "")
        except Exception:
            tname = "Unknown"
        if tname in NO_DESCEND_TYPES:
            continue
        patterns = [p for p, attr in PATTERN_ATTRS if _pattern_avail(ctrl, attr)]
        if tname in ALWAYS_KEEP_TYPES or patterns:
            try:
                enabled = bool(ctrl.IsEnabled)
            except Exception:
                enabled = None
            try:
                name = ctrl.Name or ""
            except Exception:
                name = ""
            try:
                aid = ctrl.AutomationId or ""
            except Exception:
                aid = ""
            rec = {"source": "uia", "type": tname or "Unknown",
                   "name": name.strip(), "text": None, "enabled": enabled,
                   "patterns": patterns, "automation_id": aid,
                   "rect_screen": [x, y, w, h]}
            if keep_ctrl:
                rec["_ctrl"] = ctrl
            out.append(rec)
        if depth < max_depth:
            try:
                for c in ctrl.GetChildren():
                    stack.append((c, depth + 1))
            except Exception:
                pass
    info = {"visited": visited, "kept": len(out), "truncated": truncated,
            "note": None}
    return out, info


# ---------------------------- OCR ----------------------------

_OCR_CACHE = {}


@functools.lru_cache(maxsize=1)
def _gpu_provider():
    try:
        import onnxruntime as ort
        return "dml" if "DmlExecutionProvider" in ort.get_available_providers() else None
    except Exception:
        return None


class RapidOCR:
    name = "rapid"

    def __init__(self):
        gpu = _gpu_provider()
        import logging
        for name in ("RapidOCR", "rapidocr", "rapidocr_onnxruntime"):
            logging.getLogger(name).setLevel(logging.WARNING)
        from rapidocr import ModelType, OCRVersion, RapidOCR as _RapidOCR
        params = {
            "Global.use_cls": False,
            "Global.log_level": "WARNING",
            "EngineConfig.onnxruntime.use_dml": gpu == "dml",
            "Det.ocr_version": OCRVersion.PPOCRV6,
            "Det.model_type": ModelType.SMALL,
            "Rec.ocr_version": OCRVersion.PPOCRV6,
            "Rec.model_type": ModelType.SMALL,
        }
        self._engine = _RapidOCR(params=params)

    def recognize(self, frame):
        img = frame[:, :, :3] if frame.ndim == 3 and frame.shape[2] == 4 else frame
        out = self._engine(img)
        lines = []
        if not out or out.boxes is None or not out.txts:
            return lines
        scores = out.scores or [None] * len(out.txts)
        for box4, text, score in zip(out.boxes, out.txts, scores):
            try:
                xs = [int(p[0]) for p in box4]
                ys = [int(p[1]) for p in box4]
            except Exception:
                continue
            text = str(text).strip()
            if text:
                lines.append({"text": text,
                              "box": [min(xs), min(ys),
                                      max(xs) - min(xs), max(ys) - min(ys)],
                              "score": None if score is None else float(score)})
        return lines


def make_ocr_cached(mode: str):
    """mode: auto/rapid/off；引擎实例进程内复用。"""
    if mode == "off":
        return None
    key = mode
    if key in _OCR_CACHE:
        return _OCR_CACHE[key]
    try:
        eng = RapidOCR()
    except ImportError:
        if mode == "rapid":
            raise GuiError("E_DEP_MISSING", "未安装 rapidocr",
                           hint="pip install rapidocr onnxruntime-directml")
        eng = None
    _OCR_CACHE[key] = eng
    return eng


def ocr_is_warm(mode: str = "auto") -> bool:
    """当前进程是否已经有可用的 OCR 引擎（serve 热进程为 True）。"""
    return _OCR_CACHE.get(mode) is not None


# ---------------------------- 融合 ----------------------------

def _iou(a, b) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    ix = max(0, min(ax + aw, bx + bw) - max(ax, bx))
    iy = max(0, min(ay + ah, by + bh) - max(ay, by))
    inter = ix * iy
    if inter == 0:
        return 0.0
    union = aw * ah + bw * bh - inter
    return inter / union if union else 0.0


def _norm_text(s) -> str:
    return re.sub(r"\s+", " ", (s or "").strip()).lower()


def _norm_patterns(v) -> set:
    if isinstance(v, str):
        return {p.strip() for p in v.split(",") if p.strip()}
    return set(v or [])


def assign_rows(items, tol: int = 20):
    idxs = sorted(range(len(items)), key=lambda i: items[i]["rect_frame"][1])
    rows = [0] * len(items)
    r, anchor = -1, None
    for i in idxs:
        y = items[i]["rect_frame"][1]
        if anchor is None or y - anchor > tol:
            r += 1
            anchor = y
        rows[i] = r
    return rows


def _el_richness(el):
    return (bool(el.get("automation_id")), bool(el.get("name") or el.get("text")),
            el.get("source") == "fused")


def dedupe_same_rect(elements):
    kept, index, dropped = [], {}, []
    for el in elements:
        k = (el.get("type"), _norm_text(el.get("name")),
             tuple(el.get("rect_frame") or ()))
        if k not in index:
            index[k] = len(kept)
            kept.append(el)
            continue
        prev = kept[index[k]]
        base, extra = ((el, prev) if _el_richness(el) > _el_richness(prev)
                       else (prev, el))
        for f in ("text", "ocr_score", "automation_id", "patterns"):
            if not base.get(f) and extra.get(f):
                base[f] = extra[f]
        kept[index[k]] = base
        dropped.append(prev if base is el else el)
    return kept, dropped


def fuse(uia_elems, ocr_lines, *, min_ocr_score=0.3):
    """将 OCR 行并入 UIA：IoU > 0.5 优先，其次匹配其所在的最小容器元素；无归属行成为 Text。"""
    stats = {"uia": len(uia_elems), "ocr": len(ocr_lines),
             "fused": 0, "ocr_only": 0}
    merged = [dict(e) for e in uia_elems]

    for ln in ocr_lines:
        text = (ln.get("text") or "").strip()
        box = ln.get("box") or []
        if not text or len(box) != 4 or box[2] < 4 or box[3] < 4:
            continue
        if ln.get("score") is not None and ln["score"] < min_ocr_score:
            continue
        lx, ly, lw, lh = box
        cx, cy = lx + lw / 2.0, ly + lh / 2.0
        best_i, best_key = None, None
        for i, el in enumerate(merged):
            ex, ey, ew, eh = el["rect_frame"]
            iou = _iou((ex, ey, ew, eh), box)
            inside = (ex - 2 <= cx <= ex + ew + 2) and (ey - 2 <= cy <= ey + eh + 2)
            if iou > 0.5:
                key = (1, iou, -i)
            elif inside:
                key = (0, -(ew * eh), -i)
            else:
                continue
            if best_key is None or key > best_key:
                best_key, best_i = key, i
        if best_i is not None:
            el = merged[best_i]
            el["text"] = ((el.get("text") + " " if el.get("text") else "") + text)
            if not el.get("name"):
                el["name"] = text
            el["source"] = "fused"
            el["ocr_score"] = ln.get("score")
            stats["fused"] += 1
        else:
            merged.append({
                "source": "ocr", "type": "Text", "name": text, "text": text,
                "enabled": None, "patterns": [], "automation_id": "",
                "rect_frame": [int(lx), int(ly), int(lw), int(lh)],
                "ocr_score": ln.get("score"),
            })
            stats["ocr_only"] += 1

    rows = assign_rows(merged)
    order = sorted(range(len(merged)),
                   key=lambda i: (rows[i], merged[i]["rect_frame"][0]))
    merged = [merged[i] for i in order]
    merged, dropped = dedupe_same_rect(merged)
    stats["dedup"] = len(dropped)
    if dropped:
        stats["uia"] = max(0, stats["uia"] - sum(
            1 for e in dropped if e.get("source") != "ocr"))
    for i, el in enumerate(merged, 1):
        el["id"] = i
    return merged, stats


def finalize_records(merged, origin_xy, offset_xy):
    ox, oy = origin_xy
    fx, fy = offset_xy
    recs = []
    for el in merged:
        x, y, w, h = el["rect_frame"]
        cx, cy = x + w / 2.0, y + h / 2.0
        name = el.get("name") or ""
        text = el.get("text")
        rec = {
            "id": el["id"], "source": el.get("source", "uia"),
            "type": el.get("type", ""), "label": name or (text or ""),
            "name": name, "text": text, "enabled": el.get("enabled"),
            "patterns": el.get("patterns") or [],
            "automation_id": el.get("automation_id") or "",
            "rect_frame": [int(x), int(y), int(w), int(h)],
            "center_frame": [int(round(cx)), int(round(cy))],
            "rect_screen": [int(x + ox + fx), int(y + oy + fy), int(w), int(h)],
            "center_screen": [int(round(cx + ox + fx)), int(round(cy + oy + fy))],
        }
        if el.get("ocr_score") is not None:
            rec["ocr_score"] = round(float(el["ocr_score"]), 3)
        recs.append(rec)
    return recs


# ---------------------------- diff / 重定位 ----------------------------

def el_label(el) -> str:
    return el.get("label") or el.get("name") or el.get("text") or ""


def _rect_of(el):
    r = el.get("rect_screen") or el.get("rect_frame")
    if r and len(r) == 4 and r[2] > 0 and r[3] > 0:
        return [int(v) for v in r]
    return None


def _center_of(el):
    if el.get("center_screen"):
        return [int(v) for v in el["center_screen"][:2]]
    if el.get("center_frame"):
        return [int(v) for v in el["center_frame"][:2]]
    r = _rect_of(el)
    return [r[0] + r[2] // 2, r[1] + r[3] // 2] if r else None


def _match_tier(prev_el, cur_el, iou_threshold):
    pa, ca = prev_el.get("automation_id"), cur_el.get("automation_id")
    if pa and ca and pa == ca:
        return 0
    if prev_el.get("type") and prev_el.get("type") == cur_el.get("type"):
        pl, cl = _norm_text(el_label(prev_el)), _norm_text(el_label(cur_el))
        if pl and pl == cl:
            return 1
        r1, r2 = _rect_of(prev_el), _rect_of(cur_el)
        if r1 and r2 and _iou(r1, r2) > iou_threshold:
            return 2
    return None


def _center_gap(a, b) -> float:
    ca, cb = _center_of(a), _center_of(b)
    if not ca or not cb:
        return float("inf")
    return ((ca[0] - cb[0]) ** 2 + (ca[1] - cb[1]) ** 2) ** 0.5


def _el_summary(el) -> dict:
    d = {"id": el.get("id"), "type": el.get("type", ""),
         "label": el_label(el)}
    if el.get("enabled") is False:
        d["enabled"] = False
    c = _center_of(el)
    if c:
        d["center"] = c
    return d


def _diff_changes(prev_el, cur_el) -> dict:
    changes = {}
    for k in ("type", "label", "enabled", "automation_id", "source"):
        a, b = prev_el.get(k), cur_el.get(k)
        if k == "label":
            a, b = el_label(prev_el), el_label(cur_el)
        if a != b:
            changes[k] = [a, b]
    pa = _norm_patterns(prev_el.get("patterns"))
    pb = _norm_patterns(cur_el.get("patterns"))
    if pa != pb:
        changes["patterns"] = [sorted(pa), sorted(pb)]
    ca, cb = _center_of(prev_el), _center_of(cur_el)
    if ca and cb and (ca[0] != cb[0] or ca[1] != cb[1]):
        changes["center"] = [ca, cb]
    return changes


def diff_elements(prev_elements, cur_elements) -> dict:
    """元素级差异；匹配：automation_id > type+label > type+IoU(>0.6)。"""
    prev = [e for e in (prev_elements or []) if isinstance(e, dict)]
    cur = [e for e in (cur_elements or []) if isinstance(e, dict)]
    used, matched = set(), []
    for cu in cur:
        best, best_key = None, None
        for i, pv in enumerate(prev):
            if i in used:
                continue
            tier = _match_tier(pv, cu, 0.6)
            if tier is None:
                continue
            key = (tier, _center_gap(pv, cu), -i)
            if best_key is None or key < best_key:
                best, best_key = i, key
        if best is not None:
            used.add(best)
            matched.append((prev[best], cu))
    added = [cu for cu in cur if all(cu is not m[1] for m in matched)]
    removed = [pv for i, pv in enumerate(prev) if i not in used]
    # 保留完整元素：delta_view 需要 pats/flags/center 投影成 compact 行
    changed, unchanged = [], 0
    for pv, cu in matched:
        ch = _diff_changes(pv, cu)
        if ch:
            changed.append({"id": cu.get("id"), "changes": ch})
        else:
            unchanged += 1
    return {"added": added, "removed": removed,
            "changed": changed, "matched": len(matched),
            "unchanged": unchanged}


def delta_view(prev_elements, cur_elements, *, label_max=80,
               drop_short=None) -> dict:
    d = diff_elements(prev_elements, cur_elements)
    added_els, removed_els = d["added"], d["removed"]
    if drop_short is not None:
        added_els = [e for e in added_els if not _drop_short(e, drop_short)]
        removed_els = [e for e in removed_els if not _drop_short(e, drop_short)]
    added = [compact_row(e, label_max=label_max) for e in added_els]
    removed = [[e.get("id"), _type_repr(e.get("type", "")),
                _trunc(el_label(e), label_max)] for e in removed_els]
    changed = []
    for c in d["changed"]:
        for field, vals in c["changes"].items():
            a, b = vals
            if field == "label":
                a, b = _trunc(a, label_max), _trunc(b, label_max)
            changed.append([c["id"], field, a, b])
    out = {"added": added, "removed": removed, "changed": changed,
           "matched": d["matched"], "unchanged": d["unchanged"]}
    types = {}
    for e in added_els + removed_els:
        code = TYPE_CODE.get(e.get("type") or "")
        if code:
            types[code] = e.get("type")
    if types:
        out["types"] = {k: types[k] for k in sorted(types)}
    return out


def relocate_element(target, fresh_elements, iou_threshold=0.8):
    """返回 (element, tier_str) 或 (None, nearest5)。"""
    tc = _center_of(target)
    best, best_key = None, None
    for el in fresh_elements or []:
        tier = _match_tier(target, el, iou_threshold)
        if tier is None:
            continue
        c = _center_of(el)
        dist = (abs(c[0] - tc[0]) + abs(c[1] - tc[1])) if (tc and c) else 1 << 30
        key = (tier, dist)
        if best_key is None or key < best_key:
            best, best_key = el, key
    if best is not None:
        return best, ("automation_id", "type+label", "type+iou")[best_key[0]]
    if not tc:
        return None, []
    ranked = sorted((e for e in fresh_elements or [] if _center_of(e)),
                    key=lambda e: abs(_center_of(e)[0] - tc[0])
                    + abs(_center_of(e)[1] - tc[1]))
    return None, [_el_summary(e) for e in ranked[:5]]


# ---------------------------- 标注 / 投影 ----------------------------

_COLOR_UIA = (232, 115, 26, 255)
_COLOR_OCR = (10, 113, 232, 255)
_COLOR_DIS = (128, 128, 128, 255)
_COLOR_TXT = (255, 255, 255, 255)


def annotate(frame, elements, font_scale=1.0):
    import cv2
    import numpy as np
    img = np.ascontiguousarray(frame.copy())
    h, w = img.shape[:2]
    fs = 0.45 * float(font_scale)
    t_thick = max(1, int(round(font_scale)))
    r_thick = max(2, int(round(2 * font_scale)))
    pad_x, pad_y = int(round(5 * font_scale)), int(round(3 * font_scale))
    for el in elements:
        x, y, ew, eh = el["rect_frame"]
        x, y = max(0, min(int(x), w - 2)), max(0, min(int(y), h - 2))
        ew, eh = max(2, min(int(ew), w - x)), max(2, min(int(eh), h - y))
        color = (_COLOR_DIS if el.get("enabled") is False else
                 (_COLOR_OCR if el.get("source") == "ocr" else _COLOR_UIA))
        cv2.rectangle(img, (x, y), (x + ew - 1, y + eh - 1), color, r_thick)
        label = str(el["id"])
        (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, fs, t_thick)
        cw, ch = tw + 2 * pad_x, th + 2 * pad_y
        cy0 = y - ch - 2 if y - ch - 2 >= 0 else y + 2
        cx0 = x if x + cw <= w else max(0, w - cw)
        cv2.rectangle(img, (cx0, cy0), (cx0 + cw, cy0 + ch), color, -1)
        cv2.putText(img, label, (cx0 + pad_x, cy0 + th + pad_y),
                    cv2.FONT_HERSHEY_SIMPLEX, fs, _COLOR_TXT, t_thick, cv2.LINE_AA)
    return img


COLS = ["id", "type", "label", "pats", "cx", "cy", "flags"]
PAT_CODE = {"Invoke": "I", "Toggle": "T", "SelectionItem": "S",
            "Value": "V", "ExpandCollapse": "E"}
TYPE_CODE = {
    "Button": "b", "Text": "t", "Edit": "e", "CheckBox": "c",
    "ComboBox": "o", "ListItem": "l", "TreeItem": "r", "TabItem": "a",
    "MenuItem": "m", "Hyperlink": "h", "Slider": "s", "Spinner": "p",
    "DataItem": "d", "Document": "n", "Image": "i", "ToolBar": "k",
    "Window": "w", "Pane": "g", "Group": "u", "MenuBar": "y",
    "Menu": "z", "ScrollBar": "q", "StatusBar": "f", "TitleBar": "j",
    "Separator": "x", "ProgressBar": "v", "RadioButton": "R",
}
CODE_TYPE = {v: k for k, v in TYPE_CODE.items()}


def _trunc(text, limit) -> str:
    if limit and int(limit) > 0 and len(text) > int(limit):
        return text[:int(limit) - 1] + "…"
    return text


def _type_repr(value) -> str:
    value = value or ""
    return TYPE_CODE.get(value, value)


def _drop_short(r, limit) -> bool:
    return (limit is not None and r.get("source") == "ocr"
            and len(r.get("label") or "") <= int(limit))


def compact_row(r, *, label_max=80) -> list:
    pats = "".join(PAT_CODE[p] for p in PATTERN_ORDER
                   if p in (r.get("patterns") or []))
    flags = ("d" if r.get("enabled") is False else "") + \
            ("o" if r.get("source") == "ocr" else "")
    label = _trunc(r.get("label") or "", label_max)
    cx, cy = r.get("center_screen") or [0, 0]
    return [r.get("id"), _type_repr(r.get("type", "")), label,
            pats, cx, cy, flags]


def compact_rows(records, limit=None, offset=0, *,
                 label_max=80, drop_short=None):
    offset = max(0, int(offset or 0))
    if drop_short is not None:
        records = [r for r in records if not _drop_short(r, drop_short)]
    rows = [compact_row(r, label_max=label_max) for r in records[offset:]]
    if limit is not None and int(limit) >= 0:
        rows = rows[:int(limit)]
    return rows


def compact_doc(st, *, limit=None, offset=0, extra=None,
                label_max=80, drop_short=None) -> dict:
    recs = st["records"]
    kept = (recs if drop_short is None
            else [r for r in recs if not _drop_short(r, drop_short)])
    rows = compact_rows(kept, limit, offset, label_max=label_max)
    d = {"ok": True, "v": 1, "state": st["state"][:16],
         "target": target_label(st["target"]),
         "frame": [st["fw"], st["fh"]], "count": len(recs), "shown": len(rows),
         "cols": COLS, "rows": rows}
    if drop_short is not None:
        d["dropped"] = len(recs) - len(kept)
    codes = sorted({r[1] for r in rows if r[1] in CODE_TYPE})
    if codes:
        d["types"] = {c: CODE_TYPE[c] for c in codes}
    if offset:
        d["offset"] = int(offset)
    if st["uia_info"].get("truncated"):
        d["uia_truncated"] = True
    if st.get("warnings"):
        d["warnings"] = list(st["warnings"])
    if extra:
        d.update(extra)
    return d


def full_doc(st, *, limit=None, offset=0, extra=None) -> dict:
    recs = st["records"]
    offset = max(0, int(offset or 0))
    out = recs[offset:]
    if limit is not None and int(limit) >= 0:
        out = out[:int(limit)]
    d = {"ok": True, "v": 1, "state": st["state"][:16],
         "target": target_label(st["target"]),
         "frame": [st["fw"], st["fh"]],
         "origin": [int(st["origin"][0]), int(st["origin"][1]),
                    int(st["origin"][2]), int(st["origin"][3])],
         "frame_rect": [int(v) for v in st["frame_screen_rect"]],
         "count": len(recs), "shown": len(out), "stats": st["stats"],
         "elements": out}
    if st["uia_info"].get("truncated"):
        d["uia_truncated"] = True
    if st.get("warnings"):
        d["warnings"] = list(st["warnings"])
    if extra:
        d.update(extra)
    return d


def near_elements(records, x=None, y=None, k=5, box=None) -> list:
    """对坐标或矩形框附近的元素排序，不设阈值；框模式优先按 IoU 排序。"""
    k = max(1, int(k))
    if box is not None:
        bx, by, bw, bh = [int(v) for v in box[:4]]
        bcx, bcy = bx + bw / 2.0, by + bh / 2.0
        scored = []
        for r in records:
            c = r.get("center_screen") or _center_of(r)
            if not c:
                continue
            rect = _rect_of(r)
            iou = _iou(rect, (bx, by, bw, bh)) if rect else 0.0
            inside = bool(rect) and (bx <= c[0] <= bx + bw and by <= c[1] <= by + bh)
            dist = int(((c[0] - bcx) ** 2 + (c[1] - bcy) ** 2) ** 0.5)
            scored.append(((iou, int(inside), -dist), r, dist, inside, iou))
        scored.sort(key=lambda t: t[0], reverse=True)
        return [{"id": r.get("id"), "type": r.get("type", ""),
                 "label": el_label(r), "iou": round(iou, 3), "d": dist,
                 "in": inside, "cx": c[0], "cy": c[1]}
                for _k, r, dist, inside, iou in scored[:k]
                for c in [r.get("center_screen") or _center_of(r)]]
    scored = []
    for r in records:
        c = r.get("center_screen") or _center_of(r)
        if not c:
            continue
        rect = _rect_of(r)
        inside = bool(rect) and (rect[0] <= x <= rect[0] + rect[2]
                                 and rect[1] <= y <= rect[1] + rect[3])
        dist = int(((c[0] - x) ** 2 + (c[1] - y) ** 2) ** 0.5)
        scored.append(((inside, -dist), r, dist, inside))
    scored.sort(key=lambda t: t[0], reverse=True)
    return [{"id": r.get("id"), "type": r.get("type", ""),
             "label": el_label(r), "d": dist, "in": inside,
             "cx": c[0], "cy": c[1]}
            for _k, r, dist, inside in scored[:k]
            for c in [r.get("center_screen") or _center_of(r)]]


def crop_scale(frame, rect_frame, pad=8, scale=2.0, max_edge=None):
    """帧内矩形 -> (缩放图, 实际区域 (x,y,w,h), 实际 scale, note)。"""
    import cv2
    import numpy as np
    fh, fw = frame.shape[:2]
    rx, ry, rw, rh = (int(v) for v in rect_frame)
    x0 = max(0, rx - pad)
    y0 = max(0, ry - pad)
    x1 = min(fw, rx + rw + pad)
    y1 = min(fh, ry + rh + pad)
    if x1 - x0 < 2 or y1 - y0 < 2:
        raise GuiError("E_TARGET_NOT_FOUND", "缩放区域在帧外（元素可能已移动）",
                       hint="请重新执行 look 后再 zoom")
    region = (x0, y0, x1 - x0, y1 - y0)
    rw, rh = region[2], region[3]
    s = float(scale)
    if s <= 0:
        raise GuiError("E_INVALID_ARG", "--scale 必须 > 0")
    note = None
    if max_edge is not None:
        if float(max_edge) <= 0:
            raise GuiError("E_INVALID_ARG", "--max-edge 必须 > 0")
        s = min(s, float(max_edge) / max(rw, rh))
    if max(rw, rh) * s > 4096:
        s = 4096.0 / max(rw, rh)
        note = "缩放钳制到长边 4096"
    crop = np.ascontiguousarray(frame[y0:y1, x0:x1])
    ow, oh = max(1, int(round(rw * s))), max(1, int(round(rh * s)))
    img = crop if (ow, oh) == (rw, rh) else cv2.resize(
        crop, (ow, oh), interpolation=cv2.INTER_CUBIC)
    return img, region, s, note


# ---------------------------- 观测 ----------------------------

def load_elements_file(path):
    p = Path(path)
    if not p.exists():
        raise GuiError("E_FILE_NOT_FOUND", f"文件不存在: {p}",
                       hint="请先执行 look --json 生成完整元素表")
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:
        raise GuiError("E_INVALID_ARG", f"JSON 解析失败: {e}")
    els = doc.get("elements") if isinstance(doc, dict) else None
    if not isinstance(els, list):
        raise GuiError("E_INVALID_ARG", "JSON 缺少 elements 数组",
                       hint="需要 look --json 的完整表，不是 stdout 的 compact 视图")
    return doc, els


def capture_frame(shot, target, timeout=10.0):
    try:
        if target["kind"] == "hwnd":
            return shot.capture_once(window_hwnd=parse_hwnd(target["hwnd"]),
                                     timeout=timeout)
        return shot.capture_once(monitor_index=int(target.get("index", 1)),
                                 timeout=timeout)
    except ImportError as e:
        raise GuiError("E_DEP_MISSING", str(e),
                       hint="pip install windows-capture")
    except Exception as e:
        msg = str(e)
        code = "E_CAPTURE_TIMEOUT" if "超时" in msg else "E_CAPTURE_FAILED"
        if "最小化" in msg:
            hint = "请先恢复窗口；最小化窗口无 DWM 合成帧"
        else:
            hint = "确认窗口存在且未最小化；或改用 look --targets 取 hwnd"
        raise GuiError(code, msg, hint=hint)


def resolve_runtime(target, shot):
    target = parse_target(target)
    if target["kind"] == "hwnd":
        hwnd = parse_hwnd(target["hwnd"])
        origin, fallback = get_window_origin(hwnd)
        return target, hwnd, origin, fallback
    if target["kind"] == "title":
        hwnd, title = resolve_window(target["title"])
        origin, fallback = get_window_origin(hwnd)
        return {"kind": "hwnd", "hwnd": f"0x{hwnd:X}", "title": title}, \
            hwnd, origin, fallback
    idx = int(target["index"])
    origin = monitor_origin(idx, shot)
    return {"kind": "monitor", "index": idx}, None, origin, False


def observe(target, *, region=None, ocr_mode="auto", timeout=10.0,
            depth=8, max_visit=4000, min_size=8, shot=None) -> dict:
    """捕获 + UIA + OCR + 融合；返回 state（frame/records/state/origin/...）。"""
    if shot is None:
        shot = load_capture()
    target, hwnd, origin, fallback = resolve_runtime(target, shot)
    frame = capture_frame(shot, target, timeout)
    fh, fw = frame.shape[:2]
    offset = [0, 0]
    crop_applied = None
    if region:
        try:
            frame, applied = shot.crop_frame(frame, *parse_rect(region))
        except GuiError:
            raise
        except Exception as e:
            raise GuiError("E_INVALID_ARG", str(e))
        fh, fw = frame.shape[:2]
        crop_applied = [int(applied[0]), int(applied[1]),
                        int(applied[2]), int(applied[3])]
        offset = [crop_applied[0], crop_applied[1]]

    frame_screen_rect = (origin[0] + offset[0], origin[1] + offset[1], fw, fh)
    uia_elems, uia_info = [], {"visited": 0, "kept": 0,
                               "truncated": False, "note": "非句柄目标"}
    if hwnd:
        try:
            raw, uia_info = extract_uia(frame_screen_rect, hwnd=hwnd,
                                        max_depth=depth, max_visit=max_visit,
                                        min_size=min_size)
            for el in raw:
                el["rect_frame"] = screen_to_frame(el.pop("rect_screen"),
                                                   origin[:2], offset)
            uia_elems = raw
            uia_info["note"] = None
        except ImportError:
            uia_info = {"visited": 0, "kept": 0, "truncated": False,
                        "note": "uiautomation 未安装"}
        except Exception as e:
            uia_info = {"visited": 0, "kept": 0, "truncated": False,
                        "note": f"UIA 提取失败: {e}"}

    engine = make_ocr_cached(ocr_mode)
    lines = []
    if engine is not None:
        try:
            lines = engine.recognize(frame)
        except Exception:
            engine = None

    merged, stats = fuse(uia_elems, lines)
    records = finalize_records(merged, origin[:2], offset)
    warnings = []
    if target["kind"] == "monitor":
        if (fw, fh) != (origin[2], origin[3]):
            warnings.append("捕获帧与显示器尺寸不一致，多显示器编号可能错位")
    if fallback:
        warnings.append("窗口原点来自 GetWindowRect 回退，坐标可能存在数像素偏差")
    if target["kind"] == "hwnd" and uia_info.get("note"):
        warnings.append(uia_info["note"])
    return {
        "frame": frame, "merged": merged, "records": records,
        "target": target, "origin": origin, "offset": offset,
        "crop": crop_applied, "hwnd": hwnd, "stats": stats,
        "uia_info": uia_info, "engine": getattr(engine, "name", None),
        "state": state_fingerprint(frame, records),
        "fw": int(fw), "fh": int(fh),
        "frame_screen_rect": frame_screen_rect,
        "warnings": warnings,
    }
