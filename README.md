# AI Desktop Agent

供其他 AI 直接执行的完整操作规范、RPC 模板、干扰分类和最佳参数见 [AI_USAGE.md](AI_USAGE.md)。
版本变化、代码强制策略以及 `0.6.0–0.9.0` 的视觉技能、反射器、证据回执与默认 Autopilot 见 [CHANGELOG.md](CHANGELOG.md)。

一个面向 AI 调用、无人工界面的 Windows 桌面辅助应用。它把 DXGI 捕获、Win32 鼠标键盘、异步任务、区域指纹监视和验证集中在一个当前用户常驻进程中，AI 通过本地结构化 RPC 使用，不再管理多个 PTY、拼接 Base64 分块或猜测 `ok:true`。

## 与 Codex Prism 的关系

Desktop Agent 是独立运行的服务；Codex Prism 是唯一提供用户开关、持久化状态、生命周期托管和“主动使用内部工具”指令的上层应用。依赖方向只有 `Codex Prism → Desktop Agent`，Desktop Agent 不导入 Prism 代码，也不反向控制 Prism。

双方通过 [integration/codex-prism.json](integration/codex-prism.json) 交换版本化契约：Python/端口、代理窗口标题、跟随参数和内部手册路径。Prism 只通过公开 CLI/RPC 启动、停止、配置跟随器和查询状态。`desktop-control` 不再注册到 `~/.codex/skills`；AI 使用入口由 Prism 写入的受管 `~/.codex/AGENTS.md` 指令块提供，关闭 Prism 或开关时由 Prism 撤销。

## 启动与停止

```powershell
cd F:\cc\ai-desktop-agent

F:\python38\python.exe -B agent.py start
F:\python38\python.exe -B agent.py status
F:\python38\python.exe -B agent.py stop
```

`start` 使用隐藏的 `pythonw.exe` 启动单个常驻 daemon，默认监听 `127.0.0.1:17832`。`runtime/token.txt` 保存随机本机认证令牌；只有带令牌的本机客户端可调用。运行状态和 PID 也位于 `runtime/`。

## 给 AI 的调用方式

客户端语法：

```text
agent.py <method> [JSON参数] [--stdin] [--params-file PATH] [--params-base64 B64] [--port N] [--timeout S]
agent.ps1 -Method <method> (-ParamsObject @{...} | -ParamsJson '<JSON>' | -ParamsFile PATH)
agent_safe.py <method> '<UTF-8 JSON对象>' [--port N] [--timeout S]
```

PowerShell 的原生管道会把非 ASCII 字节转成 `?`，双引号 JSON 作为原生命令行参数还可能被 PowerShell 5 剥掉引号。**PowerShell 默认使用 `agent_safe.py` 的无引号 `key=value` 语法**，无需 `.ps1` 执行策略，也不经过管道；复杂 JSON 可用 `@UTF8文件`。`agent.ps1` 仅在执行策略允许时可选；`--params-file`、`--params-base64` 和 `AGENT_PARAMS` 仍兼容。`--stdin` 只用于纯 ASCII 或已经写成 `\uXXXX` 的 JSON；不可信来源里的连续 `??` 会被拒绝为可能的管道乱码。

安全示例：

```powershell
& F:\python38\python.exe -B agent_safe.py action op=type window_hwnd=12345 text=动物世界 use_clipboard=true
```

纯 ASCII 参数仍可通过标准输入传入：

```powershell
$p = '{"region":[1210,0,1350,1050],"max_width":480,"quality":35}'
$p | & F:\python38\python.exe -B agent.py snapshot --stdin
```

