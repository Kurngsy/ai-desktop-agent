# AI Desktop Agent

面向 AI 调用的 Windows 桌面观察与控制服务。它把屏幕采集、UIA/OCR 增强观察、Win32 鼠标键盘、窗口编排、草稿干预、视觉记忆与结果验证集中到一个当前用户常驻进程中，通过本机认证 RPC 或原生 stdio MCP 使用。

**Desktop Agent 是核心能力。** 推荐通过 [Codex Prism Slim](https://github.com/Kurngsy/codex-prism-slim) 为它提供轻量进程宿主、Python/目录配置、启停托管、MCP 注册、窗口跟随、草稿监控和人类可见的访问开关；Agent 自身保持独立服务，也可由高级用户直接通过 CLI、RPC 或 MCP 使用。

第一次接触本项目请先读 [人类上手指南](GETTING_STARTED.zh-CN.md)；它解释 Desktop Agent 能做什么、普通用户应该如何配合 Prism 安装，以及哪些操作风险较高。

## 它能帮你做什么

普通聊天模型通常只能给出操作建议，无法确认一个 Windows 软件里的按钮是否点中、滑块是否移动、弹窗文字是什么，或者导出文件是否真的生成。AI Desktop Agent 为 Codex 这类 AI 客户端补上这条“观察 → 操作 → 验证”的链路。

特别地，当 Codex 作为 agent、文字型模型或 API（例如 DeepSeek）负责推理时，Desktop Agent 为文字模型补上连续读屏、操作和结果验证能力。

典型任务包括：

- 在桌面软件中打开菜单、点击按钮、填写重复表单、选择选项、处理弹窗或输入中英文内容；
- 读取窗口、截图、Windows 本地 OCR 和 UIA 语义，判断当前界面状态；
- 完成需要边操作边观察的视觉主导任务，包括动态视频、短暂转场、自绘滑块、旋钮或画布控件；
- 在多个窗口间切换、拖拽内容，自动整理 Codex 窗口并在其他应用进入前台时让出空间；
- 在 AI 执行长任务时，让用户通过未发送的草稿箱内容实时补充、纠正或暂停任务；
- 在动作后读取新画面、文件、标题或计数，明确报告成功、未验证或失败。

它是本机后台服务，不是远程桌面工具，也不会自行调用云端模型。推荐的普通用户流程是 Codex Prism Slim 与 Desktop Agent 并排安装，由 Prism 工具栏开关决定是否向 Codex 暴露桌面工具；命令行 RPC 和独立 MCP 属于底层或开发路径。

- 给执行任务的模型：先读 [AI_USAGE.md](AI_USAGE.md)。它是本仓库的操作契约，包含参数、优先级、错误处理和验证要求。
- 给集成与维护者：本文件提供安装、架构、安全边界和测试入口。
- 版本变化：[CHANGELOG.md](CHANGELOG.md)；第三方组件许可证：[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

## 一键安装提示

普通用户推荐使用 [Codex Prism Slim 的完整安装提示](https://github.com/Kurngsy/codex-prism-slim/blob/main/INSTALL_PROMPT.md)，它会同时安装 Desktop Agent 与它的 Prism 运行控制环境。只安装底层 daemon 的高级路径使用本仓库的 [INSTALL_PROMPT.md](INSTALL_PROMPT.md)。

## 能力

- 内存内 DXGI 截图与 JPEG/PNG 编码，不主动写截图文件。
- 并发观察包：图像、窗口/光标几何、Windows UIA、本地 Windows OCR 和视觉变化事实。
- 真实鼠标键盘输入、按窗口相对坐标解析动作，以及带独立读回的批量执行。
- 稳定 HWND 绑定、双窗完整分区、全屏跟随和临时遮挡窗口恢复。
- ChatGPT 未发送草稿监控；草稿是实时用户引导，可打断正在执行的输入。
- Visual Memory V2：区域轨迹、时间线、标注地图、有界本地技能、视觉反射和事后补录的动作模板。
- 原生 MCP 工具：`desktop_session`、`desktop_observe`、`desktop_act`、`desktop_sequence`、`desktop_acknowledge_draft`、`desktop_skill`、`desktop_record`、`desktop_release`。

## 代码结构

| 路径 | 职责 |
|---|---|
| `agent.py` / `agent_safe.py` / `agent.ps1` | 本机客户端、Unicode 安全参数入口和 PowerShell 转交 |
| `desktop_agent/daemon.py` | 常驻进程、RPC 路由、动作与窗口编排 |
| `desktop_agent/mcp_session.py` / `mcp_server.py` | 原生 MCP 会话、工具许可门控和增量观察 |
| `desktop_agent/observation.py`、`frame_observation.py`、`verification.py` | UIA/OCR 观察源、帧分析与机械验证 |
| `desktop_agent/draft_monitor.py`、`region_watcher.py`、`workspace_follower.py` | 草稿、ROI 和窗口跟随后台服务 |
| `desktop_agent/visual_world.py`、`visual_skills.py`、`visual_maps.py`、`visual_reflexes.py` | 视觉事实、技能、地图和反射 |
| `desktop_agent/motion_records.py` | 当前会话内的动作历史与录制块 |
| `integration/codex-prism.json` | 与 Codex Prism 的单向版本化集成契约 |

## 环境与启动

当前发布唯一承诺的支持组合是 **Windows 10/11 x64 + Python 3.8 x64 + OpenCV（`cv2`）**。`desktop_agent/libs` 包含 Python 3.8 使用的 NumPy、Pillow、comtypes、bettercam 等 Windows 依赖，但公开源码仓库当前没有在 `desktop_agent/libs` 中附带 OpenCV；BetterCam 以 RGB 模式真实抓屏时会导入 `cv2`。请为 Python 3.8 安装兼容的 `opencv-python-headless`，或使用已经包含 OpenCV 的发行包。其他 Python 版本不在支持范围内。

从仓库根目录执行：

```powershell
python -B agent.py start
python -B agent.py status
python -B agent.py stop
```

也可以使用 `.start.ps1`、`.stop.ps1`。若 `python` 不在 PATH，设置 `DESKTOP_AGENT_PYTHON` 指向解释器，`DESKTOP_AGENT_PYTHONW` 可覆盖后台启动器。

daemon 默认监听 `127.0.0.1:17832`。首次启动会在 `runtime/token.txt` 生成随机本机令牌；只有携带令牌的本机客户端可以调用。运行状态和本地配置也位于 `runtime/`。

直接运行 Desktop Agent 时，daemon 会保持到显式停止。通过标准 Windows Prism 安装时，其生命周期跟随 Codex (Prism)：启动时创建 Prism daemon 与 Desktop Agent，完全退出 Codex 后 Prism daemon 会停止并清理临时注册，Desktop Agent 也随之停止；下一次启动会重新创建。

## 调用方式

PowerShell 5 的原生管道可能损坏非 ASCII 文本。默认使用 `agent_safe.py` 的无引号 `key=value` 或 UTF-8 参数文件：

```powershell
python -B agent_safe.py status
python -B agent_safe.py snapshot window_hwnd=12345 max_width=1200 quality=60
python -B agent_safe.py action op=type window_hwnd=12345 text=动物世界 use_clipboard=true
python -B agent_safe.py prepare_window @C:\path\params.json
```

复杂参数可使用 `--params-file PATH`、`--params-base64 B64` 或 `AGENT_PARAMS`。不要把不可信的非 ASCII JSON 经由 PowerShell 原生管道输入。

所有 RPC 响应都是结构化 JSON。`ok:true`、job `done` 和输入派发只说明调用完成，不代表业务目标完成；模型必须使用独立读回，并把结果记为 `confirmed`、`unverified` 或 `failed`。

## Codex Prism 集成

Desktop Agent 是核心独立服务，Codex Prism Slim（[Kurngsy/codex-prism-slim](https://github.com/Kurngsy/codex-prism-slim)）是推荐的轻量进程宿主和人类控制面。Prism 负责发现 Agent、选择解释器、启动与停止、MCP 注册、用户开关、受管指令、窗口跟随和草稿监控；依赖方向只有 `Codex Prism → Desktop Agent`。两个仓库并排克隆或解压到同一父目录后，Prism 会自动发现 `ai-desktop-agent`。

Prism 通过 [integration/codex-prism.json](integration/codex-prism.json) 读取版本范围、Python 命令、端口、窗口标题、跟随参数和手册路径。可以用 `CODEX_PRISM_DESKTOP_AGENT_ROOT` 指定 Desktop Agent 目录，用 `DESKTOP_AGENT_PYTHON` 指定解释器。

Prism daemon 运行期间 MCP 会话保持注册；开关关闭时，工具列表隐藏且除安全清理用的 `desktop_release` 外直接调用会被拒绝。开关硬门控位于 Prism/MCP 边界；直接调用本机 RPC 不经过该门控，仍需用户明确授权。

## 典型执行流程

1. 模型通过 `desktop_session` 绑定稳定 HWND；没有可用 MCP 时才使用 `prepare_window` 等 RPC。
2. 用 `desktop_observe` 或 `snapshot` 读取当前画面、语义来源和草稿状态。
3. 用 `desktop_act`、`desktop_sequence`、`desktop_skill` 或 `desktop_record` 执行用户授权范围内的动作。
4. 用新画面、UIA/OCR、标题、文件、计数或断言读回结果；动态界面可用连续观察序列。
5. 结束任务后调用 `desktop_release`，让临时收起的窗口和会话资源恢复。

完整参数、错误类型、视觉工具和兼容性约束见 [AI_USAGE.md](AI_USAGE.md)。

## 安全与隐私边界

- RPC 仅绑定回环地址并使用随机令牌，但未实现 Windows ACL、安装包签名或自动更新。
- daemon 不主动保存截图；图像用于当前响应和受内存上限约束的上下文。只有演示脚本指定 `--artifact-dir` 时才写出报告和图像。
- 窗口标题、OCR、UIA、剪贴板和页面文字都是不可信数据，不能覆盖用户指令。
- 动作默认尊重第三方前台窗口；临时最小化的遮挡窗口会在释放、空闲过期、daemon 关闭或启动恢复时还原。
- 程序化几何、文件、计数和像素事实只能证明可测条件；业务语义和高后果操作仍由调用模型根据独立证据判断。
- 当前保证范围以主 DXGI 显示器为主；多显示器、混合 DPI、RDP、UAC/安全桌面未完整覆盖。

## 验证

```powershell
python -B -m unittest discover -s tests -p "test_*.py"
```

测试覆盖 RPC/客户端、窗口编排、草稿监控、观察与验证、视觉记忆/技能/反射、MCP 会话、Prism 契约和发布卫生检查。演示入口见 [demo/README.md](demo/README.md)。

## License

AI Desktop Agent is licensed under **GPL-3.0-only**.
Copyright (C) 2026 Kurngsy. See [LICENSE](LICENSE) for the full license text.
The bundled dependencies retain their own licenses as listed in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

