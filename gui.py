#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""gui.py - Windows GUI 观察与操作（v1.1）

look   观察：全量、区域、邻域、放大、差异对比与窗口列表
act    执行单个原语并回传证据
wait   等待状态变化或稳定
flow   在同一轮内依次执行多个 look/act/wait
status 能力、锁屏、前台窗口与 daemon 状态
serve  常驻 JSONL 服务（请求 {"id":1,"argv":["look",...]}）
ask    调试客户端

工具仅返回事实、几何信息、安全边界与证据；元素选择、原语选择与失败处理策略见 SKILL.md。
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import importlib.util
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import action
import perception as pc
from contract import VERSION, GuiError, error_doc


def _dumps(obj) -> str:
    """紧凑 JSON：去除分隔空格以减小输出体积。"""
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


# ---------------------------- last 缓存 ----------------------------

DEFAULT_SESSION = "default"
AUTO_DAEMON_IDLE_SECONDS = 600.0
CLIENT_TIMEOUT_SECONDS = 600.0


def session_name(args=None) -> str:
    if args is not None and getattr(args, "session", None):
        return str(args.session)
    return os.environ.get("OBSERVE_ACT_VERIFY_SESSION") or DEFAULT_SESSION


def _session_key(session: str) -> str:
    return hashlib.sha256(str(session).encode("utf-8")).hexdigest()[:16]


def _state_root() -> Path:
    override = os.environ.get("OBSERVE_ACT_VERIFY_STATE_DIR")
    return Path(override) if override else Path(tempfile.gettempdir()) / "observe-act-verify"


def last_cache_path(session=None) -> Path:
    override = os.environ.get("OBSERVE_ACT_VERIFY_LAST")
    if override:
        return Path(override)
    name = "last.json" if not session or session == DEFAULT_SESSION else f"last-{_session_key(session)}.json"
    return _state_root() / name


def daemon_info_path(session) -> Path:
    return _state_root() / f"daemon-{_session_key(session)}.json"


def daemon_log_path(session) -> Path:
    return _state_root() / f"daemon-{_session_key(session)}.log"


def save_last(st, session=None) -> None:
    """原子写最近一次观测；失败不影响主流程。"""
    try:
        p = last_cache_path(session)
        p.parent.mkdir(parents=True, exist_ok=True)
        doc = {"v": 1, "ts": time.time(), "target": st["target"],
               "origin": [int(v) for v in st["origin"]],
               "frame_rect": [int(v) for v in st["frame_screen_rect"]],
               "state": st["state"], "elements": st["records"]}
        tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
        tmp.write_text(_dumps(doc), encoding="utf-8")
        os.replace(tmp, p)
    except Exception:
        pass


def load_last(session=None):
    """读取磁盘 last；与 serve 内存 last 的结构兼容。"""
    try:
        p = last_cache_path(session)
        if not p.exists():
            return None
        doc = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(doc.get("elements"), list):
            return None
        target = pc.parse_target(doc["target"])
        frame_rect = [int(v) for v in (doc.get("frame_rect") or doc["origin"])]
        origin = [int(v) for v in (doc.get("origin") or frame_rect)]
        st = {"target": target, "origin": tuple(origin),
              "frame_screen_rect": tuple(frame_rect),
              "records": doc["elements"], "state": doc.get("state", ""),
              "stats": {}, "uia_info": {"visited": 0, "kept": 0,
                                        "truncated": False, "note": None},
              "fw": frame_rect[2], "fh": frame_rect[3], "offset": (0, 0),
              "warnings": []}
        return {"st": st, "target": target, "stale": False,
                "ts": doc.get("ts")}
    except Exception:
        return None


# ---------------------------- look ----------------------------

def _load_baseline(args, last):
    if not args.vs:
        return None
    if args.vs == "last":
        return last["st"]["records"]
    _doc, els = pc.load_elements_file(args.vs)
    return els