所有响应都是单行 ASCII JSON（非 ASCII 字段用 `\uXXXX` 安全转义）；`--timeout` 控制 RPC 等待上限。客户端自身遇到无效 JSON、参数文件不可读或参数来源冲突时也返回结构化 JSON 错误和 `hint`，不再只输出 Python traceback。

 未发送草稿可由 daemon 常驻监控：`configure_draft_monitor` 配置目标聊天窗口与自适应轮询周期。活动请求、排队动作、活跃 watcher、`wait_draft` 调用方或未确认草稿存在时使用快速 `interval`（默认 `0.10` 秒）；完全空闲时退回 `idle_interval`（默认 `1.0` 秒），新活动会立即唤醒空闲采样。线程通过 UIA Property 30045 读取非密码编辑框，以递增值发布 `priority:1000` 的 `draft` 事件；`draft_status` 和 `wait_draft` 可读取当前值、轮询模式和当前周期或等待下一修订。配置写入 `runtime/draft_monitor.json`，重启自动恢复。新非空草稿尚未确认时，会实时中断正在进行的移动、拖拽、滚动、逐字输入、sleep、watcher 等待、`wait_ready` 和 batch 后续步骤，返回 `draft_intervention`、产生草稿时的 `checkpoint` 和停止位置。读取状态、事件或干预响应不会自动确认；吸收草稿后须用观察到的精确修订号调用 `acknowledge_draft`。

## 核心接口

### `status` / `ping`

返回应用 PID、运行时间、当前指针、前台窗口、任务和 watcher 状态。

### `snapshot`

```json
{"region":[1210,0,1350,1050],"max_width":480,"quality":35,"format":"JPEG"}
```

`snapshot` 默认把当前帧在内存中编码成 data URL 交给视觉模型，不写文件；默认 JPEG 只是传输格式，watcher 的数据路径完全不使用 JPEG。需要无损图像时传 `"format":"PNG"`；只读取指针、前台窗口和屏幕元数据时传 `"include_image":false`，此时不会抓取或编码图像。

 页面跳转、打开视频或滚动加载新内容后，加 `"wait_ready":true`。daemon 会在本地轮询并跳过黑屏、白屏、骨架屏和窗口内大块空播放器，只把筛选后的最终帧编码并返回；`snapshot.readiness.outcome` 为 `ready`、`stable_loading_candidate`、`unchanged_candidate` 或 `timed_out`。默认 `wait_timeout=4.0`、`poll_interval=0.12`、`min_ready_frames=2`、`ready_quiet_ms=250`、`stable_loading_grace=1.25`。最近一次同窗口、同 ROI 的普通快照会作为内存基线；有基线时，必须先观察到加载态或相对基线发生实质变化，静止旧页面会返回 `unchanged_candidate` 而不是 `ready`。

返回：

- `snapshot.image`：可直接交给视觉模型的 data URL；
- `snapshot.encoding`：`jpeg` / `png`，仅当包含图像时存在；
- `snapshot.storage:"memory_only"`；
- `snapshot.readiness`：启用 `wait_ready` 时给出最终状态、尝试次数、跳过帧数和测试指标；
- 图像与源桌面尺寸、region、时间；
- 当前 `cursor`：`x/y` 始终是屏幕绝对坐标（`space:"screen_px"`）；同时返回 `region_local`、`image`（存在图像时）和 `window_local`（目标窗口快照时），每层都带 `inside`，避免把绝对坐标误当成截图坐标；
- 完整 `foreground` 窗口信息（标题、PID、矩形、是否弹窗）；
- `screen` 信息；`file_written:false`。
- 可传 `"window_title_contains":"bilibili"` 自动使用该窗口当前矩形；更稳定的做法是先通过 `list_windows` 取得 `hwnd`，再传 `"window_hwnd":12345`。`window_hwnd` 优先于标题，因此窗口标题变化后仍能绑定同一窗口。若同时传 `region`，它会被解释为窗口内偏移 `[dx,dy,w,h]`。响应增加 `window_rect` 和 `target_window`。

`region` 和 `format` 可省略。观察请求与后台 watcher 共享同一捕获相机锁，不竞争 DXGI 设备。`include_image:false` 时不返回 `snapshot.image`。

## Visual Memory V2：纯测量、无 VLM 的常驻视觉层

