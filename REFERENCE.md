# 参考手册

运行时只需阅读 `SKILL.md`；本文档用于问题排查、参数调优与二次开发。

## 模块

```
gui.py              统一入口：look / act / wait / flow / status / serve / ask
perception.py       捕获、UIA 遍历、OCR、融合、坐标计算、diff、compact 投影
action.py           原语执行、引用解析、重定位、证据采集
contract.py         版本、错误码与 6 份 schema（look/act/wait/flow/status/error）
screenshot.py       WGC 平台库，仅由 perception 引用，不对外暴露
test_gui_offline.py 离线自测（跨平台，共 171 项断言）
```

依赖：`pip install windows-capture numpy opencv-python uiautomation "rapidocr>=3.10.0" onnxruntime-directml`。支持 Windows 10 1903+ 与 Windows 11；最小化窗口无 DWM 合成帧，无法捕获。

## 坐标

- 进程启用 Per-Monitor DPI Aware，坐标均为物理像素。
- `rect_frame` / `center_frame` 为帧内坐标；`rect_screen` / `center_screen` 为屏幕坐标，物理输入使用后者。
- 窗口原点优先通过 `DwmGetWindowAttribute(DWMWA_EXTENDED_FRAME_BOUNDS)` 获取（与 WGC 帧一致）；失败时回退到 `GetWindowRect`，并在 `look` 的 `warnings` 中标记，可能存在数像素偏差。
- `--region x,y,w,h` 先裁剪后观测；屏幕坐标等于帧内坐标加窗口原点与裁剪偏移。
- 多显示器编号以 `look --targets` 返回的 `i` 为准（从 1 开始，主屏在前）；坐标可为负值。

## look

- `--targets`：列出显示器与可见顶层窗口（包含被遮挡或后台窗口；`min` 标记最小化窗口）。
- `--target hwnd:0x.. | title:标题 | monitor:N`；省略时使用最近一次 `look` 的目标（serve 内存或磁盘 last）。
- 捕获：通过 WGC 建立会话并读取首帧（BGRA），随后立即停止；可捕获后台或遮挡窗口。
- UIA：保留可操作类型（Button/Edit/CheckBox/ComboBox/ListItem/TreeItem/TabItem/MenuItem/Hyperlink/Slider/Spinner/DataItem/Document 等）或具备 Invoke/Value/Toggle/ExpandCollapse/SelectionItem/RangeValue 模式的元素；Text/Image 不下钻。默认 `min_size=8`、`max_depth=8`、`max_visit=4000`（截断时标记 `uia_truncated`）。
- OCR：RapidOCR 3.x（PP-OCRv6 small，关闭 Cls；优先 DirectML，回退 CPU），进程内缓存；`--no-ocr` 关闭。
- 融合：OCR 行与 UIA 元素 IoU > 0.5，或 OCR 中心被最小容器包含时合并（文本取 OCR，属性取 UIA）；无归属的 OCR 行成为 `Text`，`source=ocr`；相同类型、标签与矩形去重。OCR 分数低于 0.3 丢弃。
- `state` 为 `SHA1(帧字节 + 元素签名)` 的前 16 位（compact 与 full 一致）；`count` 为全量，`shown` 为本次输出。`warnings` 在 compact/full 中原样透传（包含 DWM 回退与 UIA 失败原因）。
- compact 列：`id,type,label,pats,cx,cy,flags`；`type` 使用单字母编码，`types` 给出本页用到的编码与全称映射（未知类型保留原名）；`pats` 编码为 I/T/S/V/E；`flags` 中 `d` 表示禁用，`o` 表示仅 OCR。`label` 取 name 或 text，默认超过 80 字符截断，可用 `--label-max N` 调整（0 表示不截断）。
- `--drop-short-ocr [N]`：过滤 `source=ocr` 且 label 长度不超过 N 的行（省略 N 时默认为 2）；`count` 仍为过滤前总数，`shown` 为输出数，`dropped` 为过滤数。
- `--full`：返回完整字段（source/name/text/enabled/patterns/automation_id/rect_frame/center_frame/rect_screen/center_screen/ocr_score），并包含 `origin/frame_rect/stats`。
- `--vs last|文件`：仅输出差异。`added` 为 compact 行；`removed` 为 id/type/label（type 为编码）；`changed` 为 id/字段/前后值；`types` 为 added/removed 的类型映射。`--label-max` 与 `--drop-short-ocr` 同样作用于差异结果。
- `--near x,y --k N`：按 `(是否包含坐标, -中心距离)` 排序，不设阈值；返回 id/type/label/d/in/cx/cy。
- `--box x,y,w,h --k N`：按 `(IoU, 中心是否在框内, -距离)` 排序，不设阈值；候选额外包含 `iou`。
- `--zoom ID|@x,y [-o out.png]`：帧内切片；`--pad` 默认 8，`--scale` 默认 2（INTER_CUBIC），`--size` 在 `@x,y` 时默认 200x100，`--max-edge` 硬上限为 4096；必须指定 `-o`。
- `--image a.png`：输出带编号的标注图（UIA 橙色、OCR 蓝色、禁用灰色）。
- `--json FILE`：将完整观测写入完整元素表（紧凑 JSON，无缩进；near/box/zoom 额外附带对应结果；`--targets` 写入窗口与显示器列表），供 `act --from` 使用。