def _zoom_doc(st, args) -> dict:
    if not args.out:
        raise GuiError("E_INVALID_ARG", "zoom 需要 -o/--out 输出路径",
                       hint="look --zoom 5 -o z5.png")
    ref = str(args.zoom)
    element = None
    if ref.startswith("@"):
        x, y = pc.parse_xy(ref[1:])
        w, h = (args.size or (200, 100))
        fx = int(x) - int(st["origin"][0]) - int(st["offset"][0])
        fy = int(y) - int(st["origin"][1]) - int(st["offset"][1])
        rect = [fx - int(w) // 2, fy - int(h) // 2, int(w), int(h)]
    else:
        try:
            rid = int(ref)
        except ValueError:
            raise GuiError("E_INVALID_ARG", f"无效 zoom 引用: {ref!r}",
                           hint="元素 id 或 @x,y")
        element = next((e for e in st["records"] if e.get("id") == rid), None)
        if element is None:
            raise GuiError("E_ELEMENT_NOT_FOUND", f"元素表中无 id={rid}",
                           ids=[e.get("id") for e in st["records"]][:20])
        rect = element["rect_frame"]
    img, region, scale, note = pc.crop_scale(
        st["frame"], rect, pad=args.pad, scale=args.scale,
        max_edge=args.max_edge)
    n = pc.save_png(img, args.out)
    zoom = {"image": str(args.out), "region": list(region),
            "scale": round(scale, 3),
            "size": [img.shape[1], img.shape[0]], "bytes": n}
    if element is not None:
        zoom["id"] = element["id"]
    if note:
        zoom["note"] = note
    return zoom


def cmd_look(args, last):
    shot = pc.load_capture()
    if last is None:
        last = load_last(session_name(args))
    if args.targets:
        if any([args.target, args.region, args.vs, args.near, args.box, args.zoom]):
            raise GuiError("E_INVALID_ARG", "--targets 不能与其他查询组合")
        doc = pc.list_targets(shot)
        if args.json:
            pc.save_json(doc, args.json)
        return doc, None

    if args.near and args.box:
        raise GuiError("E_INVALID_ARG", "--near 与 --box 不能同时使用")
    if (args.near or args.box) and args.zoom:
        raise GuiError("E_INVALID_ARG", "--near/--box 与 --zoom 不能同时使用")
    if args.vs and (args.near or args.box or args.zoom):
        raise GuiError("E_INVALID_ARG", "--vs 不能与 --near/--box/--zoom 同时使用")
    if args.vs == "last" and last is None:
        raise GuiError("E_INVALID_ARG", "--vs last 还没有上一次观测",
                       hint="请先执行 look，或改用 --vs 文件路径；serve 内会自动保留")

    target = args.target or (last["target"] if last else None)
    ocr_mode = "off" if args.no_ocr else "auto"
    observe_kw = dict(region=args.region, ocr_mode=ocr_mode,
                      timeout=args.timeout, shot=shot)

    # 邻域与放大：优先复用 last（内存模式无需捕获；磁盘 last 无帧时重新捕获）
    if args.near or args.box or args.zoom:
        reusable = (last is not None and not args.target
                    and not last.get("stale"))
        if args.zoom and reusable and not last["st"].get("frame"):
            reusable = False
        if reusable:
            st = last["st"]
        else:
            if not target:
                raise GuiError("E_INVALID_ARG", "需要指定 --target 或先执行 look",
                               hint="look --target hwnd:0x1A0B2C --near 140,215 "
                                    "或 --box x,y,w,h")
            st = pc.observe(target, **observe_kw)
            save_last(st, session_name(args))
        if args.near or args.box:
            if args.box:
                near = pc.near_elements(st["records"], box=args.box, k=args.k)
            else:
                near = pc.near_elements(st["records"], args.near[0],
                                        args.near[1], args.k)
            doc = {"ok": True, "v": 1, "state": st["state"][:16],
                   "target": pc.target_label(st["target"]), "near": near}
        else:
            zoom = _zoom_doc(st, args)
            image = zoom.pop("image")
            doc = {"ok": True, "v": 1, "state": st["state"][:16],
                   "target": pc.target_label(st["target"]),
                   "image": image, "zoom": zoom}
        if args.json:
            extra = ({"near": doc["near"]} if "near" in doc else
                     {"image": doc["image"], "zoom": doc["zoom"]})
            pc.save_json(pc.full_doc(st, extra=extra), args.json)
        return doc, st

    # 全量观察（可带 baseline / 标注图）
    if not target:
        raise GuiError("E_INVALID_ARG", "需要 --target",
                       hint="可执行 look --target hwnd:0x1A0B2C，或先执行 look --targets 查看窗口")
    st = pc.observe(target, **observe_kw)
    save_last(st, session_name(args))
    extra = {}
    if args.image:
        img = pc.annotate(st["frame"], st["merged"])
        pc.save_png(img, args.image)
        extra["image"] = str(args.image)
    if args.vs:
        base = _load_baseline(args, last)
        delta = pc.delta_view(base, st["records"],
                              label_max=args.label_max,
                              drop_short=args.drop_short_ocr)
        if args.full:
            doc = pc.full_doc(st, limit=args.limit, offset=args.offset,
                              extra={**extra, "delta": delta})
        else:
            doc = {"ok": True, "v": 1, "state": st["state"][:16],
                   "target": pc.target_label(st["target"]),
                   "frame": [st["fw"], st["fh"]],
                   "count": len(st["records"]), "delta": delta}
            if extra:
                doc.update(extra)
    elif args.full:
        doc = pc.full_doc(st, limit=args.limit, offset=args.offset, extra=extra)
    else:
        doc = pc.compact_doc(st, limit=args.limit, offset=args.offset,
                             extra=extra, label_max=args.label_max,
                             drop_short=args.drop_short_ocr)
    if args.json:
        pc.save_json(pc.full_doc(st, extra=extra), args.json)
    return doc, st


# ---------------------------- act ----------------------------

def cmd_act(args, last):
    if last is None:
        last = load_last(session_name(args))
    from_doc = None
    if args.from_json:
        from_doc = pc.load_elements_file(args.from_json)
    elif last is not None:
        st = last["st"]
        from_doc = ({"target": st["target"],
                     "origin": [int(v) for v in st["origin"]],
                     "frame_rect": [int(v) for v in st["frame_screen_rect"]],
                     "elements": st["records"]}, st["records"])
    current_state = str(last["st"].get("state", "")) if last is not None else ""
    last_stale = bool(last.get("stale")) if last is not None else False
    requested_snapshot = getattr(args, "snapshot", None)
    if requested_snapshot is not None:
        if last_stale or not current_state.startswith(str(requested_snapshot)):
            raise GuiError("E_STALE_SNAPSHOT",
                           "快照过期或与当前观察不一致；元素引用已不可用",
                           hint="重新 look 获取新 state；旧元素 id 已失效",
                           requestedSnapshot=str(requested_snapshot), currentState=current_state[:16])
    elif args.from_json and from_doc is not None and current_state:
        file_state = str(from_doc[0].get("state", ""))
        if last_stale or (file_state and not current_state.startswith(file_state)):
            raise GuiError("E_STALE_SNAPSHOT",
                           "--from 元素表已过期或与当前快照不一致",
                           hint="重新 look --json 后重试；旧表已失效",
                           requestedSnapshot=file_state[:16], currentState=current_state[:16])
    target = pc.parse_target(args.target) if args.target else None
    doc = action.run_act(args, from_doc=from_doc, target=target)
    if last is not None:
        last["stale"] = True
    if args.json:
        pc.save_json(doc, args.json)
    return doc, None


# ---------------------------- wait ----------------------------

def cmd_wait(args, last):
    if last is None:
        last = load_last(session_name(args))
    target = args.target or (last["target"] if last else None)
    if not target:
        raise GuiError("E_INVALID_ARG", "wait 需要指定 --target 或先执行 look",
                       hint="wait change --target hwnd:0x1A0B2C")
    full_mode = "off" if args.no_ocr else "auto"
    shot = pc.load_capture()

    def perceive(mode=None):
        return pc.observe(target, region=args.region,
                          ocr_mode=(mode or full_mode),
                          timeout=min(10.0, max(1.0, float(args.timeout))),
                          shot=shot)

    # 完整基线供 delta 使用；快检基线不跑 OCR
    base = perceive()
    base_records = base["records"]
    base_hash = base["state"]
    fast_base = base if args.no_ocr else perceive("off")
    fast_hash = fast_base["state"]
    t0 = time.monotonic()
    deadline = t0 + float(args.timeout)
    interval = max(0.05, float(args.interval))
    stable_for = max(0.0, float(args.stable_for))
    polls, errors = 1, 0
    st = base
    last_change = t0
    changed_any = False
    if args.mode == "stable" and stable_for <= 0:
        save_last(base, session_name(args))
        doc = {"ok": True, "reason": "stable", "elapsed": 0.0,
               "polls": 1, "state": base_hash[:16]}
        if args.json:
            pc.save_json(doc, args.json)
        return doc, st
    while True:
        now = time.monotonic()
        if now >= deadline:
            break
        time.sleep(min(interval, max(0.0, deadline - now)))
        try:
            fast = perceive("off")
        except Exception:
            if polls == 1:
                raise
            errors += 1
            continue
        polls += 1
        h = fast["state"]
        if h != fast_hash:
            fast_hash = h
            changed_any = True
            last_change = time.monotonic()
            if args.mode == "change":
                full = None
                if not args.no_ocr:
                    try:
                        full = perceive()
                    except Exception:
                        errors += 1
                if full is not None and full["state"] == base_hash:
                    continue  # 瞬态变化，已恢复
                final = full if full is not None else fast
                if full is not None or args.no_ocr:
                    save_last(final, session_name(args))
                doc = {"ok": True, "reason": "changed",
                       "elapsed": round(time.monotonic() - t0, 2),
                       "polls": polls, "errors": errors,
                       "state": final["state"][:16]}
                if full is not None or args.no_ocr:
                    doc["delta"] = pc.delta_view(base_records, final["records"])
                if args.json:
                    pc.save_json(doc, args.json)
                return doc, final
        if args.mode == "stable" and (time.monotonic() - last_change) >= stable_for:
            final = fast
            final_full = True
            if changed_any and not args.no_ocr:
                try:
                    final = perceive()
                except Exception:
                    errors += 1
                    final = fast
                    final_full = False
            elif not changed_any:
                final = base
            if final_full or args.no_ocr:
                save_last(final, session_name(args))
            doc = {"ok": True, "reason": "stable",
                   "elapsed": round(time.monotonic() - t0, 2),
                   "polls": polls, "errors": errors,
                   "state": final["state"][:16]}
            if args.json:
                pc.save_json(doc, args.json)
            return doc, final
    st, full_final = base, True
    if changed_any:
        if args.no_ocr:
            st = fast if polls > 1 else base
        else:
            try:
                st = perceive()
            except Exception:
                errors += 1
                st = fast if polls > 1 else base
                full_final = False
    if full_final or args.no_ocr:
        save_last(st, session_name(args))
    doc = {"ok": False, "reason": "timeout",
           "elapsed": round(time.monotonic() - t0, 2),
           "polls": polls, "errors": errors, "state": st["state"][:16]}
    if full_final and st["state"] != base_hash:
        doc["delta"] = pc.delta_view(base_records, st["records"])
    if args.json:
        pc.save_json(doc, args.json)
    return doc, st


# ---------------------------- serve ----------------------------

def parse_argv(argv):
    buf = io.StringIO()
    try:
        with contextlib.redirect_stderr(buf):
            return build_parser().parse_args(list(argv))
    except SystemExit:
        lines = [ln.strip() for ln in buf.getvalue().splitlines() if ln.strip()]
        raise GuiError("E_INVALID_ARG",
                       lines[-1] if lines else f"无效参数: {argv}")


def parse_flow_plan(raw):
    """解析 flow 的 JSON：数组或 {"steps":[...]}；步骤为 argv 数组或含 argv/show 的对象。"""
    try:
        plan = json.loads(raw)
    except Exception as e:
        raise GuiError("E_INVALID_ARG", f"flow plan 不是合法 JSON: {e}")
    steps = plan.get("steps") if isinstance(plan, dict) else plan
    if not isinstance(steps, list) or not steps:
        raise GuiError("E_INVALID_ARG", "flow 需要非空 steps 数组",
                       hint='{"steps":[["look","--no-ocr"],["act","5","click"]]}')
    parsed = []
    for i, item in enumerate(steps):
        show = None
        if isinstance(item, list):
            argv = item
        elif isinstance(item, dict):
            argv = item.get("argv")
            show = item.get("show")
        else:
            argv = None
        if not isinstance(argv, list) or not argv or not all(isinstance(x, str) for x in argv):
            raise GuiError("E_INVALID_ARG", f"flow 第 {i} 步需要非空字符串 argv 数组")
        if show is not None and not isinstance(show, bool) and not (
                isinstance(show, list) and all(isinstance(x, str) for x in show)):
            raise GuiError("E_INVALID_ARG", f"flow 第 {i} 步 show 必须是布尔或字段名数组")
        parsed.append({"argv": argv, "show": show})
    return parsed


class Daemon:
    def __init__(self, runner=None, session=None):
        self.last = None
        self.lock = threading.RLock()
        self.stop = False
        self.started = time.time()
        self.last_activity = time.time()
        self.active = 0
        self.session = session or DEFAULT_SESSION
        self.runner = runner or self._run

    def _run(self, argv):
        if not argv:
            raise GuiError("E_INVALID_ARG", "args 需为非空 argv 数组",
                           hint='{"id":1,"argv":["look","--target","hwnd:0x..." ]}')
        head = str(argv[0])
        if self.last is None:
            self.last = load_last(self.session)
        if head == "ping":
            return {"ok": True, "pong": True, "version": VERSION,
                    "uptime": round(time.time() - self.started, 1)}
        if head == "state":
            last = None
            if self.last is not None:
                st = self.last["st"]
                last = {"state": st["state"][:16],
                        "target": pc.target_label(st["target"]),
                        "count": len(st["records"]),
                        "stale": bool(self.last.get("stale"))}
            return {"ok": True, "last": last}
        if head == "shutdown":
            self.stop = True
            return {"ok": True, "bye": True}
        if head == "status":
            return status_doc(daemon=self)
        args = parse_argv(argv)
        # daemon 的状态固定归属其 session，忽略请求中的 --session。
        args.session = self.session
        if args.cmd == "look":
            doc, st = cmd_look(args, self.last)
        elif args.cmd == "act":
            doc, st = cmd_act(args, self.last)
        elif args.cmd == "wait":
            doc, st = cmd_wait(args, self.last)
        elif args.cmd == "flow":
            doc = self.run_flow(args.plan)
            st = None
        else:
            raise GuiError("E_INVALID_ARG",
                           f"serve 只接受 look/act/wait/flow/status，收到 {args.cmd}")
        if st is not None:
            self.last = {"st": st, "target": st["target"], "stale": False}
        return doc

    def run_flow(self, raw):
        """一轮内串行执行多个 look/act/wait，默认只返回最后一步结果。"""
        steps = parse_flow_plan(raw)
        t0 = time.monotonic()
        results = []
        for i, step in enumerate(steps):
            argv, show = step["argv"], step["show"]
            try:
                if argv[0] not in ("look", "act", "wait"):
                    raise GuiError("E_INVALID_ARG", f"flow 步骤只允许 look/act/wait，收到 {argv[0]}")
                doc = self._run(argv)
            except GuiError as e:
                e.extra.setdefault("step", i)
                raise
            if show is None:
                show = i == len(steps) - 1
            if show is False:
                continue
            value = doc
            if isinstance(show, list):
                value = {k: doc[k] for k in show if k in doc}
            results.append({"step": i, "result": value})
        return {"ok": True, "steps": len(steps),
                "elapsedMs": int(round((time.monotonic() - t0) * 1000)),
                "results": results}

    def handle(self, req) -> dict:
        rid = req.get("id") if isinstance(req, dict) else None
        self.active += 1
        self.last_activity = time.time()
        try:
            try:
                if not isinstance(req, dict):
                    raise GuiError("E_INVALID_ARG", "请求需为 JSON 对象")
                argv = req.get("argv")
                if not isinstance(argv, list) or not all(isinstance(x, str) for x in argv):
                    raise GuiError("E_INVALID_ARG", "请求需要 argv 字符串数组",
                                   hint='{"id":1,"argv":["look","--target","hwnd:0x1A0B2C"]}')
                with self.lock:
                    doc = self.runner(argv)
                return {"id": rid, "ok": True, "result": doc}
            except Exception as e:
                return {"id": rid, **error_doc(e)}
        finally:
            self.active -= 1
            self.last_activity = time.time()


def _serve_conn(conn, daemon):
    try:
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except Exception:
        pass
    rf = conn.makefile("r", encoding="utf-8", errors="replace")
    wf = conn.makefile("w", encoding="utf-8")
    try:
        for line in rf:
            line = line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except Exception as e:
                wf.write(_dumps({"id": None, "ok": False, "error": {
                    "code": "E_INVALID_ARG", "msg": f"请求行不是合法 JSON: {e}"}}) + "\n")
                wf.flush()
                continue
            wf.write(_dumps(daemon.handle(req)) + "\n")
            wf.flush()
    finally:
        try:
            rf.close()
            wf.close()
        except Exception:
            pass
        conn.close()


def _serve_loop(srv, daemon, idle_timeout=0.0):
    while True:
        try:
            conn, _addr = srv.accept()
        except socket.timeout:
            if daemon.stop:
                break
            if idle_timeout > 0 and daemon.active == 0 and \
                    time.time() - daemon.last_activity >= idle_timeout:
                break
            continue
        except OSError:
            break
        if daemon.stop:
            conn.close()
            break
        daemon.last_activity = time.time()
        threading.Thread(target=_serve_conn, args=(conn, daemon),
                         daemon=True).start()


def cmd_serve(args):
    session = session_name(args)
    if args.stdio:
        daemon = Daemon(session=session)
        for line in sys.stdin:
            line = line.strip().lstrip("\ufeff").strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except Exception as e:
                print(_dumps({"id": None, "ok": False, "error": {
                    "code": "E_INVALID_ARG", "msg": f"请求行不是合法 JSON: {e}"}}), flush=True)
                continue
            print(_dumps(daemon.handle(req)), flush=True)
            if daemon.stop:
                break
        return 0

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        srv.bind((args.host, int(args.port)))
        srv.listen(8)
    except OSError as e:
        srv.close()
        raise GuiError("E_INVALID_ARG", f"无法监听 {args.host}:{args.port}（{e}）",
                       hint="请更换 --port 后重试")
    srv.settimeout(0.5)
    port = int(srv.getsockname()[1])
    daemon = Daemon(session=session)
    info_path = daemon_info_path(session)
    info_path.parent.mkdir(parents=True, exist_ok=True)
    client_host = "127.0.0.1" if args.host in ("0.0.0.0", "::") else args.host
    info = {"pid": os.getpid(), "host": client_host, "port": port,
            "session": session, "version": VERSION, "started": time.time()}
    tmp = info_path.with_name(info_path.name + f".{os.getpid()}.tmp")
    try:
        tmp.write_text(_dumps(info), encoding="utf-8")
        os.replace(tmp, info_path)
    except Exception:
        try:
            tmp.unlink()
        except Exception:
            pass
    try:
        _serve_loop(srv, daemon, float(getattr(args, "idle_timeout", 0) or 0))
    except KeyboardInterrupt:
        pass
    finally:
        srv.close()
        try:
            current = json.loads(info_path.read_text(encoding="utf-8"))
            if current.get("pid") == os.getpid():
                info_path.unlink()
        except Exception:
            pass
    return 0


def _module_available(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


def _foreground_window():
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetForegroundWindow.restype = wintypes.HWND
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return None
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        length = max(0, int(user32.GetWindowTextLengthW(hwnd)))
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW(hwnd, buf, length + 1)
        return {"hwnd": f"0x{int(hwnd):X}", "title": buf.value[:120]}
    except Exception:
        return None


def _desktop_locked():
    """启发式：能打开输入桌面则未锁；ACCESS_DENIED 通常是锁屏，其余未知。"""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        user32.OpenInputDesktop.restype = wintypes.HANDLE
        user32.CloseDesktop.argtypes = [wintypes.HANDLE]
        handle = user32.OpenInputDesktop(0, False, 0x0001)  # DESKTOP_READOBJECTS
        if handle:
            user32.CloseDesktop(handle)
            return False
        return True if ctypes.get_last_error() == 5 else None
    except Exception:
        return None


def status_doc(daemon=None):
    """能力与环境快照：探测静态依赖并报告动态状态，不操作目标窗口。"""
    doc = {
        "ok": True, "v": 1, "version": VERSION, "platform": sys.platform,
        "capture": _module_available("windows_capture"),
        "uia": _module_available("uiautomation"),
        "ocr": _module_available("rapidocr"),
        "ocrWarm": pc.ocr_is_warm(),
        "input": {"defaultMode": "auto", "quietMs": action.DEFAULT_QUIET_MS,
                  "maxWaitMs": action.DEFAULT_MAX_WAIT_MS},
        "idleMs": action.last_input_idle_ms(),
        "desktopLocked": _desktop_locked(),
        "foreground": _foreground_window(),
        "daemon": bool(daemon), "pid": os.getpid(),
    }
    if daemon is not None:
        doc["uptimeSec"] = round(time.time() - daemon.started, 1)
    return doc


def cmd_ask(args):
    raw = args.request
    if raw == "-":
        raw = sys.stdin.read().lstrip("\ufeff").strip()
    try:
        req = json.loads(raw)
    except Exception as e:
        raise GuiError("E_INVALID_ARG", f"request 不是合法 JSON: {e}")
    try:
        sock = socket.create_connection((args.host, int(args.port)),
                                        timeout=args.timeout)
    except OSError as e:
        raise GuiError("E_SERVICE_UNREACHABLE",
                       f"无法连接 {args.host}:{args.port}: {e}",
                       hint=f"请先启动 gui.py serve --port {args.port}")
    sock.settimeout(args.timeout)
    try:
        wf = sock.makefile("w", encoding="utf-8")
        rf = sock.makefile("r", encoding="utf-8", errors="replace")
        wf.write(_dumps(req) + "\n")
        wf.flush()
        line = rf.readline()
    finally:
        sock.close()
    if not line:
        raise GuiError("E_SERVICE_UNREACHABLE", "未收到响应",
                       hint="确认 serve 存活与 --timeout")
    try:
        doc = json.loads(line)
    except Exception as e:
        raise GuiError("E_INTERNAL", f"响应不是 JSON: {e}")
    print(_dumps(doc), flush=True)
    return 0 if doc.get("ok") else 1


# ---------------------------- 透明常驻服务（自动 daemon） ----------------------------

def _normalize_flow_plan(raw):
    """在调用方进程解析 @文件 / stdin；daemon 只接收展开后的 JSON。"""
    if raw == "-":
        raw = sys.stdin.read().lstrip("\ufeff").strip()
    elif raw.startswith("@"):
        p = Path(raw[1:])
        if not p.exists():
            raise GuiError("E_FILE_NOT_FOUND", f"文件不存在: {p}")
        raw = p.read_text(encoding="utf-8").lstrip("\ufeff").strip()
    return raw


def _read_daemon_info(session):
    p = daemon_info_path(session)
    try:
        info = json.loads(p.read_text(encoding="utf-8"))
        if (info.get("version") != VERSION
                or not isinstance(info.get("port"), int)
                or not isinstance(info.get("pid"), int)):
            return None
        info["host"] = str(info.get("host") or "127.0.0.1")
        return info
    except Exception:
        return None


def _daemon_exchange(info, request, read_timeout=CLIENT_TIMEOUT_SECONDS):
    """发送一次请求。连接前失败返回 None；连接建立后失败抛错（可能已执行，不重放）。"""
    try:
        sock = socket.create_connection((info["host"], int(info["port"])), timeout=0.5)
    except OSError:
        return None
    sent = False
    try:
        sock.settimeout(read_timeout)
        wf = sock.makefile("w", encoding="utf-8")
        rf = sock.makefile("r", encoding="utf-8", errors="replace")
        sent = True
        wf.write(_dumps(request) + "\n")
        wf.flush()
        line = rf.readline()
    except OSError as e:
        if not sent:
            return None
        raise GuiError("E_SERVICE_UNREACHABLE", f"常驻服务连接中断: {e}",
                       hint="动作可能已经执行；请重新观察，避免直接重放")
    finally:
        try:
            sock.close()
        except Exception:
            pass
    if not line:
        raise GuiError("E_SERVICE_UNREACHABLE", "未收到常驻服务响应",
                       hint="动作可能已经执行；请重新观察，避免直接重放")
    try:
        return json.loads(line)
    except Exception as e:
        raise GuiError("E_SERVICE_UNREACHABLE", f"常驻服务响应不是 JSON: {e}")


def _ping_daemon(info):
    try:
        resp = _daemon_exchange(info, {"id": 0, "argv": ["ping"]}, read_timeout=1.0)
    except GuiError:
        return False
    return bool(resp and resp.get("ok") and resp.get("result", {}).get("pong")
                and resp.get("result", {}).get("version") == VERSION)


def _spawn_daemon(session):
    """后台启动 serve；stderr 写入会话日志，不占用调用方 stdout。"""
    log_path = daemon_log_path(session)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log = open(log_path, "ab", buffering=0)
    argv = [sys.executable, str(Path(__file__).resolve()), "serve", "--port", "0",
            "--session", session, "--idle-timeout", str(AUTO_DAEMON_IDLE_SECONDS)]
    kwargs = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": log,
              "close_fds": True}
    if os.name == "nt":
        kwargs["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    try:
        proc = subprocess.Popen(argv, **kwargs)
    except Exception:
        return None
    finally:
        log.close()
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        info = _read_daemon_info(session)
        if info is not None and info.get("pid") == proc.pid and _ping_daemon(info):
            return info
        if proc.poll() is not None:
            return None
        time.sleep(0.05)
    try:
        proc.terminate()
    except Exception:
        pass
    return None


def auto_daemon_request(session, argv):
    """优先复用/启动该 session 的 daemon。返回响应或 None（仅表示尚未发送，可安全直跑）。"""
    info = _read_daemon_info(session)
    if info is not None:
        response = _daemon_exchange(info, {"id": 1, "argv": argv})
        if response is not None:
            return response
    info = _spawn_daemon(session)
    if info is None:
        return None
    response = _daemon_exchange(info, {"id": 1, "argv": argv})
    if response is None:
        # 刚 ping 通的 daemon 不接受请求：此时尚未发送请求，可以回退直跑。
        return None
    return response


# ---------------------------- CLI ----------------------------

def _add_target(p):
    p.add_argument("--target", default=None, metavar="T",
                   help="hwnd:0x1A0B2C | title:标题 | monitor:1")


def _add_json_out(p):
    p.add_argument("--json", default=None, metavar="FILE",
                   help="保存完整结果（元素表含 rect/automation_id）")


def _add_run_control(p):
    p.add_argument("--session", default=None, metavar="NAME",
                   help="常驻会话名称（默认读取环境变量 OBSERVE_ACT_VERIFY_SESSION，否则为 default）；last 按会话隔离")
    p.add_argument("--direct", action="store_true",
                   help="绕过常驻 daemon，在当前进程直接执行（调试或降级用途）")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="gui.py", allow_abbrev=False,
        description="Windows GUI 观察与操作：look / act / wait / flow / status / serve")
    ap.add_argument("--version", action="version", version=VERSION)
    sub = ap.add_subparsers(dest="cmd", required=True)

    lk = sub.add_parser("look", help="观察：全量/区域/邻域/放大/对比/找窗口")
    lk.add_argument("--targets", action="store_true", help="列出显示器与窗口")
    _add_target(lk)
    lk.add_argument("--region", type=pc.parse_rect, default=None, metavar="X,Y,W,H",
                    help="帧内裁剪区域（裁剪后观测）")
    lk.add_argument("--vs", default=None, metavar="last|FILE",
                    help="只输出与上一次/文件的差异")
    lk.add_argument("--near", type=pc.parse_xy, default=None, metavar="X,Y",
                    help="屏幕坐标附近元素排序（不设阈值）")
    lk.add_argument("--box", type=pc.parse_rect, default=None, metavar="X,Y,W,H",
                    help="框附近元素排序（IoU 优先，不设阈值）")
    lk.add_argument("--k", type=int, default=5, help="--near/--box 候选数（默认 5）")
    lk.add_argument("--zoom", default=None, metavar="ID|@X,Y",
                    help="元素/坐标区域高清切片")
    lk.add_argument("--size", type=pc.parse_xy, default=None, metavar="W,H",
                    help="--zoom @x,y 的区域尺寸（默认 200,100）")
    lk.add_argument("--scale", type=float, default=2.0, help="缩放倍数（默认 2）")
    lk.add_argument("--pad", type=int, default=8, help="区域外扩像素（默认 8）")
    lk.add_argument("--max-edge", dest="max_edge", type=int, default=None,
                    help="输出长边上限")
    lk.add_argument("-o", "--out", default=None, help="--zoom 输出 PNG 路径")
    lk.add_argument("--image", default=None, help="标注图输出路径")
    lk.add_argument("--full", action="store_true", help="输出完整元素字段")
    lk.add_argument("--limit", type=int, default=None, help="输出元素数上限")
    lk.add_argument("--offset", type=int, default=0, help="输出元素起始偏移")
    lk.add_argument("--label-max", dest="label_max", type=int, default=80,
                    help="label 截断长度（0=不截断，默认 80）")
    lk.add_argument("--drop-short-ocr", dest="drop_short_ocr", nargs="?",
                    const=2, type=int, default=None, metavar="N",
                    help="过滤 ≤N 字的 OCR-only 行（默认 2）")
    lk.add_argument("--no-ocr", action="store_true", help="关闭 OCR")
    lk.add_argument("--timeout", type=float, default=10.0, help="捕获超时秒数")
    _add_json_out(lk)
    _add_run_control(lk)

    ac = sub.add_parser("act", help="执行一个原语（不降级）")
    ac.add_argument("ref", nargs="?", default=None, help="元素 id 或 @x,y")
    ac.add_argument("op", nargs="?", default=None,
                    choices=["invoke", "toggle", "select", "set", "expand",
                             "collapse", "focus", "click", "rightclick",
                             "doubleclick", "drag", "wheel", "type"])
    ac.add_argument("value", nargs="?", default=None,
                    help="set/type 文本；wheel 格数；drag 目标 x,y")
    ac.add_argument("--from", dest="from_json", default=None, metavar="FILE",
                    help="完整元素表（look --json 生成）")
    _add_target(ac)
    ac.add_argument("--keys", default=None, metavar="COMBO", help='全局组合键 "Ctrl+S"')
    ac.add_argument("--type", dest="type_text", default=None, metavar="TEXT",
                    help="输入到当前焦点")
    ac.add_argument("--settle", type=float, default=0.2, help="执行后等待秒数")
    ac.add_argument("--timeout", type=float, default=10.0, help="捕获超时秒数")
    ac.add_argument("--input", choices=list(action.INPUT_MODES), default="auto",
                    help="输入通道：auto 优先使用后台窗口消息；background 强制后台；system 使用 SendInput")
    ac.add_argument("--quiet-ms", dest="quiet_ms", type=int, default=action.DEFAULT_QUIET_MS,
                    help="系统输入前要求用户静默的毫秒数；0=关闭保护")
    ac.add_argument("--max-wait-ms", dest="max_wait_ms", type=int,
                    default=action.DEFAULT_MAX_WAIT_MS, help="等待用户静默的最长毫秒数")
    ac.add_argument("--snapshot", default=None, metavar="STATE",
                    help="look 返回的 state；与当前快照不符则拒绝，避免旧 id 操作错元素")
    _add_json_out(ac)
    _add_run_control(ac)

    wt = sub.add_parser("wait", help="等状态变化或稳定")
    wt.add_argument("mode", choices=["change", "stable"])
    wt.add_argument("--for", dest="stable_for", type=float, default=2.0,
                    help="stable 保持秒数（默认 2）")
    wt.add_argument("--timeout", type=float, default=30.0, help="总超时秒数")
    wt.add_argument("--interval", type=float, default=0.5, help="轮询间隔秒数")
    _add_target(wt)
    wt.add_argument("--region", type=pc.parse_rect, default=None, metavar="X,Y,W,H")
    wt.add_argument("--no-ocr", action="store_true")
    _add_json_out(wt)
    _add_run_control(wt)

    fl = sub.add_parser("flow", help="一轮执行多个 look/act/wait，默认只返回最后一步")
    fl.add_argument("plan", help='JSON steps 数组、@文件或 - (stdin)，例如 ["look","--no-ocr"] 的步骤列表')
    _add_run_control(fl)

    st = sub.add_parser("status", help="能力/可用性：截图、UIA、OCR、锁屏、前台窗口、daemon")
    _add_run_control(st)

    sv = sub.add_parser("serve", help="常驻 JSONL 服务")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8751)
    sv.add_argument("--stdio", action="store_true")
    sv.add_argument("--session", default=None, metavar="NAME",
                    help="把此服务登记为该会话的透明 daemon")
    sv.add_argument("--idle-timeout", dest="idle_timeout", type=float, default=0.0,
                    help="无请求/连接超过该秒数后退出；0=不自动退出")
    return ap