`visual_start` 可以把一个窗口或屏幕区域设为常驻视觉世界。后台线程保存低分辨率场景历史、持续帧差异、运动、稳定时长、边缘、亮度和颜色测量，并给可追踪区域分配临时的 `V<n>` 编号。它不会生成“登录成功”“下载完成”等业务结论，也不会调用 VLM、OCR、对象检测器或网络推理；这些含义由调用它的 AI 自己判断并可用 `visual_annotate` 写回。

```powershell
& F:\python38\python.exe -B agent.py visual_start '{"window_title_contains":"记事本","interval_s":0.2,"idle_interval_s":1.0}'
& F:\python38\python.exe -B agent.py visual_brief '{"max_regions":12}'
& F:\python38\python.exe -B agent.py visual_inspect '{"region_id":"V3","max_width":720}'
```

`visual_brief` 返回紧凑文本事实；`visual_inspect` 仅在 AI 主动关注某个区域时返回内存中的裁剪图；`visual_diff` 可比较当前画面与之前的 `scene_rev`。`visual_annotate` 保存 AI 自己的区域解释，区域外观实质变化或消失时只发布一次 `visual_annotation_stale`，不会替 AI 重新解释。

`visual_watch_when` 接受由 AI 编写的低级条件表达式，可以组合稳定时间、变化版本、运动、亮度、边缘密度、RGB 距离、区域存在性和标注状态。它立即返回并在 daemon 内异步求值；满足或超时时通过现有 `events` 发布 `visual_condition`。需要同步等待时可用 `visual_wait`。完整语法、阈值和示例见 [AI_USAGE.md](AI_USAGE.md) 的 Visual Memory V2 一节。

0.6.0 新增本地视觉技能：AI 用 `visual_skill_define` 把视觉等待、按当前区域中心点击、标注、原始 action、sleep 和事件输出组合成有界步骤；`visual_skill_run` 异步运行整个技能，只进入和退出一趟执行/思考阶段。技能不调用模型，输入仍经过草稿、前台、干扰和串行化检查。详见 [AI_USAGE.md](AI_USAGE.md) 的 Local Visual Skills 小节。

0.7.0 新增本地视觉反射器：`visual_reflex_define` 把 AI 编写的条件绑定到一个已注册技能；条件从 false 变为 true 时 daemon 可自行启动该技能，支持一次性、冷却、单技能忙碌跳过和 world 重启自动重新布防。详见 [AI_USAGE.md](AI_USAGE.md) 的 Local Visual Reflexes 小节。

0.8.0 将证据等级固化为运行规则：含真实输入的技能默认必须在最后一次输入后声明 `visual_assert`，否则定义被拒绝；可选 `require_confirmation:false` 只能得到 `unverified`。每次运行都会生成带 SHA-256 的本地回执，明确记录 confirmed/unverified/failed、等级、输入遥测清洁度和成功后置条件。

0.9.0 默认启用 Visual Autopilot：workspace follower 选中右侧目标后自动启动低开销视觉世界并跟随目标切换；`snapshot`/`status` 自动附带紧凑场景摘要、标注与焦点区域，普通 AI 不需要主动学习视觉 RPC 就能获得视觉连续性。手工 `visual_start` 仍优先，Autopilot 也可随时关闭或调参。

可直接运行一条命令的端到端演示：

```powershell
cd F:\cc\ai-desktop-agent
F:\python38\python.exe -B demo\visual_skills_demo.py --artifact-dir F:\cc\ai-desktop-agent\demo-output
```

演示会在自绘、无可用按钮语义的 Tk 窗口中完成视觉识别、手工区域重标注、带证据的技能点击、3 秒稳定后的本地反射、双 SHA-256 回执、最终状态重标注、持久化视觉地图、主动焦点排序、时间线摘要和历史 contact sheet。脚本自动关闭窗口、撤销技能/反射/地图和视觉线程并恢复 stage 配置。详见 [demo/README.md](demo/README.md)。

这套视觉层不接管鼠标键盘，也不依赖 Prism 的 DOM。当前精简版 Prism 的顶部计时岛和底部用量胶囊会产生局部小变化，应按实际关注区域观察，不能把全窗口完全静止当成所有任务的前置条件。

