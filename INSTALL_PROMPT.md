# 一键安装提示

**推荐普通用户使用 [Codex Prism Slim 的完整安装提示](https://github.com/Kurngsy/codex-prism-slim/blob/main/INSTALL_PROMPT.md)。** Desktop Agent 是核心能力，Prism Slim 是推荐的轻量进程宿主、配置层、控制面板和访问开关。

下面这段仅用于高级的底层 daemon 单独部署，不安装 Prism 控制环境。

```text
请在本机安装 AI Desktop Agent。这是一次已获用户授权的安装任务，按以下要求直接执行并验证：

1. 先检查环境。只支持 Windows 10/11 x64、Python 3.8 x64 和 OpenCV（cv2）。执行 python --version 和 python -B -c "import cv2; print(cv2.__version__)" 确认；如果缺少运行环境、cv2 无法导入或版本不符，停止安装并明确报告缺少什么，不要擅自降级或替换系统运行时。缺少 cv2 时提示用户为 Python 3.8 安装兼容的 opencv-python-headless。

2. 选择安装父目录。如果当前工作区已经包含 ai-desktop-agent，就使用现有目录；否则安装到 %USERPROFILE%\codex-tools\ai-desktop-agent。

3. 安装或更新公开仓库 https://github.com/Kurngsy/ai-desktop-agent.git ：
   - 目录不存在时优先用 git clone 获取 main 分支；没有 Git 时下载 https://github.com/Kurngsy/ai-desktop-agent/archive/refs/heads/main.zip 并解压为 ai-desktop-agent。
   - 目录已存在时，先确认 origin 指向上述 URL 且工作区干净，再用 git pull --ff-only 更新。
   - 遇到错误远端、脏工作区或同名冲突目录时停止，不要删除或覆盖用户文件。

4. 在 ai-desktop-agent 目录验证：
   - 执行：python -B agent.py --version
   - 执行完整测试：python -B -m unittest discover -s tests -p "test_*.py"
   - 确认输出版本为 1.0.3 且全部测试通过。

5. 启动并检查 daemon：
   - 执行：python -B agent.py start
   - 执行：python -B agent.py status
   - 确认返回的本机服务状态正常，不发送任何桌面输入，不关闭或修改用户正在使用的窗口。
   - 这个独立安装提示直接启动的 daemon 会保持到 agent.py stop、卸载或 Windows 注销/关机。通过标准 Windows Prism 安装时，Desktop Agent 的生命周期跟随 Codex (Prism)：启动时创建，完全退出 Codex 后随 Prism daemon 一起停止，下一次启动重新创建。不要同时保留两套同类桌面自动化进程。

6. 不要安装 Prism，不要修改 ~/.codex/AGENTS.md，也不要配置桌面控制开关。若用户之后需要 Prism，可再使用 Kurngsy/codex-prism-slim 仓库中的完整安装提示。

7. 只有命令成功且输出验证通过时才报告安装成功。最终用简短列表报告：安装路径、Git 提交或版本、测试结果、daemon 状态，以及任何失败或未验证项。若中间步骤失败，保留现有文件，说明失败步骤和下一步，不要声称完成。
```