def _build_ask_parser() -> argparse.ArgumentParser:
    ak = argparse.ArgumentParser(
        prog="gui.py ask", allow_abbrev=False,
        description="serve 客户端（调试用，不属于模型工具接口）")
    ak.add_argument("request", help='JSON 请求串，或 "-" 从 stdin 读')
    ak.add_argument("--host", default="127.0.0.1")
    ak.add_argument("--port", type=int, default=8751)
    ak.add_argument("--timeout", type=float, default=120.0)
    return ak


def _forward_argv(argv):
    """去掉仅调用方使用的 --direct / --session，保留原命令其余 argv。"""
    out, skip = [], False
    for token in argv:
        if skip:
            skip = False
            continue
        if token == "--direct":
            continue
        if token == "--session":
            skip = True
            continue
        if token.startswith("--session="):
            continue
        out.append(token)
    return out


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    pc.ensure_dpi_aware()
    is_ask = bool(argv and argv[0] == "ask")
    if not is_ask and any(a in ("-h", "--help", "--version") for a in argv):
        build_parser().parse_args(argv)  # argparse 打印帮助/版本并退出
        return 0
    try:
        if is_ask:
            return cmd_ask(_build_ask_parser().parse_args(argv[1:]))
        args = parse_argv(argv)
        if args.cmd == "serve":
            return cmd_serve(args)
        session = session_name(args)
        if args.cmd == "flow":
            args.plan = _normalize_flow_plan(args.plan)
        if args.cmd in ("look", "act", "wait", "flow", "status") \
                and not getattr(args, "direct", False):
            forwarded = (["flow", args.plan] if args.cmd == "flow"
                         else _forward_argv(argv))
            response = auto_daemon_request(session, forwarded)
            if response is not None:
                if response.get("ok"):
                    print(_dumps(response.get("result")), flush=True)
                    return 0
                print(_dumps({"ok": False, "error": response.get("error", {
                    "code": "E_INTERNAL", "msg": "常驻服务未返回错误详情"})}), flush=True)
                return 1
            # 只在尚未向后端发送请求时到这里；act 不会在断连后被自动重放。
            print("[observe-act-verify] 常驻服务不可用，已切换为当前进程执行", file=sys.stderr, flush=True)
        if args.cmd == "look":
            doc, _st = cmd_look(args, None)
        elif args.cmd == "act":
            doc, _st = cmd_act(args, None)
        elif args.cmd == "wait":
            doc, _st = cmd_wait(args, None)
        elif args.cmd == "flow":
            doc = Daemon(session=session).run_flow(args.plan)
        elif args.cmd == "status":
            doc = status_doc(daemon=None)
        else:
            raise GuiError("E_INVALID_ARG", f"未知命令 {args.cmd}")
    except KeyboardInterrupt:
        return 130
    except Exception as e:
        doc = error_doc(e)
    print(_dumps(doc), flush=True)
    return 0 if doc.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