### `action` / `wait`

`action` 默认立即返回 `job_id`，长动作期间 AI 可以继续推理；需要同步结果时可在参数中传 `"wait":true` 或 `"wait_ms":5000`。

RPC `action/act` 的每个任务自动运行 `execution_stage → 实际输入 → thinking_stage`。新任务首选 `prepare_window` 解析并绑定稳定 `hwnd`，它也会把目标/代理句柄写入 stage 配置；也可以继续手工 `configure_stage`。输入 batch 自动启用同一阶段编排，外部显式 `stage:false` 会被 `stage_required_for_action_batch` 拒绝。自动阶段遇到第三方前台窗口会返回 `deferred_reason:"external_foreground_active"`，不移动指针或抢焦点；目标首次即为全屏时保持全屏，目标之后被移到无效尺寸/位置时自动修复到配置的半屏。用户明确授权接管时，在单个 `action` 参数或 batch 顶层传 `allow_foreground_takeover:true`；该参数会同时传递到 execution 和 thinking 阶段。

```json
{"op":"move","x":1200,"y":700,"duration":0.6}
{"op":"click","x":1200,"y":700,"duration":0.25,"button":"left","count":1}
{"op":"scroll","steps":-8,"duration":0.7}
{"op":"drag","x1":100,"y1":200,"x2":500,"y2":300,"duration":0.8}
{"op":"key","combo":"ctrl+l"}
{"op":"type","text":"AI"}
{"op":"type","text":"动物","use_clipboard":true}
```

`scroll.duration` 现在表示整个滚轮动作的连续时长：daemon 把 `steps` 拆成逐格 120 单位的滚轮事件，并在时长内均匀发送。例如 `-10`、`0.4 s` 表示 10 个事件、约每 40 ms 一格。

对 Chromium/Electron 的中文输入框，如果直接 Unicode `SendInput` 显示为 `??`，使用 `use_clipboard:true` 通过剪贴板加 `Ctrl+V` 输入。

剪贴板输入采用事务：临时值请求排除 Windows 剪贴板历史/云同步，粘贴完成或被草稿中断后，在其他进程未改动剪贴板的情况下恢复原文本。原本只有图片或文件等非文本内容时，操作会在替换前以 `clipboard_non_text_content` 拒绝，避免静默丢失。

`move`/`click`/`scroll`/`drag` 还支持相对窗口坐标，并在 job 真正执行前一刻解析，因此可抵抗窗口移动、缩放和切换。推荐传 `window_hwnd` 稳定绑定窗口；`window_title_contains` 仍受支持：

```json
{"op":"click","window_title_contains":"bilibili","x_from_right":-438,"y_from_top":44,"duration":0.15}
{"op":"move","window_title_contains":"bilibili","fx":0.5,"fy":0.5,"duration":0.4}
```

点击应优先选择目标主体偏中的稳定区域，避开边缘、角点和文字角落。普通点击不需要精确计算几何中心；`center_of:[left,top,right,bottom]` 是可选便捷写法，适合小图标或已有明确包围框的情况，由 daemon 代算中心。带 `window_hwnd` 时默认是窗口相对坐标，否则是屏幕坐标。

支持 `x_from_left`、`x_from_right`、`y_from_top`、`y_from_bottom`，以及相对窗口宽高的比例 `fx`/`fy`。

拖拽的两个端点可分别写为 `x1_from_left`/`y1_from_top`、`x2_from_right`/`y2_from_bottom`，或比例 `fx1`/`fy1`、`fx2`/`fy2`。

动作参数在创建 job 前会校验。缺少坐标、`scroll.steps`、`key.combo` 或 `type.text` 时，立即返回带 `kind:"missing_coordinates"` 或 `kind:"missing_parameter"` 的结构化错误，不会创建无效 job。

动作级自动置前已移除：带 `window_title_contains` 或 `window_hwnd` 的动作要求该窗口在动作开始前已经处于前台，否则返回 `ExternalInterferenceError(kind=foreground_not_target)`，不会改变用户视图。显式 `activate_window` RPC 仍保留给调用方主动选择使用。

