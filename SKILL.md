---
name: observe-act-verify
description: Windows GUI 观察与自动化工具，提供窗口截图、控件识别、元素定位、点击与输入操作、状态等待与流程编排。适用于 Win10 1903+ 与 Win11。
license: MIT
metadata:
  version: "1.1.0"
  requires: "windows-capture, uiautomation, rapidocr"
---

# observe-act-verify

工具仅返回事实与证据，操作策略由调用方决定。`look`、`act`、`wait`、`flow`、`status` 默认使用按会话隔离的常驻 daemon；`--direct` 在当前进程执行，`--session NAME` 指定会话。

## 命令

```bash
python gui.py status                    # 能力、锁屏、前台窗口与 daemon 状态
python gui.py look --targets
python gui.py look --target hwnd:0x1A0B2C [--region 0,80,800,600] [--no-ocr] [--full]
python gui.py look --target hwnd:0x1A0B2C --label-max 32 --drop-short-ocr
python gui.py look --vs last
python gui.py look --near 140,215 --k 5          # 或 --box 100,100,300,80
python gui.py look --zoom 5 -o z5.png
python gui.py act 5 invoke --snapshot STATE
python gui.py act 5 click --snapshot STATE       # auto 模式
python gui.py act 5 drag 800,500
python gui.py act 5 set "新文本"
python gui.py act --type "你好"                  # 或 --keys "Ctrl+S"
python gui.py act @710,420 wheel 3
python gui.py wait change --timeout 30           # stable 模式可加 --for 2
python gui.py flow '<JSON>'                      # 见 REFERENCE.md
python gui.py serve --port 8751
```

`act`、`wait` 以及 `--vs`、`--near`、`--box` 复用最近一次观测；`--zoom` 会重新捕获。`--input auto|background|system` 用于选择输入通道。

## 输出

- `rows`：`id,type,label,pats,cx,cy,flags`；`type` 编码见 `types`。
- `pats`：I/T/S/V/E 分别表示 Invoke/Toggle/SelectionItem/Value/ExpandCollapse。
- `flags`：`d` 表示禁用，`o` 表示仅 OCR；`cx,cy` 为物理像素；`id` 仅对最近一次 `look` 有效。
- `state`：观测快照。`act --snapshot` 不匹配时返回 `E_STALE_SNAPSHOT`。
- `input`：实际输入通道（`background` 或 `system`）；`waitedMs`：系统输入前的静默等待毫秒数。
- `flow`：默认仅返回末步结果；中间步骤可通过 `show` 选择输出字段。
- 错误字段：`available`、`nearest`、`step` 等；`E_USER_ACTIVE` 表示尚未发送输入。

## 规则

1. 先执行 `status`；UIA 信息充分时加 `--no-ocr`。界面密集时使用 `--region`，小字使用 `--zoom`。
2. 按 `pats` 选择原语：I 用 `invoke`，T 用 `toggle`，S 用 `select`，V 用 `set`，E 用 `expand/collapse`；仅在无对应模式时使用 `click`。工具不会自动降级。
3. 执行 `type` 前先 `focus` 或 `click`；`set` 仅适用于 Value 模式。
4. `act` 后检查 `changed/frame/diff/after`；无变化时重新 `look`，请勿重放旧输入。后台通道出现 `changed=false` 时，仅在确认需要真实输入后改用 `--input system`。
5. 系统输入（`--input system`、`wheel`、`key`、`type`、`focus`）默认等待 500ms 用户输入静默，最长等待 1000ms。`E_USER_ACTIVE` 表示尚未发送输入，稍后可重试；`--quiet-ms 0` 可关闭该保护。
6. UIA 操作会自动重定位；仅 OCR 元素在窗口变化后返回 `E_ELEMENT_GONE`，可结合 `nearest` 重新定位。
7. 使用 `wait` 代替轮询；不确定时重新观察，不猜测坐标。`flow` 仅适用于固定步骤序列；需要依据观察结果分支时，应拆分调用。
