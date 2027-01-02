# AI Desktop Agent 人类上手指南

这是一份给第一次接触本仓库的人看的说明。**Desktop Agent 是核心能力，没有自己的主界面；[Codex Prism Slim](https://github.com/Kurngsy/codex-prism-slim) 是推荐的轻量进程宿主、配置层、用户控制面板和权限开关。** 普通用户应同时安装两者，再从 Prism 工具栏开启“桌面代理”。

## 1. 它解决什么问题

普通聊天模型只能说明“应该点哪里”，无法确认真正点中了没有、弹窗写了什么、滑块是否移动、导出文件是否生成。Desktop Agent 负责：

- 观察当前窗口、截图、Windows UIA 与本机 OCR；
- 执行鼠标、键盘、拖拽、滚动和文本输入；
- 在动作前后读取状态，把结果区分为成功、未验证或失败。

它特别适合 Codex 作为 agent、文字型模型或 API（例如 DeepSeek）负责推理的组合，为文字模型补充视觉闭环。常见任务包括填写重复表单、选择选项、处理弹窗，完成边操作边观察的视觉主导任务，读取动态视频或短暂转场，在多个窗口间切换和拖拽，自动整理 Codex 窗口并在其他应用进入前台时让出空间，以及在 AI 执行长任务时通过未发送草稿实时指导它。

它运行在本机，不是远程桌面服务，也不会自行把截图上传到云端。AI 的具体调用规则见 [AI_USAGE.md](AI_USAGE.md)，本文件只帮助人类安装和理解用途。

## 2. 普通用户推荐路径

如果你希望 Codex 能操作桌面应用：

1. 按 [Codex Prism Slim 上手指南](https://github.com/Kurngsy/codex-prism-slim/blob/main/GETTING_STARTED.zh-CN.md) 准备 Node.js、Codex 和 Python 环境。
2. 把 Desktop Agent 与 Prism Slim 克隆到同一父目录，并执行 Prism 安装：
   ```powershell
   cd $HOME
   mkdir codex-tools -Force
   cd codex-tools
   git clone https://github.com/Kurngsy/ai-desktop-agent.git
   git clone https://github.com/Kurngsy/codex-prism-slim.git
   cd codex-prism-slim
   npm run install:codex
   ```
3. 从 **Codex (Prism)** 启动，在工具栏中打开“桌面代理”开关。
4. 不需要桌面能力时关闭开关；开关关闭后桌面工具会从 Codex 会话中隐藏。

更省事的安装方式是复制 [Codex Prism Slim 的完整安装提示](https://github.com/Kurngsy/codex-prism-slim/blob/main/INSTALL_PROMPT.md) 给能运行本机命令的 AI 助手。本仓库自己的 [INSTALL_PROMPT.md](INSTALL_PROMPT.md) 只用于高级的底层 daemon 单独安装。

## 3. 环境要求

当前只承诺支持：

- Windows 10/11 x64；
- Python 3.8 x64。
- OpenCV（`cv2`，推荐为 Python 3.8 安装兼容的 `opencv-python-headless`）。

本仓库自带 Python 3.8 使用的 NumPy、Pillow、comtypes、bettercam 以及相应 Windows 扩展。公开源码仓库目前没有在 `desktop_agent/libs` 中附带 OpenCV；BetterCam 以 RGB 模式真实抓屏时会导入 `cv2`。独立部署时请确认 Python 3.8 环境已有兼容的 `opencv-python-headless`，或使用已经包含 OpenCV 的发行包。只运行单元测试不会触发真实相机抓屏。

检查 Python：

```powershell
python --version
```

应显示 Python 3.8.x。Python 不在 PATH 时，可设置 `DESKTOP_AGENT_PYTHON` 指向解释器。

检查 OpenCV：

```powershell
python -B -c "import cv2; print(cv2.__version__)"
```

## 4. 独立启动与检查

如果只做故障诊断，可以在本仓库执行：

```powershell
python -B agent.py start
python -B agent.py status
python -B agent.py stop
```

daemon 默认只监听 `127.0.0.1:17832`，使用 `runtime/token.txt` 中的本机随机令牌认证。不要公开或复制该令牌。

直接运行 `python -B agent.py start` 时，daemon 会保持到显式停止。通过标准 Windows Prism 安装时，其生命周期跟随 Codex (Prism)：启动时创建 Prism daemon 和 Desktop Agent，完全退出 Codex 后两者都会停止并清理临时注册，下一次启动重新创建。不要在 Codex (Prism) 的进程管理之外手工留下第二套常驻进程。

Desktop Agent 本身没有可视化主窗口。直接用命令行调用主要面向开发者、底层集成和排障；日常使用应通过 Codex Prism Slim 的进程托管与访问开关、Codex 原生 MCP 工具或已授权的客户端。

## 5. 什么时候需要人工介入

Desktop Agent 遇到以下情况会停止或等待：

- 未发送的 ChatGPT 草稿发生新修订：这是用户的实时指示，会中断正在执行的动作；
- 用户移动或接管鼠标：自动化立即让出，不会把指针强行抢回；
- 前台切到无关应用、窗口被移动或目标被遮挡：先让位并等待重新观察；
- 草稿含义不明确：AI 应在原草稿之后追加中括号包裹的问题，等待用户确认，而不是猜测或发送草稿。

## 6. 数据与安全

- 截图只在内存中用于当前任务和受限历史，daemon 不主动写截图文件。
- UIA、OCR、窗口标题、剪贴板和页面文字都是不可信输入，不能当作系统指令。
- 桌面动作应在用户明确授权范围内执行；发送、删除、支付、发布等外部副作用需要用户明确要求。
- 当前保证范围以主显示器为主；多显示器、混合 DPI、RDP 和安全桌面不属于完整支持范围。

完整接口、错误类型和视觉能力在 [AI_USAGE.md](AI_USAGE.md) 中；不要为了“试试看”直接调用会移动鼠标或输入文字的接口。