`arrange_window` 可在不改变前台的情况下把窗口排入工作区，适合任务开始时把被移动或越界的窗口恢复到无遮挡区域：

```json
{"title_contains":"bilibili","layout":"right_half","gap":0}
```

`arrange_window` 不发送鼠标输入、不抢焦点；如果应用最小宽度大于半屏，会按实际尺寸二次移动，保证右边缘不超出工作区。

正常任务优先调用高层 `prepare_window`，它组合了窗口解析、唯一性检查、当前布局分类、前景/遮挡判断、无激活恢复与排布：

```json
{"window_hwnd":2689920,"agent_hwnd":111111,"preferred_layout":"right_half","focus":false}
```

- 已是有效左/右半屏或全屏时默认保持；居中、过小、越界或部分移出工作区时选择布局。
- 目标上方的其他可见窗口会按半屏重叠率标记占用。只要绑定了代理窗口并要求两块铺满屏幕，左右两半都属于必需空间；任一半被外部窗口占用时返回 `deferred:true`，不会为了补满另一端去覆盖人的窗口。
- 标题匹配到多个窗口时返回 `window_match_ambiguous`；先用 `list_windows` 取得 `window_hwnd`。
- 结果包含 `chosen_layout`、`layout_before/layout_after`、`occupancy`、`obstacles`、`foreground_before`、`arrangement` 和可选 `focus`；绑定后可省略匹配器再次查询 `window_status`。
- `focus_window` 默认只点击经过 `WindowFromPoint` 验证的标题栏安全点；第三方窗口占前台时让位。`activate_window` 仅作为显式强制切换的低层诊断入口。

如果目标窗口不在前台但某个点击点实际可见，可对 `click` 使用 `focus_if_visible:true`。daemon 用 `WindowFromPoint + GetAncestor` 校验该点最上层根窗口确实是目标窗口，再发送普通点击让系统自然聚焦；若该点被其他窗口覆盖则返回 `ExternalInterferenceError(kind=target_obscured_at_point)`。它不会调用 `SetForegroundWindow`。

滚动还支持前置 ROI 约束：

```json
{"op":"scroll","window_title_contains":"bilibili","steps":-8,"duration":0.3,"require_cursor_in_window":true,"cursor_region":[400,220,300,350]}
```

`cursor_region` 默认按目标窗口相对坐标解释。动作开始前若指针不在窗口或 ROI 内，会返回 `ExternalInterferenceError(kind=pointer_outside_window_before_scroll/pointer_outside_region_before_scroll)`，不发送滚轮事件。

每个 `move`/`click` 结果带 `motion_telemetry`：期望轨迹、实际采样偏差、最终偏差、监测尾段和 `external_pointer_interference`。`click` 在移动后若指针偏离目标或目标窗口发生平移/缩放/失焦，会抑制点击并返回 `ExternalInterferenceError`。`scroll` 在滚动期间指针偏离内容区时同样标记污染并中止。watcher 在 agent 空闲时会发布 `interference(idle_pointer_motion|idle_foreground_change)` 事件。

```powershell
$p = '{"job_id":"job-1","timeout":5}'
$p | & F:\python38\python.exe -B agent.py wait --stdin
```

Job 结果包含最终 `position_after`、耗时和底层操作结果。`ok:true` 只表示输入被派发，页面是否达到目标仍应使用 watcher 或最终快照确认。

### 窗口操作

```json
{"method":"list_windows"}
{"title_contains":"bilibili"}
```

`activate_window` 会恢复并切到匹配窗口，返回目标窗口、切换后的真实前台窗口及是否成功。支持 `window_hwnd`/`hwnd`、`title_contains`、`exact_title` 或 `pid`。

`arrange_window` 会先在不激活窗口的前提下把最大化窗口恢复到普通状态，再用 `SetWindowPos` 把窗口排入工作区，不发送鼠标输入、不改变 Z 序、不抢前台：