## act

- 引用：元素 id（仅对最近一次 `look` 或 `--from` 有效），或屏幕坐标 `@x,y`。
- UIA 原语：`invoke`(Invoke)、`toggle`(Toggle)、`select`(SelectionItem)、`set`(Value)、`expand/collapse`(ExpandCollapse)、`focus`(SetFocus)。缺少对应模式时返回 `E_PATTERN_UNAVAILABLE` 并附带 `available`，不会自动降级。
- 物理原语：`click`、`rightclick`、`doubleclick`、`drag x,y`（从元素或坐标拖动到目标）、`wheel N`（正数向下滚动 N 格）、`type 文本`、`--type 文本`（向当前焦点输入）、`--keys "Ctrl+S"`。
- `type`：目标为 UIA 控件时先 `SetFocus`，否则先点击元素中心，再通过 `KEYEVENTF_UNICODE` 输入（支持中文、代理对、`\n`、`\t`）。`set` 仅用于 Value 模式。
- 重定位：id 引用的 UIA 元素先按旧矩形加 160px 边距进行局部遍历，未命中再遍历全窗；匹配优先级为 automation_id、类型加标签、类型加 IoU(0.8)。失败时返回 `E_ELEMENT_GONE` 与 `nearest`（5 个最近元素）。
- 仅 OCR 元素不做 UIA 重定位，但物理动作前会校验窗口 `origin` 是否与 `look` 时一致；窗口移动或缩放后返回 `E_ELEMENT_GONE`，避免按旧坐标误操作。
- 证据：动作前后各采集一次帧哈希与控件属性；动作前取证失败时不阻止动作（`frame:null`）。返回 `changed`（任一证据变化）、`frame`（帧变化）、`diff`（属性前后值）、`after`（label/enabled/toggle/value/expand）、`settle`。
- `--settle` 默认 0.2s；`--from f.json` 读取 `look --json` 生成的完整元素表；`--target` 可显式指定窗口。省略 `--from` 时自动使用当前 last（daemon 内存，`--direct` 时为磁盘回退）。
- 输入通道 `--input auto|background|system`。`auto`（默认）对 `click/rightclick/doubleclick/drag` 且已知目标 HWND 时，通过 `PostMessage` 向目标子树内坐标命中的最深可见、可用子窗口发送鼠标消息；不移动系统指针，不要求窗口位于前台。`background` 强制使用该通道（仅限上述四种动作；缺少 HWND 时返回 `E_INVALID_ARG`），`system` 强制使用 `SendInput`。`wheel/type/key/focus` 使用系统输入。
- 后台鼠标使用 `WM_MOUSEMOVE/WM_LBUTTONDOWN/WM_LBUTTONUP/WM_LBUTTONDBLCLK` 及右键对应消息；`lParam` 为客户区坐标，`wParam` 携带 `MK_LBUTTON/MK_RBUTTON`。`PostMessage` 成功仅表示消息已入队，不保证界面发生变化：常见环境中 Tk 与 WinForms Button 无变化，部分 UWP/WPF/WinUI 及 mouse-in-pointer 程序也可能不响应。工具不会自动降级或重放；`changed:false` 时应重新 `look`，确认后再使用 `--input system`。
- 系统输入前通过 `GetLastInputInfo` 等待桌面静默：默认 `quiet_ms=500`、`max_wait_ms=1000`；超时抛出 `E_USER_ACTIVE`，且尚未发送输入。可通过 `--quiet-ms N`（0 表示关闭）与 `--max-wait-ms N` 调整；结果中的 `waitedMs` 为实际等待毫秒数。后台消息与普通 UIA 动作不等待；`focus` 及 `INPUT_OPS` 的系统通道会等待。
- 清理：鼠标按下、拖拽或按键后，在 `finally` 中释放；`release_held()` 按逆序清理当前后端仍按下的按钮与按键，`run_act` 异常时再次调用。进程被强制终止时不保证清理。
- 快照：`look` 的 `state` 可作为 `act --snapshot STATE` 传入；当前 last 的 state 必须以该值开头且未标记 stale，否则返回 `E_STALE_SNAPSHOT`。`act --from file` 会自动校验文件的 state。省略 `--snapshot` 时按当前 last 解析 id，兼容旧用法，但无旧引用保护。新的 `look` 产生新的 state；成功的 `act` 会将 last 标记为 stale。

