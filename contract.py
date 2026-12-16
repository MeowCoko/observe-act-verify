#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""contract.py - 错误契约与对外 JSON schema（v1.1）。

对外文档：look / act / wait / flow / status / error。
校验器无第三方依赖，供测试与可选自检使用；运行时不做 schema 校验。
"""
from __future__ import annotations

VERSION = "1.1.0"

ERROR_CODES = (
    "E_INVALID_ARG", "E_UNSUPPORTED_PLATFORM", "E_DEP_MISSING",
    "E_TARGET_NOT_FOUND", "E_WINDOW_AMBIGUOUS", "E_CAPTURE_FAILED",
    "E_CAPTURE_TIMEOUT", "E_FILE_NOT_FOUND", "E_ELEMENT_NOT_FOUND",
    "E_ELEMENT_GONE", "E_PATTERN_UNAVAILABLE", "E_EXEC_FAILED",
    "E_SERVICE_UNREACHABLE", "E_INTERNAL", "E_USER_ACTIVE",
    "E_STALE_SNAPSHOT",
)


class GuiError(Exception):
    """带错误码的结构化异常；extra 字段会并入 error 对象（如 available、nearest）。"""

    def __init__(self, code: str, msg: str, hint: str | None = None, **extra):
        super().__init__(msg)
        self.code = code
        self.msg = msg
        self.hint = hint
        self.extra = extra

    def doc(self) -> dict:
        e = {"code": self.code, "msg": self.msg}
        if self.hint:
            e["hint"] = self.hint
        e.update(self.extra)
        return {"ok": False, "error": e}


def error_doc(exc: Exception) -> dict:
    """将任意异常转换为统一错误文档。"""
    if isinstance(exc, GuiError):
        return exc.doc()
    if isinstance(exc, FileNotFoundError):
        return {"ok": False, "error": {
            "code": "E_FILE_NOT_FOUND", "msg": str(exc),
            "hint": "请先执行 look --json 生成完整元素表"}}
    if isinstance(exc, ImportError):
        return {"ok": False, "error": {
            "code": "E_DEP_MISSING", "msg": str(exc),
            "hint": "pip install windows-capture numpy opencv-python uiautomation rapidocr onnxruntime-directml"}}
    return {"ok": False, "error": {
        "code": "E_INTERNAL", "msg": f"{type(exc).__name__}: {exc}",
        "hint": "请携带命令与完整错误信息反馈"}}


_RECT2 = {"type": "array", "items": {"type": "integer"}, "minItems": 2}
_RECT4 = {"type": "array", "items": {"type": "integer"}, "minItems": 4}
_ELEMENT = {
    "type": "object",
    "required": ["id", "source", "type", "label", "center_screen", "rect_screen"],
    "additionalProperties": False,
    "properties": {
        "id": {"type": "integer"},
        "source": {"type": "string", "enum": ["uia", "ocr", "fused"]},
        "type": {"type": "string"},
        "label": {"type": "string"},
        "name": {"type": ["string", "null"]},
        "text": {"type": ["string", "null"]},
        "enabled": {"type": ["boolean", "null"]},
        "patterns": {"type": "array", "items": {"type": "string"}},
        "automation_id": {"type": "string"},
        "rect_frame": _RECT4,
        "center_frame": _RECT2,
        "rect_screen": _RECT4,
        "center_screen": _RECT2,
        "ocr_score": {"type": ["number", "null"]},
    },
}

SCHEMAS = {
    "look_result": {
        "type": "object",
        "required": ["ok"],
        "additionalProperties": False,
        "properties": {
            "ok": {"type": "boolean"},
            "v": {"type": "integer"},
            "state": {"type": "string"},
            "target": {"type": ["string", "null"]},
            "frame": _RECT2,
            "origin": _RECT4,
            "frame_rect": _RECT4,
            "count": {"type": "integer"},
            "shown": {"type": "integer"},
            "offset": {"type": "integer"},
            "cols": {"type": "array", "items": {"type": "string"}},
            "rows": {"type": "array", "items": {"type": "array"}},
            "types": {"type": "object"},
            "dropped": {"type": "integer"},
            "delta": {"type": "object"},
            "near": {"type": "array", "items": {"type": "object"}},
            "zoom": {"type": "object"},
            "image": {"type": "string"},
            "elements": {"type": "array", "items": _ELEMENT},
            "stats": {"type": "object"},
            "uia_truncated": {"type": "boolean"},
            "monitors": {"type": "array", "items": {"type": "object"}},
            "windows": {"type": "array", "items": {"type": "object"}},
            "warnings": {"type": "array", "items": {"type": "string"}},
        },
    },
    "act_result": {
        "type": "object",
        "required": ["ok"],
        "additionalProperties": False,
        "properties": {
            "ok": {"type": "boolean"},
            "op": {"type": "string"},
            "via": {"type": "string", "enum": ["uia", "input"]},
            "input": {"type": "string", "enum": ["background", "system"]},
            "waitedMs": {"type": "integer"},
            "id": {"type": "integer"},
            "tier": {"type": "string"},
            "at": _RECT2,
            "changed": {"type": ["boolean", "null"]},
            "frame": {"type": ["boolean", "null"]},
            "after": {"type": "object"},
            "diff": {"type": "object"},
            "settle": {"type": "number"},
        },
    },
    "wait_result": {
        "type": "object",
        "required": ["ok", "reason"],
        "additionalProperties": False,
        "properties": {
            "ok": {"type": "boolean"},
            "reason": {"type": "string"},
            "elapsed": {"type": "number"},
            "polls": {"type": "integer"},
            "errors": {"type": "integer"},
            "state": {"type": "string"},
            "delta": {"type": "object"},
        },
    },
    "flow_result": {
        "type": "object",
        "required": ["ok", "steps", "elapsedMs", "results"],
        "additionalProperties": False,
        "properties": {
            "ok": {"type": "boolean"},
            "steps": {"type": "integer"},
            "elapsedMs": {"type": "integer"},
            "results": {"type": "array", "items": {
                "type": "object", "required": ["step", "result"],
                "additionalProperties": False,
                "properties": {"step": {"type": "integer"},
                               "result": {"type": "object"}},
            }},
        },
    },
    "status_result": {
        "type": "object",
        "required": ["ok", "v", "version", "platform", "capture", "uia", "ocr",
                     "ocrWarm", "input", "idleMs", "desktopLocked", "foreground",
                     "daemon", "pid"],
        "additionalProperties": False,
        "properties": {
            "ok": {"type": "boolean"},
            "v": {"type": "integer"},
            "version": {"type": "string"},
            "platform": {"type": "string"},
            "capture": {"type": "boolean"},
            "uia": {"type": "boolean"},
            "ocr": {"type": "boolean"},
            "ocrWarm": {"type": "boolean"},
            "input": {"type": "object"},
            "idleMs": {"type": ["integer", "null"]},
            "desktopLocked": {"type": ["boolean", "null"]},
            "foreground": {"type": ["object", "null"]},
            "daemon": {"type": "boolean"},
            "pid": {"type": "integer"},
            "uptimeSec": {"type": "number"},
        },
    },
    "error": {
        "type": "object",
        "required": ["ok", "error"],
        "additionalProperties": False,
        "properties": {
            "ok": {"type": "boolean"},
            "error": {
                "type": "object",
                "required": ["code", "msg"],
                "properties": {
                    "code": {"type": "string", "enum": list(ERROR_CODES)},
                    "msg": {"type": "string", "minLength": 1},
                    "hint": {"type": "string"},
                    "available": {"type": "array", "items": {"type": "string"}},
                    "nearest": {"type": "array", "items": {"type": "object"}},
                    "ids": {"type": "array", "items": {"type": "integer"}},
                    "expected": {"type": "array", "items": {"type": "integer"}},
                    "actual": {"type": "array", "items": {"type": "integer"}},
                    "step": {"type": "integer"},
                    "quietMs": {"type": "integer"},
                    "idleMs": {"type": "integer"},
                    "requestedSnapshot": {"type": "string"},
                    "currentState": {"type": "string"},
                },
            },
        },
    },
}


def _type_ok(v, t) -> bool:
    if t == "object":
        return isinstance(v, dict)
    if t == "array":
        return isinstance(v, list)
    if t == "string":
        return isinstance(v, str)
    if t == "boolean":
        return isinstance(v, bool)
    if t == "integer":
        return isinstance(v, int) and not isinstance(v, bool)
    if t == "number":
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    if t == "null":
        return v is None
    return True


def _validate(v, spec, path, errs):
    if not isinstance(spec, dict):
        return
    t = spec.get("type")
    if t is not None:
        types = t if isinstance(t, list) else [t]
        if not any(_type_ok(v, x) for x in types):
            errs.append(f"{path}: 期望 {types}，得到 {type(v).__name__}")
            return
    if "enum" in spec and v not in spec["enum"]:
        errs.append(f"{path}: {v!r} 不在 {spec['enum']}")
    if isinstance(v, str):
        if len(v) < spec.get("minLength", 0):
            errs.append(f"{path}: 长度 < {spec['minLength']}")
    if isinstance(v, list):
        if len(v) < spec.get("minItems", 0):
            errs.append(f"{path}: 元素数 < {spec['minItems']}")
        items = spec.get("items")
        if items:
            for i, item in enumerate(v):
                _validate(item, items, f"{path}[{i}]", errs)
    if isinstance(v, dict):
        for k in spec.get("required", []):
            if k not in v:
                errs.append(f"{path}: 缺少 {k}")
        props = spec.get("properties") or {}
        if spec.get("additionalProperties") is False:
            for k in v:
                if k not in props:
                    errs.append(f"{path}: 未知字段 {k}")
        for k, sub in props.items():
            if k in v:
                _validate(v[k], sub, f"{path}.{k}", errs)


def validate(doc, name: str) -> list:
    """返回错误列表；空列表表示通过。"""
    spec = SCHEMAS.get(name)
    if spec is None:
        return [f"未知 schema: {name}"]
    errs = []
    _validate(doc, spec, "$", errs)
    return errs