```json
{"title_contains":"bilibili","layout":"right_half","gap":0}
{"title_contains":"bilibili","layout":"left_half"}
{"title_contains":"bilibili","layout":"full"}
```

适合在任务开始时把一个已被移动、缩放或最大化的窗口放回右半屏，避免它在屏幕外或被布局遮挡。返回 `rect_before`、`rect_after`、工作区、`placement_effective`、`maximized_restore`、前后前台句柄、是否改变前台和最终窗口信息。只有实际矩形满足布局时 `ok` 才为 `true`。

阶段编排中的 split 布局把两个窗口当作工作区的完整二分：右半屏目标 `[left,right]` 对应 ChatGPT 左补集 `[work.left,left]`；左半屏目标对应 ChatGPT 右补集 `[target.right,work.right]`。因此标准右半屏 `[1280,2560]` 对应 ChatGPT `[0,1280]`，被应用最小宽度撑宽的 `[1210,2560]` 对应 ChatGPT `[0,1210]`；目标在左半屏时 ChatGPT 放到右半屏，不再允许重叠。

排布代理前会先解除其最大化/最小化状态，完成后最多重试两次。`execution_stage` 和 `thinking_stage` 的 `split_fit.observed_partition` 报告 `no_overlap`、`covered`、`coverage_ratio`、`horizontal_gap_px`、`overlap_px` 和 `uncovered_area_px`；只有横向最多 1px 边界容差且工作区覆盖率达到 99.9% 才算成功。只满足“不重叠”但有缝隙会返回失败。

长期运行且右侧应用会切换时，可启用常驻 `WorkspaceFollower`：

```json
{"agent_title_contains":"ChatGPT","interval":0.25,"stable_polls":2,"right_edge_tolerance":40}
```

调用方法为 `configure_workspace_follower`，状态通过 `workspace_follower_status` 或总 `status.workspace_follower` 查看，配置持久化到 `runtime/workspace_follower.json`。跟随器按 Z 序选择最上方的右侧贴边应用，绝不调整该应用的宽度；只在候选及其矩形连续稳定 `stable_polls` 次后，把 ChatGPT 调整为目标左边界之前的完整补集。右侧应用从 1483px 切到 1280px 时 ChatGPT 会自动从 1077px 扩到 1280px；切回时再自动缩回。`execution_stage`/`thinking_stage` 开始前也会同步一次当前右侧目标，避免等待后台轮询。

第三方应用进入真正的前台全屏时，跟随器进入 `mode:"fullscreen_small"`：严格只改 ChatGPT 为 stage 配置的小窗（默认 `610×750`、左下角）并以 `HWND_TOPMOST + SWP_NOACTIVATE` 显示，不抢全屏应用焦点。全屏退出或关闭后自动清除 topmost 并恢复 split。若用户主动点击小窗使 ChatGPT 获得焦点，跟随器不会反复抢回焦点，也不会因此错误退出全屏跟随。

窗口查找失败不再只返回一段字符串。响应中的 `error` 为 `WindowNotFoundError`，包含 `kind:"window_not_found"`、`details.visible_windows`（最多 20 个可见窗口的 `hwnd/title/pid/rect/foreground`）和 `hint`。AI 可据此直接改传新的 `window_hwnd`。

### 区域 watcher 与持续验证

Watcher 在后台按固定频率抓取 ROI，计算 16×10 模糊灰度指纹、均值、帧间变化与指针位置。默认周期为 0.1 秒，可在参数中覆盖。为避免调用方异常退出后持续占用相机和 CPU，daemon 最多同时保留 8 个 watcher，每个 watcher 默认在 300 秒后过期并自动移除；可用 `ttl_s` 覆盖，范围 0.05～86400 秒。过期会发布 `watch_expired` 事件，正在等待它的 `wait_watch` 返回 `error.kind:"watcher_expired"`。