## flow

`python gui.py flow '<JSON>'`（也支持 `@plan.json` 或通过 `-` 从 stdin 读取）在 daemon 同一进程、同一 last 中依次执行多个 `look/act/wait`，复用进程与 last，减少启动开销与模型往返。

```json
{"steps":[
  {"argv":["act","5","click","--snapshot","STATE"],"show":["changed","input","after"]},
  {"argv":["wait","change","--timeout","5","--no-ocr"],"show":["reason","delta"]}
]}
```

- 可直接传入步骤数组 `[["look","--no-ocr"],["act","5","click"]]`；对象形式为 `{"argv":[...],"show":...}`，每个 `argv` 必须是非空字符串数组。
- `show`：`true` 返回完整结果，字符串数组仅投影指定顶层字段，`false` 省略。省略时仅最后一步返回完整结果，中间步骤不输出。任一步失败立即停止，错误包含 `error.step`（从 0 开始）。
- 成功返回 `{"ok":true,"steps":N,"elapsedMs":...,"results":[{"step":i,"result":...}]}`。步骤仅允许 `look/act/wait`；禁止 `serve/status/flow`。
- 计划中的 `snapshot` 必须来自已有的 `look`；同一 flow 内先 `look` 再 `act` 时无法预填动态 state，省略 `--snapshot` 即无快照保护。需要依据观察结果分支时应拆分调用。
- 相对文件路径以 daemon 启动目录为基准；跨目录使用时请使用绝对路径。

## status

`python gui.py status` 返回：`version/platform/capture/uia/ocr/ocrWarm`（依赖与引擎状态）、`idleMs`、`desktopLocked`（基于 `OpenInputDesktop` 的启发式判断，null 表示未知）、`foreground`（HWND 与标题前 120 字）、`input`（默认通道与等待阈值）、`daemon/pid/uptimeSec`。首次调用会自动启动当前 session 的 daemon；`--direct` 返回 `daemon:false`，且不登记服务。

