#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_gui_offline.py - 离线自测（可在任意平台运行）。

覆盖坐标、融合、compact 投影、差异、重定位、原语执行、wait、契约、CLI 解析与 serve 分发；
不依赖真实 WGC/UIA 环境。
"""
import os
import json
import shutil
import sys
import tempfile
import types
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import action  # noqa: E402
import contract as ct  # noqa: E402
import gui  # noqa: E402
import perception as pc  # noqa: E402

PASS = 0


def check(name, cond, detail=""):
    global PASS
    assert cond, f"[FAIL] {name} {detail}"
    PASS += 1
    print(f"  [PASS] {name}")


# ---------------------------- 几何 ----------------------------

def t_geometry():
    print("== 几何 ==")
    r = pc.screen_to_frame([150, 210, 40, 20], (100, 200))
    check("窗口原点换算", r == [50, 10, 40, 20], str(r))
    r = pc.screen_to_frame([100, 300, 40, 20], (-1920, 0))
    check("负坐标显示器", r == [2020, 300, 40, 20], str(r))
    r = pc.screen_to_frame([300, 300, 40, 20], (100, 200), (150, 60))
    check("裁剪偏移叠加", r == [50, 40, 40, 20], str(r))
    check("IoU 完全重合", pc._iou([0, 0, 10, 10], [0, 0, 10, 10]) == 1.0)
    check("IoU 不相交", pc._iou([0, 0, 10, 10], [100, 100, 10, 10]) == 0.0)
    v = pc._iou([0, 0, 10, 10], [5, 0, 10, 10])
    check("IoU 半交=1/3", abs(v - 1 / 3) < 1e-9, str(v))


# ---------------------------- 融合 ----------------------------

def _mk_uia():
    return [
        {"source": "uia", "type": "Button", "name": "Save", "text": None,
         "enabled": True, "patterns": ["Invoke"], "automation_id": "b1",
         "rect_frame": [40, 60, 110, 34]},
        {"source": "uia", "type": "Button", "name": "Cancel", "text": None,
         "enabled": False, "patterns": [], "automation_id": "b2",
         "rect_frame": [300, 60, 90, 34]},
        {"source": "uia", "type": "CheckBox", "name": "Auto", "text": None,
         "enabled": True, "patterns": ["Toggle"], "automation_id": "c1",
         "rect_frame": [40, 120, 130, 28]},
        {"source": "uia", "type": "Edit", "name": "", "text": None,
         "enabled": True, "patterns": ["Value"], "automation_id": "e1",
         "rect_frame": [40, 170, 200, 30]},
        {"source": "uia", "type": "ListItem", "name": "row", "text": None,
         "enabled": True, "patterns": [], "automation_id": "row1",
         "rect_frame": [30, 50, 140, 54]},
    ]


def t_fuse():
    print("== 融合 ==")
    lines = [
        {"text": "Save", "box": [50, 68, 62, 18], "score": None},
        {"text": "Auto", "box": [50, 126, 44, 16], "score": None},
        {"text": "hello world", "box": [48, 178, 92, 16], "score": 0.97},
        {"text": "Total: 42", "box": [330, 198, 84, 18], "score": 0.95},
        {"text": "低分噪声", "box": [10, 300, 60, 14], "score": 0.10},
    ]
    merged, stats = pc.fuse(_mk_uia(), lines)
    check("融合计数", stats["fused"] == 3 and stats["ocr_only"] == 1, str(stats))
    check("低分被过滤", stats["ocr"] == 5 and stats["fused"] + stats["ocr_only"] == 4)
    by_name = {e.get("name"): e for e in merged}
    save = by_name["Save"]
    check("OCR 文本并入 UIA", save["source"] == "fused" and save["text"] == "Save")
    check("UIA 属性保留", save["patterns"] == ["Invoke"] and save["automation_id"] == "b1")
    edit = by_name["hello world"]
    check("无名 Edit 补名", edit["type"] == "Edit" and edit["source"] == "fused")
    text_el = by_name["Total: 42"]
    check("纯 OCR Text", text_el["source"] == "ocr" and text_el["type"] == "Text")
    check("禁用保留", by_name["Cancel"]["enabled"] is False)
    check("包含取最小容器", save["automation_id"] == "b1")

    recs = pc.finalize_records(merged, (100, 200), (0, 0))
    r = next(x for x in recs if x["label"] == "Save")
    check("双坐标 rect_screen", r["rect_screen"] == [140, 260, 110, 34], str(r["rect_screen"]))
    check("双坐标 center_screen", r["center_screen"] == [195, 277], str(r["center_screen"]))
    check("记录有 label", r["label"] == "Save")

    dup = [dict(_mk_uia()[0]), dict(_mk_uia()[0])]
    _m, s2 = pc.fuse(dup, [])
    check("同矩形去重", len(_m) == 1 and s2["dedup"] == 1, str(s2))


# ---------------------------- compact ----------------------------

def _record(rid, name, *, source="uia", patterns=("Invoke",), aid="",
            x=100, y=200, w=40, h=20, enabled=True):
    return {"id": rid, "source": source, "type": "Button", "label": name,
            "name": name, "text": None, "enabled": enabled,
            "patterns": list(patterns), "automation_id": aid,
            "rect_frame": [0, 0, w, h], "center_frame": [w // 2, h // 2],
            "rect_screen": [x, y, w, h],
            "center_screen": [x + w // 2, y + h // 2]}


def t_compact():
    print("== compact 投影 ==")
    recs = [_record(1, "保存", patterns=("Invoke", "Toggle")),
            _record(2, "禁用", patterns=(), enabled=False),
            _record(3, "OCR 文本", source="ocr", patterns=(), x=500)]
    row = pc.compact_row(recs[0])
    check("row 列顺序", row[:4] == [1, "b", "保存", "I"] or
          row[:4] == [1, "b", "保存", "IT"], str(row))
    check("row 中心", row[4:6] == [120, 210], str(row))
    check("禁用 flag", pc.compact_row(recs[1])[-1] == "d")
    check("OCR flag", pc.compact_row(recs[2])[-1] == "o")
    long = _record(4, "x" * 100)
    check("label 截断", len(pc.compact_row(long)[2]) == 80)
    check("label_max 参数", len(pc.compact_row(long, label_max=10)[2]) == 10)
    st = {"records": recs, "state": "a" * 40, "target": {"kind": "hwnd", "hwnd": "0x1"},
          "fw": 800, "fh": 600, "origin": (0, 0, 800, 600),
          "frame_screen_rect": (0, 0, 800, 600),
          "stats": {"uia": 3}, "uia_info": {"truncated": False}}
    d = pc.compact_doc(st, limit=2, offset=1)
    check("compact count", d["count"] == 3 and d["shown"] == 2 and d["offset"] == 1)
    check("compact cols", d["cols"] == pc.COLS)
    check("compact state 前缀", d["state"] == "a" * 16)
    check("compact types", d.get("types") == {"b": "Button"}, str(d))
    golden = {"ok": True, "v": 1, "state": "a" * 16, "target": "hwnd:0x1",
              "frame": [800, 600], "count": 3, "shown": 2, "offset": 1,
              "cols": pc.COLS, "types": {"b": "Button"},
              "rows": [pc.compact_row(recs[1]), pc.compact_row(recs[2])]}
    check("compact golden", d == golden, str(d))
    st2 = {**st, "records": recs + [_record(4, "x", source="ocr", patterns=())]}
    d2 = pc.compact_doc(st2, drop_short=2)
    check("drop short ocr", d2["count"] == 4 and d2["shown"] == 3
          and d2["dropped"] == 1, str(d2))
    p = Path(tempfile.mkdtemp()) / "x.json"
    pc.save_json({"a": 1, "b": [1, 2]}, p)
    txt = p.read_text(encoding="utf-8")
    check("save_json 紧凑", '", "' not in txt and '": "' not in txt, txt)
    f = pc.full_doc(st)
    check("full origin", f["origin"] == [0, 0, 800, 600])
    check("full elements", len(f["elements"]) == 3)
    check("full state 前缀", f["state"] == "a" * 16)
    check("compact 无 elements", "elements" not in d)


def t_look_modes():
    print("== look 邻域/放大 ==")
    recs = [_record(1, "保存", x=100, y=200),
            _record(2, "取消", x=500, y=200)]
    near = pc.near_elements(recs, 125, 205, k=2)
    check("near 包含优先", near[0]["id"] == 1 and near[0]["in"] is True, str(near))
    check("near 返回距离", near[0]["d"] == 7, str(near))
    box = pc.near_elements(recs, box=(100, 200, 40, 20), k=2)
    check("box IoU 第一", box[0]["id"] == 1 and box[0]["iou"] == 1.0, str(box))
    check("box 不设阈值", len(box) == 2 and box[1]["iou"] == 0.0, str(box))
    frame = np.zeros((100, 200, 4), np.uint8)
    img, region, s, note = pc.crop_scale(frame, [10, 20, 30, 40], pad=5, scale=2)
    check("crop_scale 区域", region == (5, 15, 40, 50), str(region))
    check("crop_scale 尺寸", img.shape[:2] == (100, 80) and s == 2.0, str(img.shape))
    check("target 规范串", pc.target_label({"kind": "hwnd", "hwnd": "0x1"}) == "hwnd:0x1")


# ---------------------------- diff ----------------------------

def t_diff():
    print("== diff ==")
    base = [_record(1, "保存", aid="b1"), _record(2, "取消", aid="b2")]
    d = pc.diff_elements(base, base)
    check("自比零差异", not d["added"] and not d["removed"] and not d["changed"], str(d))
    check("自比匹配", d["matched"] == 2 and d["unchanged"] == 2)

    cur = [_record(1, "保存中", aid="b1"), _record(2, "取消", aid="b2", enabled=False)]
    d = pc.diff_elements(base, cur)
    check("label 变化", d["changed"][0]["changes"]["label"] == ["保存", "保存中"])
    check("enabled 变化", d["changed"][1]["changes"]["enabled"] == [True, False])
    delta = pc.delta_view(base, cur)
    check("delta changed 行", [1, "label", "保存", "保存中"] in delta["changed"])
    check("delta 计数", delta["matched"] == 2 and delta["unchanged"] == 0)

    moved = [_record(1, "保存", aid="b1", x=140), _record(2, "取消", aid="b2")]
    d = pc.diff_elements(base, moved)
    check("center 位移", d["changed"][0]["changes"]["center"] == [[120, 210], [160, 210]])

    added = base + [_record(3, "打印")]
    d = pc.diff_elements(base, added)
    check("added", len(d["added"]) == 1 and d["added"][0]["id"] == 3)
    delta = pc.delta_view(base, added)
    check("delta added 用 compact 行", delta["added"] == [pc.compact_row(added[-1])],
          str(delta))
    check("delta types", delta.get("types") == {"b": "Button"}, str(delta))
    d = pc.diff_elements(added, base)
    check("removed", len(d["removed"]) == 1 and d["removed"][0]["id"] == 3)


# ---------------------------- 重定位 ----------------------------

def t_relocate():
    print("== 重定位 ==")
    target = _record(1, "保存", aid="b1")
    fresh = [dict(_record(9, "保存", aid="b1", x=400))]
    el, tier = pc.relocate_element(target, fresh)
    check("aid 匹配", el is fresh[0] and tier == "automation_id")
    fresh = [dict(_record(9, "保存", aid="", x=400))]
    el, tier = pc.relocate_element(target, fresh)
    check("type+label 匹配", el is fresh[0] and tier == "type+label")
    fresh = [dict(_record(9, "", aid="", x=100))]
    el, tier = pc.relocate_element(target, fresh)
    check("type+IoU 匹配", el is fresh[0] and tier == "type+iou")
    fresh = [dict(_record(9, "其他", aid="", x=900))]
    el, nearest = pc.relocate_element(target, fresh)
    check("gone 返回最近邻", el is None and len(nearest) == 1 and nearest[0]["id"] == 9)


# ---------------------------- 原语 ----------------------------

class FakeCtrl:
    def __init__(self, name, x=100, y=200, w=40, h=20, patterns=(),
                 aid="", toggle=0, value=None):
        self.Name = name
        self.AutomationId = aid
        self.IsEnabled = True
        self.ToggleState = toggle
        self.Value = value
        self._rect = (x, y, w, h)
        self.focused = False
        for p in ("Invoke", "Toggle", "SelectionItem", "Value", "ExpandCollapse"):
            setattr(self, f"Is{p}PatternAvailable", p in patterns)

    @property
    def BoundingRectangle(self):
        x, y, w, h = self._rect

        class _R:
            pass
        r = _R()
        r.left, r.top, r.right, r.bottom = x, y, x + w, y + h
        return r

    def SetFocus(self):
        self.focused = True


class FlipBackend(action.FakeBackend):
    def uia_toggle(self, ctrl):
        super().uia_toggle(ctrl)
        ctrl.ToggleState = 1

    def uia_set_value(self, ctrl, value):
        super().uia_set_value(ctrl, value)
        ctrl.Value = value


def _act_args(ref=None, op=None, value=None, keys=None, type_text=None,
              from_json=None, input="system", quiet_ms=0, max_wait_ms=1000,
              snapshot=None):
    return types.SimpleNamespace(ref=ref, op=op, value=value, keys=keys,
                                 type_text=type_text, from_json=from_json,
                                 settle=0.0, timeout=10.0, depth=8,
                                 max_visit=4000, min_size=8,
                                 input=input, quiet_ms=quiet_ms,
                                 max_wait_ms=max_wait_ms, snapshot=snapshot)


def _frame():
    f = np.full((100, 100, 4), 255, np.uint8)
    f[:, :, 3] = 255
    return f


def _doc_with(rec):
    return ({"target": {"kind": "hwnd", "hwnd": "0x1A0B2C"},
             "frame_rect": [100, 200, 800, 600], "elements": [rec]}, [rec])


def t_act():
    print("== 原语执行 ==")
    cap = lambda target, timeout: _frame()  # noqa: E731

    rec = _record(1, "保存", aid="b1")
    ctrl = FakeCtrl("保存", x=300, y=400, aid="b1", patterns=("Invoke",))
    ext = lambda *a, **k: ([dict(rec, _ctrl=ctrl)], {"truncated": False})  # noqa: E731
    bk = action.FakeBackend()
    doc = action.run_act(_act_args("1", "invoke"), backend=bk,
                         from_doc=_doc_with(rec), extract=ext, capture=cap)
    check("invoke 使用 UIA", bk.calls == [("uia_invoke", "保存")], str(bk.calls))
    check("act id", doc["id"] == 1 and doc["via"] == "uia")
    check("invoke 无变化证据", doc["changed"] is False and doc["frame"] is False,
          str(doc))
    check("after 字段完整", set(doc["after"]) ==
          {"label", "enabled", "toggle", "value", "expand"}, str(doc))

    ctrl_t = FakeCtrl("开关", x=300, y=400, aid="t1",
                      patterns=("Toggle",), toggle=0)
    rec_t = _record(1, "开关", patterns=("Toggle",), aid="t1")
    ext_t = lambda *a, **k: ([dict(rec_t, _ctrl=ctrl_t)], {})  # noqa: E731
    bk_t = FlipBackend()
    doc = action.run_act(_act_args("1", "toggle"), backend=bk_t,
                         from_doc=_doc_with(rec_t), extract=ext_t, capture=cap)
    check("toggle 使用 UIA", bk_t.calls == [("uia_toggle", "开关")])
    check("toggle 证据", doc["changed"] is True and doc["frame"] is False
          and doc["diff"]["toggle"] == [0, 1], str(doc))

    ctrl_v = FakeCtrl("输入", aid="v1", patterns=("Value",), value="旧")
    rec_v = _record(1, "输入", patterns=("Value",), aid="v1")
    rec_v["type"] = "Edit"
    ext_v = lambda *a, **k: ([dict(rec_v, _ctrl=ctrl_v)], {})  # noqa: E731
    bk_v = FlipBackend()
    doc = action.run_act(_act_args("1", "set", "新文本"), backend=bk_v,
                         from_doc=_doc_with(rec_v), extract=ext_v, capture=cap)
    check("set 使用 UIA", bk_v.calls == [("uia_set_value", "输入", "新文本")])
    check("set 值证据", doc["changed"] is True and doc["diff"]["value"] == ["旧", "新文本"],
          str(doc))

    ctrl_c = FakeCtrl("画布", x=300, y=400, aid="c1", patterns=())
    rec_c = _record(1, "画布", patterns=(), aid="c1")
    ext_c = lambda *a, **k: ([dict(rec_c, _ctrl=ctrl_c)], {})  # noqa: E731
    bk_c = action.FakeBackend()
    doc = action.run_act(_act_args("1", "click"), backend=bk_c,
                         from_doc=_doc_with(rec_c), extract=ext_c, capture=cap)
    check("click 走物理", bk_c.calls == [("send_click", 320, 410, "left")],
          str(bk_c.calls))
    check("click via input", doc["via"] == "input")

    for op, expected in [
        ("rightclick", ("send_click", 320, 410, "right")),
        ("doubleclick", ("send_double_click", 320, 410)),
        ("drag", ("send_drag", 320, 410, 500, 600)),
    ]:
        bk_n = action.FakeBackend()
        val = "500,600" if op == "drag" else None
        action.run_act(_act_args("1", op, val), backend=bk_n,
                       from_doc=_doc_with(rec_c), extract=ext_c, capture=cap)
        check(f"{op} 原语", bk_n.calls == [expected], str(bk_n.calls))

    # OCR-only：type 必须点击后输入（旧版 bug 回归）
    rec_o = _record(1, "自绘输入", source="ocr", patterns=(), aid="")
    called = {"extract": 0}

    def ext_o(*a, **k):
        called["extract"] += 1
        return [], {}
    bk_o = action.FakeBackend()
    action.run_act(_act_args("1", "type", "你好"), backend=bk_o,
                   from_doc=_doc_with(rec_o), extract=ext_o, capture=cap)
    check("OCR type 先点击", bk_o.calls[0][0] == "send_click", str(bk_o.calls))
    check("OCR type 再输入", bk_o.calls[1] == ("send_unicode", "你好"), str(bk_o.calls))
    check("OCR 跳过重定位", called["extract"] == 0)

    # 有控件 type：focus + unicode
    ctrl_i = FakeCtrl("输入", aid="i1", patterns=("Value",))
    rec_i = _record(1, "输入", patterns=("Value",), aid="i1")
    ext_i = lambda *a, **k: ([dict(rec_i, _ctrl=ctrl_i)], {})  # noqa: E731
    bk_i = action.FakeBackend()
    action.run_act(_act_args("1", "type", "abc"), backend=bk_i,
                   from_doc=_doc_with(rec_i), extract=ext_i, capture=cap)
    check("UIA type focus", bk_i.calls[0] == ("uia_focus", "输入"), str(bk_i.calls))
    check("UIA type unicode", bk_i.calls[1] == ("send_unicode", "abc"))

    bk_w = action.FakeBackend()
    action.run_act(_act_args("1", "wheel", "3"), backend=bk_w,
                   from_doc=_doc_with(rec_c), extract=ext_c, capture=cap)
    check("wheel 物理", bk_w.calls == [("send_wheel", 320, 410, 3)], str(bk_w.calls))

    bk_k = action.FakeBackend()
    action.run_act(_act_args(keys="Ctrl+S"), backend=bk_k, capture=cap)
    check("keys 全局", bk_k.calls == [("send_keys", "Ctrl+S")])

    bk_g = action.FakeBackend()
    action.run_act(_act_args(type_text="全局输入"), backend=bk_g, capture=cap)
    check("全局 type", bk_g.calls == [("send_unicode", "全局输入")])

    # 缺模式：返回错误并附带 available，不降级
    ctrl_x = FakeCtrl("只有开关", aid="x1", patterns=("Toggle",))
    rec_x = _record(1, "只有开关", patterns=("Toggle",), aid="x1")
    ext_x = lambda *a, **k: ([dict(rec_x, _ctrl=ctrl_x)], {})  # noqa: E731
    try:
        action.run_act(_act_args("1", "invoke"), backend=action.FakeBackend(),
                       from_doc=_doc_with(rec_x), extract=ext_x, capture=cap)
        check("缺模式返回错误", False)
    except ct.GuiError as e:
        check("缺模式返回错误", e.code == "E_PATTERN_UNAVAILABLE"
              and e.extra.get("available") == ["Toggle"], str(e.extra))

    # 窗口移动后 UIA 仍按身份重定位（搜索用当前窗口矩形）
    moved_calls = []

    def ext_moved(rect, **kw):
        moved_calls.append(rect)
        return ([dict(rec, _ctrl=ctrl)], {})

    pc.get_window_origin = lambda hwnd: ([1500, 200, 800, 600], False)
    try:
        action.run_act(_act_args("1", "invoke"), backend=action.FakeBackend(),
                       from_doc=_doc_with(rec), extract=ext_moved, capture=cap)
        check("移动窗口用当前矩形", moved_calls == [(1500, 200, 800, 600)],
              str(moved_calls))
    finally:
        pc.get_window_origin = lambda hwnd: ([100, 200, 800, 600], False)

    # OCR-only 坐标失效：窗口几何变化必须拒绝
    doc_o2 = ({"target": {"kind": "hwnd", "hwnd": "0x1A0B2C"},
               "origin": [100, 200, 800, 600],
               "frame_rect": [100, 200, 800, 600],
               "elements": [rec_o]}, [rec_o])
    orig_go = pc.get_window_origin
    pc.get_window_origin = lambda hwnd: ([140, 200, 800, 600], False)
    try:
        try:
            action.run_act(_act_args("1", "click"), backend=action.FakeBackend(),
                           from_doc=doc_o2, extract=ext_o, capture=cap)
            check("OCR 几何失效拒绝", False)
        except ct.GuiError as e:
            check("OCR 几何失效拒绝", e.code == "E_ELEMENT_GONE"
                  and e.extra.get("expected") == [100, 200, 800, 600]
                  and e.extra.get("actual") == [140, 200, 800, 600], str(e.extra))
    finally:
        pc.get_window_origin = orig_go

    # 局部重定位未命中 -> 全窗回退
    ext_calls = []

    def ext_two(rect, **kw):
        ext_calls.append(rect)
        return ([], {}) if len(ext_calls) == 1 else ([dict(rec, _ctrl=ctrl)], {})

    doc = action.run_act(_act_args("1", "invoke"), backend=action.FakeBackend(),
                         from_doc=_doc_with(rec), extract=ext_two, capture=cap)
    check("局部未命中回退全窗", len(ext_calls) == 2 and doc["id"] == 1,
          str(ext_calls))

    # 动作前取证失败不应阻止动作
    cap_n = {"i": 0}

    def flaky_capture(target, timeout):
        cap_n["i"] += 1
        if cap_n["i"] == 1:
            raise RuntimeError("capture down")
        return _frame()

    bk_f = action.FakeBackend()
    doc = action.run_act(_act_args("1", "invoke"), backend=bk_f,
                         from_doc=_doc_with(rec), extract=ext, capture=flaky_capture)
    check("取证失败仍执行", bk_f.calls == [("uia_invoke", "保存")]
          and doc["frame"] is None, str(doc))

    # 元素消失
    rec_g = _record(1, "保存", aid="b1")
    try:
        action.run_act(_act_args("1", "click"), backend=action.FakeBackend(),
                       from_doc=_doc_with(rec_g),
                       extract=lambda *a, **k: ([], {}), capture=cap)
        check("元素消失返回错误", False)
    except ct.GuiError as e:
        check("元素消失返回错误", e.code == "E_ELEMENT_GONE"
              and "nearest" in e.extra)

    # 元素 id 不存在
    try:
        action.run_act(_act_args("9", "invoke"), backend=action.FakeBackend(),
                       from_doc=_doc_with(rec), extract=ext, capture=cap)
        check("元素不存在返回错误", False)
    except ct.GuiError as e:
        check("元素不存在返回错误", e.code == "E_ELEMENT_NOT_FOUND"
              and e.extra.get("ids") == [1])

    # 参数错误
    for nm, args in [
        ("未知动作", _act_args("1", "scroll")),
        ("set 缺值", _act_args("1", "set")),
        ("ref 缺失", _act_args(None, "click")),
    ]:
        try:
            action.run_act(args, backend=action.FakeBackend(),
                           from_doc=_doc_with(rec), extract=ext, capture=cap)
            check(nm, False)
        except ct.GuiError as e:
            check(nm, e.code == "E_INVALID_ARG", str(e.msg))


def t_action_safety():
    print("== 输入保护 / 后台路线 / 清理 ==")
    cap = lambda target, timeout: _frame()  # noqa: E731
    rec = _record(1, "画布", patterns=(), aid="c1")
    ctrl = FakeCtrl("画布", x=300, y=400, aid="c1", patterns=())
    ext = lambda *a, **k: ([dict(rec, _ctrl=ctrl)], {})  # noqa: E731
    hwnd = pc.parse_hwnd("0x1A0B2C")

    # auto 对指针类动作优先使用后台窗口消息，不要求前台，也不触发输入静默等待。
    original_guard = action.wait_for_user_idle
    def must_not_wait(*a, **k):
        raise AssertionError("后台输入不应等待系统输入空隙")
    try:
        action.wait_for_user_idle = must_not_wait
        bk_bg = action.FakeBackend()
        doc = action.run_act(_act_args("1", "click", input="auto"), backend=bk_bg,
                             from_doc=_doc_with(rec), extract=ext, capture=cap)
        check("auto click 走后台", bk_bg.calls == [
            ("send_background_click", hwnd, 320, 410, "left", False)], str(bk_bg.calls))
        check("返回后台路线", doc["input"] == "background" and "waitedMs" not in doc,
              str(doc))

        for op, val, expected in [
            ("rightclick", None, ("send_background_click", hwnd, 320, 410, "right", False)),
            ("doubleclick", None, ("send_background_click", hwnd, 320, 410, "left", True)),
            ("drag", "500,600", ("send_background_drag", hwnd, 320, 410, 500, 600)),
        ]:
            bk_x = action.FakeBackend()
            action.run_act(_act_args("1", op, val, input="auto"), backend=bk_x,
                           from_doc=_doc_with(rec), extract=ext, capture=cap)
            check("后台 " + op, bk_x.calls == [expected], str(bk_x.calls))
    finally:
        action.wait_for_user_idle = original_guard

    # system 路线会等桌面安静，并在结果中给出 waitedMs。
    action.wait_for_user_idle = lambda q, m: 37
    try:
        bk_guard = action.FakeBackend()
        doc = action.run_act(_act_args("1", "click", input="system", quiet_ms=500,
                                       max_wait_ms=1000), backend=bk_guard,
                             from_doc=_doc_with(rec), extract=ext, capture=cap)
        check("system click 等待用户", doc["waitedMs"] == 37 and doc["input"] == "system",
              str(doc))
        check("system click 仍使用 SendInput", bk_guard.calls ==
              [("send_click", 320, 410, "left")], str(bk_guard.calls))
    finally:
        action.wait_for_user_idle = original_guard

    # 用户仍活跃：不发送任何输入。
    def refuse(q, m):
        raise ct.GuiError("E_USER_ACTIVE", "busy")
    action.wait_for_user_idle = refuse
    try:
        bk_busy = action.FakeBackend()
        try:
            action.run_act(_act_args("1", "click", input="system", quiet_ms=500),
                           backend=bk_busy, from_doc=_doc_with(rec), extract=ext, capture=cap)
            check("USER_ACTIVE 拒绝输入", False)
        except ct.GuiError as e:
            check("USER_ACTIVE 拒绝输入", e.code == "E_USER_ACTIVE"
                  and bk_busy.calls == [], str(bk_busy.calls))
    finally:
        action.wait_for_user_idle = original_guard

    # 输入空隙纯逻辑：提供注入点，离线验证等待/超时。
    clock = {"t": 0.0}
    ids = iter([200, 600])
    def fake_now(): return clock["t"]
    def fake_sleep(s): clock["t"] += s
    g = action.wait_for_user_idle(500, 1000, idle_source=lambda: next(ids),
                                  now=fake_now, sleep=fake_sleep)
    check("等待用户静默", g == 25, str(g))
    clock2 = {"t": 0.0}
    try:
        action.wait_for_user_idle(500, 100, idle_source=lambda: 100,
                                  now=lambda: clock2["t"],
                                  sleep=lambda s: clock2.__setitem__("t", clock2["t"] + s))
        check("输入空隙超时", False)
    except ct.GuiError as e:
        check("输入空隙超时", e.code == "E_USER_ACTIVE" and e.extra.get("quietMs") == 500,
              str(e.extra))

    # 显式 background 不支持 wheel/type：报参数错误，不自动换路线。
    try:
        action.run_act(_act_args("1", "wheel", "3", input="background"),
                       backend=action.FakeBackend(), from_doc=_doc_with(rec),
                       extract=ext, capture=cap)
        check("background 不支持 wheel", False)
    except ct.GuiError as e:
        check("background 不支持 wheel", e.code == "E_INVALID_ARG")

    # 动作中抛异常也必须 release_held。
    class CrashBackend(action.FakeBackend):
        def send_drag(self, x0, y0, x1, y1):
            self.calls.append(("send_drag", x0, y0, x1, y1))
            self.held.append("left")
            raise RuntimeError("boom after press")

    bk_crash = CrashBackend()
    try:
        action.run_act(_act_args("1", "drag", "500,600"), backend=bk_crash,
                       from_doc=_doc_with(rec), extract=ext, capture=cap)
        check("异常仍清理", False)
    except RuntimeError:
        check("异常仍清理", bk_crash.calls[-1] == ("release_held",)
              and bk_crash.held == [], str(bk_crash.calls))

    # WindowsBackend 内部：按下后的下一次发送异常，finally 仍发 LEFTUP。
    wb = object.__new__(action.WindowsBackend)
    wb._held_buttons, wb._held_keys = set(), set()
    wb._abs_move_input = lambda x, y: "MOVE"
    events, sent = [], []
    def fake_send(arr):
        val = arr[0]
        events.append(val if isinstance(val, str) else val.mi.dwFlags)
        sent.append(1)
        if len(sent) == 3:
            raise RuntimeError("boom")
    wb._send = fake_send
    try:
        wb.send_drag(10, 20, 30, 40, steps=1)
        check("WindowsBackend finally 释放", False)
    except RuntimeError:
        check("WindowsBackend finally 释放",
              action._MOUSEEVENTF_LEFTUP in events and events[-1] == action._MOUSEEVENTF_LEFTUP
              and not wb._held_buttons, str(events))


# ---------------------------- wait ----------------------------

def t_wait():
    print("== wait ==")
    original, original_cap = pc.observe, pc.load_capture
    original_save = gui.save_last
    pc.load_capture = lambda: None
    gui.save_last = lambda st, session=None: None
    recs_a = [_record(1, "加载中")]
    recs_b = [_record(1, "完成")]

    def mk(state, recs):
        return {"state": state * 40, "records": recs,
                "target": {"kind": "hwnd", "hwnd": "0x1"},
                "origin": (0, 0, 800, 600),
                "frame_screen_rect": (0, 0, 800, 600)}

    try:
        counts = {"auto": 0, "off": 0}

        def change_observe(target, region=None, ocr_mode="auto",
                           timeout=10.0, shot=None):
            counts[ocr_mode] += 1
            if ocr_mode == "off":
                return mk("a", recs_a) if counts["off"] == 1 else mk("b", recs_b)
            return mk("a", recs_a) if counts["auto"] == 1 else mk("b", recs_b)

        pc.observe = change_observe
        args = types.SimpleNamespace(mode="change", target="hwnd:0x1",
                                     region=None, no_ocr=False, timeout=0.5,
                                     interval=0.01, stable_for=0,
                                     json=None)
        doc, st = gui.cmd_wait(args, None)
        check("wait change 成功", doc["ok"] and doc["reason"] == "changed", str(doc))
        check("wait change delta", len(doc["delta"]["changed"]) == 1, str(doc["delta"]))
        check("wait 更新 state", st["state"].startswith("b"))
        check("wait 只在变化时 OCR", counts["auto"] == 2, str(counts))

        def stable_observe(target, region=None, ocr_mode="auto",
                           timeout=10.0, shot=None):
            counts[ocr_mode] += 1
            return mk("c", recs_a)

        pc.observe = stable_observe
        counts["auto"] = counts["off"] = 0
        args.mode = "stable"
        args.stable_for = 0.03
        doc, _st = gui.cmd_wait(args, None)
        check("wait stable 成功", doc["ok"] and doc["reason"] == "stable", str(doc))
        check("wait stable 无需重复 OCR", counts["auto"] == 1, str(counts))

        counts["auto"] = counts["off"] = 0
        args.mode = "change"
        args.timeout = 0.05
        doc, _st = gui.cmd_wait(args, None)
        check("wait 超时", doc["ok"] is False and doc["reason"] == "timeout", str(doc))
        check("wait 超时仅基线 OCR", counts["auto"] == 1, str(counts))
    finally:
        pc.observe, pc.load_capture = original, original_cap
        gui.save_last = original_save


# ---------------------------- 契约 ----------------------------

def t_contract():
    print("== 契约 ==")
    recs = [_record(1, "保存", aid="b1")]
    st = {"records": recs, "state": "a" * 40, "target": {"kind": "hwnd", "hwnd": "0x1"},
          "fw": 800, "fh": 600, "origin": (0, 0, 800, 600),
          "frame_screen_rect": (0, 0, 800, 600),
          "stats": {"uia": 1}, "uia_info": {"truncated": False}}
    check("look compact schema", ct.validate(pc.compact_doc(st), "look_result") == [])
    check("look full schema", ct.validate(pc.full_doc(st), "look_result") == [])
    act_doc = {"ok": True, "op": "invoke", "via": "uia", "id": 1,
               "changed": False, "frame": False,
               "after": {"label": "保存", "enabled": True, "toggle": None,
                         "value": None, "expand": None}, "settle": 0.2}
    check("act schema", ct.validate(act_doc, "act_result") == [])
    st_w = dict(st)
    st_w["warnings"] = ["UIA 提取失败: boom"]
    cw = pc.compact_doc(st_w)
    check("warnings 透传", cw.get("warnings") == ["UIA 提取失败: boom"]
          and ct.validate(cw, "look_result") == [], str(cw))
    fw = pc.full_doc(st_w)
    check("full warnings 透传", fw.get("warnings") == ["UIA 提取失败: boom"])
    wait_doc = {"ok": True, "reason": "changed", "elapsed": 1.0,
                "polls": 2, "state": "a" * 16}
    check("wait schema", ct.validate(wait_doc, "wait_result") == [])
    flow_doc = {"ok": True, "steps": 2, "elapsedMs": 12,
                "results": [{"step": 1, "result": {"ok": True, "rows": []}}]}
    check("flow schema", ct.validate(flow_doc, "flow_result") == [],
          str(ct.validate(flow_doc, "flow_result")))
    status_doc = gui.status_doc()
    check("status schema", ct.validate(status_doc, "status_result") == [],
          str(ct.validate(status_doc, "status_result")))
    err = ct.GuiError("E_PATTERN_UNAVAILABLE", "no Invoke",
                      available=["Toggle"], nearest=[{"id": 2}]).doc()
    check("error schema", ct.validate(err, "error") == [])
    err2 = ct.GuiError("E_ELEMENT_GONE", "moved",
                       expected=[100, 200, 800, 600],
                       actual=[140, 200, 800, 600]).doc()
    check("error 几何字段", ct.validate(err2, "error") == [], str(err2))
    bad = pc.compact_doc(st)
    bad["unknown"] = 1
    check("schema 抓未知字段", ct.validate(bad, "look_result"))
    check("schema 抓缺 ok", ct.validate({"v": 1}, "look_result"))
    check("unknown schema", ct.validate({}, "nope"))
    check("schema 共 6 份", set(ct.SCHEMAS) ==
          {"look_result", "act_result", "wait_result", "flow_result",
           "status_result", "error"})


# ---------------------------- CLI / serve ----------------------------

def t_parser():
    print("== CLI 解析 ==")
    a = gui.parse_argv(["look", "--target", "hwnd:0x1", "--region",
                        "0,0,100,50", "--full"])
    check("look 参数", a.cmd == "look" and a.target == "hwnd:0x1"
          and a.region == (0, 0, 100, 50) and a.full)
    a = gui.parse_argv(["look", "--label-max", "32", "--drop-short-ocr"])
    check("lean 参数", a.label_max == 32 and a.drop_short_ocr == 2)
    a = gui.parse_argv(["act", "5", "invoke", "--from", "f.json"])
    check("act 参数", a.ref == "5" and a.op == "invoke"
          and a.from_json == "f.json")
    a = gui.parse_argv(["act", "5", "drag", "800,500"])
    check("drag 参数", a.op == "drag" and a.value == "800,500")
    a = gui.parse_argv(["act", "5", "click", "--input", "auto",
                        "--quiet-ms", "250", "--max-wait-ms", "700",
                        "--snapshot", "deadbeef"])
    check("act 新参数", a.input == "auto" and a.quiet_ms == 250
          and a.max_wait_ms == 700 and a.snapshot == "deadbeef")
    a = gui.parse_argv(["flow", "[]"])
    check("flow 参数", a.cmd == "flow" and a.plan == "[]")
    a = gui.parse_argv(["status"])
    check("status 参数", a.cmd == "status")
    a = gui.parse_argv(["look", "--box", "0,0,100,50"])
    check("box 参数", a.box == (0, 0, 100, 50))
    a = gui.parse_argv(["wait", "change", "--target", "hwnd:0x1"])
    check("wait 参数", a.mode == "change")
    try:
        gui.parse_argv(["observe", "--target", "hwnd:0x1"])
        check("旧命令被拒", False)
    except ct.GuiError as e:
        check("旧命令被拒", e.code == "E_INVALID_ARG")
    try:
        gui.parse_argv(["look", "--region", "bad"])
        check("坏 region 被拒", False)
    except ct.GuiError as e:
        check("坏 region 被拒", e.code == "E_INVALID_ARG")
    choices = gui.build_parser()._subparsers._group_actions[0].choices
    check("命令面=6", set(choices) == {"look", "act", "wait", "flow", "status", "serve"},
          str(choices))


def t_targets_parse():
    print("== target 解析 ==")
    check("hwnd 解析", pc.parse_target("hwnd:0x1A0B2C") ==
          {"kind": "hwnd", "hwnd": "0x1A0B2C"})
    check("monitor 解析", pc.parse_target("monitor:2") ==
          {"kind": "monitor", "index": 2})
    check("title 解析", pc.parse_target("title:记事本") ==
          {"kind": "title", "title": "记事本"})
    check("dict 透传", pc.parse_target({"kind": "monitor", "index": 1})["index"] == 1)
    try:
        pc.parse_target("0x123")
        check("裸坐标被拒", False)
    except ct.GuiError as e:
        check("裸坐标被拒", e.code == "E_INVALID_ARG")
    check("rect 解析", pc.parse_rect("0,0,100,50") == (0, 0, 100, 50))
    check("xy 解析", pc.parse_xy("-5,10") == (-5, 10))


def t_daemon():
    print("== serve 分发 ==")
    original_load = gui.load_last
    gui.load_last = lambda session=None: None
    try:
        d = gui.Daemon(runner=lambda argv: {"ok": True, "argv": argv})
        r = d.handle({"id": 7, "argv": ["look", "--target", "hwnd:0x1"]})
        check("serve envelope", r["id"] == 7 and r["ok"] and
              r["result"]["argv"][0] == "look", str(r))
        r = d.handle({"id": 8})
        check("serve 缺 argv", r["id"] == 8 and r["ok"] is False
              and r["error"]["code"] == "E_INVALID_ARG")
        r = d.handle("bad")
        check("serve 非对象", r["ok"] is False and r["error"]["code"] == "E_INVALID_ARG")
        r = d.handle({"id": 9, "argv": [1, 2]})
        check("serve argv 类型", r["ok"] is False)

        d2 = gui.Daemon()
        r = d2.handle({"id": 1, "argv": ["ping"]})
        check("ping", r["ok"] and r["result"]["pong"]
              and r["result"]["version"] == ct.VERSION)
        r = d2.handle({"id": 2, "argv": ["state"]})
        check("state 空缓存", r["ok"] and r["result"]["last"] is None)
        r = d2.handle({"id": 3, "argv": ["serve"]})
        check("serve 拒绝递归", r["ok"] is False
              and r["error"]["code"] == "E_INVALID_ARG", str(r))
        r = d2.handle({"id": 4, "argv": ["shutdown"]})
        check("shutdown", r["ok"] and r["result"]["bye"] and d2.stop is True)
    finally:
        gui.load_last = original_load


def t_flow_snapshot_session():
    print("== flow / snapshot / session ==")
    calls = []

    def fake_run(argv):
        calls.append(argv)
        if argv[0] == "look":
            return {"ok": True, "state": "abc123", "count": 3}
        if argv[0] == "act":
            return {"ok": True, "changed": True, "input": "background"}
        if argv[0] == "wait":
            return {"ok": True, "reason": "changed", "elapsed": 0.1}
        raise ct.GuiError("E_INVALID_ARG", "unexpected")

    d = gui.Daemon()
    d._run = fake_run
    plan = {"steps": [
        {"argv": ["look", "--no-ocr"], "show": ["state", "count"]},
        {"argv": ["act", "5", "click", "--input", "auto"]},
        {"argv": ["wait", "change", "--timeout", "2"], "show": ["reason"]},
    ]}
    doc = d.run_flow(json.dumps(plan))
    check("flow 三步", doc["ok"] and doc["steps"] == 3 and len(calls) == 3, str(doc))
    check("flow 只投影选中字段", doc["results"] == [
        {"step": 0, "result": {"state": "abc123", "count": 3}},
        {"step": 2, "result": {"reason": "changed"}},
    ], str(doc["results"]))
    d_last = gui.Daemon()
    d_last._run = fake_run
    last_doc = d_last.run_flow(json.dumps([["look", "--no-ocr"]]))
    check("flow 默认末步完整", last_doc["results"] == [
        {"step": 0, "result": {"ok": True, "state": "abc123", "count": 3}}],
        str(last_doc))
    check("flow schema", ct.validate(doc, "flow_result") == [], str(ct.validate(doc, "flow_result")))

    def failing_run(argv):
        if argv[0] == "act":
            raise ct.GuiError("E_EXEC_FAILED", "boom")
        return {"ok": True}

    d2 = gui.Daemon()
    d2._run = failing_run
    try:
        d2.run_flow(json.dumps([["look"], ["act", "1", "click"]]))
        check("flow 错误带 step", False)
    except ct.GuiError as e:
        check("flow 错误带 step", e.code == "E_EXEC_FAILED" and e.extra.get("step") == 1,
              str(e.extra))
    for bad in ("not json", "[]", '[{"argv":["look"],"show":3}]'):
        try:
            gui.parse_flow_plan(bad)
            check("flow plan 校验", False)
        except ct.GuiError as e:
            check("flow plan 校验", e.code == "E_INVALID_ARG")
    check("flow 拒绝嵌套 serve", ct.validate({"ok": False, "error": {
        "code": "E_INVALID_ARG", "msg": "x", "step": 0}}, "error") == [])

    # snapshot：值来自更早的 state 时在动作前拒绝。
    original_run = action.run_act
    seen = {}

    def fake_act(args, from_doc=None, target=None, **kw):
        seen["from_doc"] = from_doc
        return {"ok": True, "op": "invoke", "via": "uia"}

    action.run_act = fake_act
    tmpdir = tempfile.mkdtemp(prefix="so-snap-")
    try:
        state = "abcd" * 10
        rec = _record(1, "保存", aid="b1")
        last = {"st": {"state": state, "records": [rec],
                       "target": {"kind": "hwnd", "hwnd": "0x1"},
                       "origin": (0, 0, 800, 600),
                       "frame_screen_rect": (0, 0, 800, 600)}, "stale": False}
        args = _act_args("1", "invoke")
        args.target, args.json, args.session = None, None, None
        args.snapshot = "0000deadbeef"
        try:
            gui.cmd_act(args, dict(last))
            check("snapshot 陈旧拒绝", False)
        except ct.GuiError as e:
            check("snapshot 陈旧拒绝", e.code == "E_STALE_SNAPSHOT"
                  and e.extra.get("currentState", "").startswith("abcd")
                  and ct.validate(e.doc(), "error") == [], str(e.doc()))
        args.snapshot = state[:16]
        working = dict(last)
        doc, _none = gui.cmd_act(args, working)
        check("snapshot 匹配放行", doc["ok"] and seen.get("from_doc") is not None)
        try:
            gui.cmd_act(args, working)
            check("act 后旧快照失效", False)
        except ct.GuiError as e:
            check("act 后旧快照失效", e.code == "E_STALE_SNAPSHOT", str(e.doc()))

        fp = os.path.join(tmpdir, "old.json")
        pc.save_json({"ok": True, "state": "oldstate", "elements": []}, fp)
        args2 = _act_args("1", "invoke", from_json=fp)
        args2.target, args2.json, args2.session = None, None, None
        args2.snapshot = None
        try:
            gui.cmd_act(args2, dict(last))
            check("--from 旧快照拒绝", False)
        except ct.GuiError as e:
            check("--from 旧快照拒绝", e.code == "E_STALE_SNAPSHOT", str(e.doc()))
    finally:
        action.run_act = original_run
        shutil.rmtree(tmpdir, ignore_errors=True)

    # session 隔离的 last/info 路径，及转发的调用方选项清理。
    tmpdir = tempfile.mkdtemp(prefix="so-state-")
    old_dir = os.environ.get("OBSERVE_ACT_VERIFY_STATE_DIR")
    old_last = os.environ.pop("OBSERVE_ACT_VERIFY_LAST", None)
    os.environ["OBSERVE_ACT_VERIFY_STATE_DIR"] = tmpdir
    try:
        p1, p2 = gui.last_cache_path("alpha"), gui.last_cache_path("beta")
        check("session last 隔离", p1 != p2 and p1.parent == Path(tmpdir), str((p1, p2)))
        check("session daemon info", gui.daemon_info_path("alpha") !=
              gui.daemon_info_path("beta"))
        check("forward 去控制参数", gui._forward_argv(
            ["look", "--session", "x", "--no-ocr", "--direct"]) == ["look", "--no-ocr"])
    finally:
        os.environ.pop("OBSERVE_ACT_VERIFY_STATE_DIR", None)
        if old_dir is not None:
            os.environ["OBSERVE_ACT_VERIFY_STATE_DIR"] = old_dir
        if old_last is not None:
            os.environ["OBSERVE_ACT_VERIFY_LAST"] = old_last
        shutil.rmtree(tmpdir, ignore_errors=True)


def t_last_cache():
    print("== 磁盘 last ==")
    tmpdir = tempfile.mkdtemp(prefix="so-last-")
    path = os.path.join(tmpdir, "last.json")
    old_env = os.environ.get("OBSERVE_ACT_VERIFY_LAST")
    os.environ["OBSERVE_ACT_VERIFY_LAST"] = path
    old_run = action.run_act
    try:
        rec = _record(1, "保存", aid="b1")
        st = {"records": [rec], "state": "a" * 40,
              "target": {"kind": "hwnd", "hwnd": "0x1"},
              "origin": (10, 20, 800, 600),
              "frame_screen_rect": (10, 20, 800, 600)}
        gui.save_last(st)
        last = gui.load_last()
        check("last 读取", last is not None
              and last["st"]["records"][0]["id"] == 1, str(last))
        check("last target", last["target"]["hwnd"] == "0x1")
        check("last origin", list(last["st"]["origin"]) == [10, 20, 800, 600])
        check("last 原子写无 tmp", not any(x.endswith(".tmp")
                                           for x in os.listdir(tmpdir)))
        seen = {}

        def fake_run(args, backend=None, from_doc=None, target=None, **kw):
            seen["doc"] = from_doc
            return {"ok": True}

        action.run_act = fake_run
        gui.cmd_act(types.SimpleNamespace(from_json=None, target=None,
                                          json=None), None)
        check("act 复用磁盘 last", seen["doc"][1][0]["id"] == 1, str(seen))
    finally:
        action.run_act = old_run
        if old_env is None:
            os.environ.pop("OBSERVE_ACT_VERIFY_LAST", None)
        else:
            os.environ["OBSERVE_ACT_VERIFY_LAST"] = old_env
        shutil.rmtree(tmpdir, ignore_errors=True)


def main():
    original_origin = pc.get_window_origin
    pc.get_window_origin = lambda hwnd: ([100, 200, 800, 600], False)
    try:
        for fn in (t_geometry, t_fuse, t_compact, t_look_modes, t_diff,
                   t_relocate, t_act, t_action_safety, t_wait, t_contract, t_parser,
                   t_targets_parse, t_daemon, t_flow_snapshot_session, t_last_cache):
            fn()
    finally:
        pc.get_window_origin = original_origin
    print(f"\n全部通过：{PASS} 项断言")


if __name__ == "__main__":
    main()