`watch_start` 也支持窗口相对 ROI：传 `window_hwnd`（推荐）或 `window_title_contains` 后，`region:[dx,dy,w,h]` 会被解释为目标窗口矩形内的偏移。watcher 会绑定启动时的 `hwnd`，并在 `follow_window:true`（默认）时持续跟随窗口平移和缩放；每次物理 ROI 变化会发布 `watch_rebind` 事件。窗口被关闭、隐藏或最小化时，watcher 发布 `watch_error`，状态写入 `fatal_error` 并停止采样。

```json
{"region":[1400,700,140,110],"interval":0.2,"grid":[16,10],"emit_every":2}
```

窗口相对示例：

```json
{"window_hwnd":12345,"region":[400,220,300,350],"follow_window":true,"interval":0.05}
```

`watch_start` 和 `watch_status` 会同时给出 `region`（当前物理屏幕坐标）、`window_relative_region`、`target_window`、`follow_window`、`window_binding_revision`、`ttl_s`、`remaining_ms` 和 `stopped_reason`。若需要把 ROI 固定在启动时的屏幕区域，传 `"follow_window":false`。

响应包含 `watch_id`，随后依次调用：

1. `watch_reference {"id":"watch-1"}`：保存当前 ROI 为参照。
2. `watch_verify {"id":"watch-1","enabled":true,"min_corr":0.45,"max_mae":24,"emit_every":2}`：持续计算 MAE、相关系数、相似度和 `match`。
3. `watch_status {"id":"watch-1"}`：读取最新完整状态和参照元数据。
4. `watch_stop {"id":"watch-1"}`：停止线程。

事件流使用 `events {"since":20,"timeout":1,"limit":500}` 增量读取。`wait_watch` 可等待条件：

```json
{"id":"watch-1","condition":"match","timeout":5}
{"id":"watch-1","condition":"mismatch","timeout":5}
{"id":"watch-1","condition":"motion_gt","threshold":8,"timeout":5}
{"id":"watch-1","condition":"mean_gt","threshold":100,"timeout":5}
```

Watcher 改变窗口相对 ROI 布局时，仍通过 `watch_stop` 后新建 watcher；窗口自身移动不需要重建。`wait_watch` 如遇 `fatal_error` 会立即返回 `ok:false` 和错误详情，不必等满超时。

### `batch`：一次 RPC 完成完整快速流程

`batch` 在 daemon 内顺序执行最多 100 个步骤，只有最终结果回到 AI，显著减少模型回合和 Python 客户端启动次数。支持 `action`、`sleep`、`snapshot`、`watch_*`、`wait_watch`、`activate_window` 等任意 RPC 方法；嵌套 `batch` 不允许。步骤可用 `"save":"w"` 保存结果，后续参数用 `"$w.watch_id"` 引用，省去拆分 RPC。

```json
{
  "stop_on_error": true,
  "steps": [
    {"method":"activate_window","params":{"title_contains":"bilibili"}},
    {"method":"watch_start","params":{"region":[1490,545,180,110],"interval":0.08,"emit_every":1},"save":"w"},
    {"method":"watch_reference","params":{"id":"$w.watch_id"}},
    {"method":"watch_verify","params":{"id":"$w.watch_id","enabled":true,"min_corr":0.45,"max_mae":24,"emit_every":1}},
    {"method":"action","params":{"op":"click","x":1580,"y":600,"duration":0.4,"wait":true,"wait_ms":3000}},
    {"method":"wait_watch","params":{"id":"$w.watch_id","condition":"mismatch","timeout":2.5}},
    {"method":"watch_stop","params":{"id":"$w.watch_id"}},
    {"method":"snapshot","params":{"region":[929,223,1577,823],"max_width":900,"quality":52,"wait_ready":true,"wait_timeout":4.0}}
  ]
}
```

读取步骤结果时使用 `results[i].result`。每个步骤还可带顶层 `expect`，用点路径声明对 `result` 的可机械检查后置条件；普通值表示相等，对象形式支持 `$eq/$ne/$exists/$in/$contains/$gt/$gte/$lt/$lte`。所有条件按 AND 判定，并在任何步骤执行前完成结构校验。