## wait

- 快检：基线先执行一次完整观测；轮询仅执行帧哈希与 UIA（不运行 OCR），检测到变化后再补一次完整观测以生成差异。OCR 文本变化必然伴随帧变化，因此语义保持一致；无变化时，stable/timeout 不再重复执行 OCR。
- `wait change`：首个快检指纹变化时立即返回，并附带 compact 差异；若为瞬态变化则继续等待。
- `wait stable --for N`：快检指纹连续 N 秒不变时返回；期间有变化才补一次完整观测，否则复用基线。
- 公共参数：`--timeout`（默认 30s）、`--interval`（默认 0.5s）、`--region`、`--no-ocr`、`--target`。
- 超时返回 `{ok:false, reason:"timeout"}`，进程退出码为 1；该情况不属于异常。

## last 缓存

- 位置：状态目录默认为 `%TEMP%\screenshot-observe`，可通过 `SCREENSHOT_OBSERVE_STATE_DIR` 覆盖。磁盘回退文件：默认 session 为 `last.json`，命名 session 为 `last-<sha256(session)[:16]>.json`；`SCREENSHOT_OBSERVE_LAST` 优先。
- session 名称：`--session NAME`，或环境变量 `SCREENSHOT_OBSERVE_SESSION`，默认 `default`。daemon 的内存 last 按会话隔离；同名 session 属于同一工作流。
- 内容：target/origin/frame_rect/state/full records/时间戳；不包含帧图像。
- 写入：每次完整 `look`、`wait` 结束、`near/box/zoom` 重新捕获后；先写入同目录临时文件，再通过 `os.replace` 原子替换，失败时静默忽略。
- 读取：CLI 的 `act 5 ...`、省略 target 的 `wait`、`look --vs last/--near/--box`；`--zoom` 因缓存无帧会重新捕获。
- 并发：命令默认进入所属 session 的 daemon，内存 last 串行更新；同名 session 的客户端共享该 last。使用 `--direct` 时读写磁盘文件，最后写入者生效。

## serve

- 默认行为：`look/act/wait/flow/status` 未传 `--direct` 时读取 `daemon-<session-key>.json` 并连接已有 daemon；若不存在或未监听，则通过 `sys.executable gui.py serve --port 0 --session <name> --idle-timeout 600` 启动，再发送原请求。stdout 仍为普通结果 JSON（无额外封装）。仅在连接前失败时可直接回退；请求发出后连接中断返回 `E_SERVICE_UNREACHABLE`，不会自动重放。
- 生命周期：自动 daemon 仅在首次需要时启动，空闲 600 秒后退出；`--idle-timeout` 默认 0（手动 `serve` 常驻），存在活动请求时不会退出。正常退出时仅删除 PID 匹配的 info 文件；stderr 追加写入 `daemon-<session-key>.log`。
- 手动启动：`python gui.py serve --port 8751 [--session NAME] [--idle-timeout SEC]` 或 `--stdio`（stdio 不登记）。`--port 0` 由系统分配空闲端口并写入 info。daemon 的工作目录为启动目录；跨目录文件参数请使用绝对路径或 `--direct`。
- 请求：`{"id":1,"argv":["look","--target","hwnd:0x1A0B2C"]}`；argv 与 CLI 完全一致，argparse 错误会转换为结构化的 `E_INVALID_ARG`。
- 响应：成功为 `{"id":1,"ok":true,"result":{...}}`；失败为 `{"id":1,"ok":false,"error":{code,msg,hint,...}}`。
- 隐式缓存：`act 5 invoke`、省略 target 的 `wait`、`look --vs last/--near/--box/--zoom` 自动使用最近一次 `look`（优先内存，其次磁盘；磁盘无帧时 zoom 重新捕获）。
- 控制命令：`["ping"]`、`["state"]`、`["status"]`、`["shutdown"]`；`state` 返回最近一次观测的 state/target/count/stale（`act` 后标记 stale）。
- 每个连接可发送多次请求；`handle` 通过锁全局串行执行，活跃请求计数用于阻止空闲退出。非法 JSON 行返回 `E_INVALID_ARG` 并保持连接；拒绝递归 `serve`。
- `ask '<json>' [--port N]` 为调试客户端，不属于模型工具接口；PowerShell 中引号容易丢失，建议使用 `ask -` 从 stdin 读取。

