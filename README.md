# screenshot-observe

Windows GUI 观察与操作工具，提供窗口截图、控件识别、元素定位、点击与输入自动化、状态等待与流程编排。适用于 Windows 10 1903+ 与 Windows 11。

## 功能

- `look`：捕获窗口帧，融合 Windows UI Automation 与 RapidOCR 结果，输出带编号与稳定坐标的元素表；支持区域裁剪、邻域与矩形框检索、高清放大、差异对比与窗口枚举。
- `act`：按元素 id 或屏幕坐标执行 UIA 原语与物理输入，返回动作前后的证据（帧变化、属性差异、控件状态）。
- `wait`：等待界面变化或连续稳定，先执行轻量快检，再按需补充完整观测。
- `flow`：在同一 daemon 会话中依次执行多个 `look/act/wait`，减少进程启动与往返开销。
- `status` / `serve`：查询依赖、锁屏、前台窗口与 daemon 状态；常驻 JSONL 服务按会话隔离。
- 安全机制：`snapshot` 防止引用旧元素；工具不自动降级、不重放动作；系统输入前等待用户静默；仅 OCR 元素在窗口移动后拒绝按旧坐标操作。

## 环境要求

- Windows 10 1903+ 或 Windows 11
- Python 3.9 及以上
- 依赖：

```bash
pip install windows-capture numpy opencv-python uiautomation "rapidocr>=3.10.0" onnxruntime-directml
```

最小化窗口无 DWM 合成帧，无法捕获；受保护内容（DRM、UAC 安全桌面）同样不可捕获。

## 快速开始

```bash
# 检查能力与 daemon 状态
python gui.py status

# 列出显示器与可见窗口
python gui.py look --targets

# 观察窗口元素
python gui.py look --target hwnd:0x1A0B2C
python gui.py look --target hwnd:0x1A0B2C --full
python gui.py look --target hwnd:0x1A0B2C --region 0,80,800,600 --no-ocr

# 执行操作（携带观测返回的 state 快照）
python gui.py act 5 invoke --snapshot STATE
python gui.py act 5 click --snapshot STATE
python gui.py act 5 set "新文本"

# 等待界面变化或稳定
python gui.py wait change --timeout 30
python gui.py wait stable --for 2 --timeout 30

# 启动常驻服务
python gui.py serve --port 8751
```

命令参数、输出字段与操作规则见 [SKILL.md](SKILL.md)；平台细节、错误码与内部设计见 [REFERENCE.md](REFERENCE.md)。

## 模块

```
gui.py              统一入口：look / act / wait / flow / status / serve / ask
perception.py       捕获、UIA 遍历、OCR、融合、坐标、diff 与 compact 投影
action.py           原语执行、引用解析、重定位、证据采集
contract.py         版本、错误码与 JSON schema
screenshot.py       WGC 平台库，仅由 perception 引用
test_gui_offline.py 离线自测
```

## 测试

```bash
python -B test_gui_offline.py
```

## 许可

MIT License，详见 [LICENSE](LICENSE)。