```json
{
  "method": "snapshot",
  "params": {"window_hwnd": 2689920, "max_width": 850, "wait_ready": true},
  "expect": {
    "readiness.outcome": "ready",
    "readiness.timed_out": {"$exists": false}
  }
}
```

步骤成功且断言全部通过时，`results[i].verification.status` 为 `confirmed`；没有断言的普通成功步骤为 `unverified`；RPC 错误、`wait_watch.satisfied:false` 或断言失败为 `failed`。断言失败会计入 `failed_count` 并服从 `stop_on_error`。顶层 `verification` 汇总三类数量和最后一步状态：有任一失败时整批为 `failed`，无失败且最后一步确认为 `confirmed` 时整批才为 `confirmed`，否则为 `unverified`。证据预览会截断大字段，不重复嵌入截图 data URL；最终视觉语义仍由模型读取画面判断。

`wait_watch` 未满足条件、或某步 `ok:false` 时，若 `stop_on_error:true` 会立即中止并返回 `aborted:true`，避免在错误 UI 状态上继续动作；响应另含 `failed_count`。步骤抛出的窗口查找错误也会保留完整的 `kind/details/hint`。

## 典型 AI 工作流

1. `status` 确认前台窗口和指针；需要稳定绑定时调用 `list_windows` 保存目标 `hwnd`。
2. `snapshot` 看当前画面，必要时只需 ROI；使用 `cursor.region_local` / `cursor.image` 对齐截图坐标。
3. `action` 发出连续移动/滚动/点击，并立即继续推理或执行 `wait`。
4. 到达前建立 ROI watcher 并保存参照；到达后用 `wait_watch(match)` 检查落点像素，而不是依赖 `ok:true`。
5. 滚动/点击后使用 `wait_watch(mismatch)` 或 `motion_gt` 验证内容确实改变，再用 `snapshot(wait_ready=true)` 让 daemon 跳过加载帧并返回最终语义画面；检查 `readiness.outcome`。

## 当前边界

- 这是 AI-first 的无界面核心应用；没有人工托盘 UI、内置 OCR 或浏览器 DOM。`ui_tree` 提供可选的 Windows UIA 语义投影，但自绘画布仍由模型读取快照完成语义判断。
- 单 daemon 独占相机；多个 watcher 和快照串行共享相机锁。适合少量 ROI watcher，不适合几十个高频流。
- 本机回环 TCP 并带随机令牌，但未实现 Windows ACL、签名安装包或自动更新。
- 抓屏和自动排布仍以主 DXGI 显示器为边界；多显示器、不同 DPI、RDP 与 UAC/安全桌面不是当前保证范围。`policy_status` 会返回代码强制规则和这些语义/平台边界。
- 不保存截图文件。只有 `runtime/token.txt`、`runtime/daemon.pid` 和草稿监控配置等运行状态文件。截图仍会在内存中用于响应、近期上下文对照（最多 40 条）以及外部干扰错误；这些数据随 daemon 重启清空。

## 长期常驻保护

- 普通完成或失败的任务只保留最近 500 个；更早的记录按插入顺序清理，`status.job_retention.evicted_total` 记录累计清理数。
- 因外部干扰失败的任务保留 `context` 前后截图直到 daemon 重启，不参与普通任务淘汰；`status.job_retention.interference_retention` 固定报告 `until_restart`。
- 同时排队或运行的动作最多 64 个，超过时返回可重试的 `action_queue_full`，防止调用方失控时无限创建等待线程。
- 活跃 watcher 最多 8 个并默认 5 分钟自动过期，防止客户端中断后遗留抓屏线程。
- `status` 新增 `job_queue`、`job_retention`、`watcher_policy` 和 `runtime`，可直接观察待处理任务、清理计数、watcher 自动移除数和 Python 线程数。
- 草稿监控在真正空闲时降低到默认 1 秒，在执行请求、动作、watcher 验证或等待草稿时自动提升到默认 0.1 秒；`draft_monitor.polling_mode` 与 `current_interval` 显示实时状态。