## 错误码

| code | 场景 |
|---|---|
| E_INVALID_ARG | 参数、请求或元素表格式非法 |
| E_UNSUPPORTED_PLATFORM | 非 Windows 环境调用真实后端 |
| E_DEP_MISSING | 缺少 windows-capture / uiautomation / rapidocr |
| E_TARGET_NOT_FOUND | 未找到窗口、显示器或缩放区域 |
| E_WINDOW_AMBIGUOUS | title 匹配到多个窗口 |
| E_CAPTURE_FAILED / E_CAPTURE_TIMEOUT | 捕获失败或超时（常见于最小化窗口） |
| E_FILE_NOT_FOUND | `--from` 或 `--vs` 指定的文件不存在 |
| E_ELEMENT_NOT_FOUND | 元素表中不存在该 id（附带 ids） |
| E_ELEMENT_GONE | 重定位失败（附带 nearest） |
| E_PATTERN_UNAVAILABLE | UIA 模式缺失（附带 available） |
| E_EXEC_FAILED | SendInput/UIA/后台 PostMessage 执行或清理失败（UIPI 需同权限运行） |
| E_SERVICE_UNREACHABLE | `ask` 无法连接 serve；或自动 daemon 请求发送后连接中断（动作可能已执行） |
| E_USER_ACTIVE | 系统输入前未等到用户静默；尚未发送输入，可稍后重试 |
| E_STALE_SNAPSHOT | `act` 的 `--snapshot` 或旧 `--from` 与当前 last state 不符；需重新 `look` |
| E_INTERNAL | 未预期异常 |

## 自测

```bash
python test_gui_offline.py          # 171 项断言，无需 Windows 依赖
python gui.py look --targets        # 真实枚举（仅 ctypes）
```

覆盖范围：坐标、融合与去重、compact golden、差异、局部与全窗重定位、全部原语（含右键、双击、拖拽）、OCR 几何校验、取证容错、box IoU、warnings、错误契约、wait 快检与稳定、磁盘 last 原子写、CLI 解析、serve envelope、后台通道、用户活动等待、finally 清理、flow 投影、snapshot 拒绝、session 隔离。

## 已知限制

- 最小化窗口与受保护内容（DRM、UAC 安全桌面）无法捕获。
- 管理员权限窗口需要以相同权限运行，否则 SendInput/UIA 会被 UIPI 拦截。
- UIA 缺失或自绘界面仅提供 OCR 元素（flags `o`），只能进行物理点击，无法使用 UIA 原语；窗口移动后旧坐标会被几何校验拒绝。
- `--direct` 模式下的磁盘 last 仍是共享单文件，最后写入者生效；并发任务请使用不同 session 或显式指定 `--target/--from`。自动 daemon 按 session 全局串行执行，不提供多会话并行。
- `id` 不是持久标识；跨 `look` 请使用 automation_id 或重新 `--near`。建议 `act` 携带 `--snapshot STATE`；同一 flow 内先 `look` 再 `act` 时无法预填 state，无快照保护。
- 后台鼠标仅保证消息已投递，不保证目标框架处理（常见环境中 Tk 与 WinForms Button 无变化，部分 UWP/WPF/WinUI 可能忽略）；必须观察 `changed/frame` 后再决定是否显式使用 `--input system`，工具不会自动降级，以免重复动作。
- 进程被强制终止时无法执行 `finally` 清理；请检查是否有仍按下的按键或鼠标按钮。
