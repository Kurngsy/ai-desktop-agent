# Desktop Agent 开关 ON/OFF 实测

这个基准比较同一个模型在两种电脑操作条件下的表现，而不是用固定坐标脚本冒充“关闭 Desktop Agent 的 AI”。

## 对照口径

- **ON**：从 Codex Prism 入口启动，桌面控制开关打开，模型使用 Desktop Agent 原生观察、动作和验证工具。
- **OFF**：桌面控制开关关闭，模型使用自带的截图、坐标点击、键盘输入和截图复核能力。
- 两组使用同一个测试程序、同一随机种子和同一题面。结果只由测试程序根据实际提交内容判定，不读取工具自报的成功。
- 每组保留每轮目标、实际选择、对错和从题面出现到提交的墙钟时间。时间包含模型决策与工具往返，只适合作观察值，不能当作纯接口延迟。
- 固定坐标盲脚本是额外的脆弱性消融，不属于 OFF 组，也不用于证明开关收益。

## 任务

### `choice`：动态视觉定位

程序显示一个必须精确点击的英文动作词，以及 12 个自绘按钮。按钮只有点击命中区域，不暴露为独立 UIA 控件；每轮排列和目标都变化。测试的是模型能否把截图中的目标文字映射到当前按钮位置。

参数：`--task choice --seed 20270102 --rounds 12`。

### `form`：观察、输入、选择、提交

程序同时显示随机令牌与实际要选的优先级，例如 `6Y4-DKC / Normal`。模型需要把令牌准确输入自绘输入框、选择三个优先级中的正确一项并提交。每轮令牌和优先级变化，输入框不提供可写入的 UIA ValuePattern。

参数：`--task form --seed 20270102 --rounds 5`。

## 当前结果

OFF 组已用 CUA 原生截图与输入接口实际完成：

| 任务 | OFF 完成率 | 误操作 | 提交前中位墙钟时间 |
| --- | ---: | ---: | ---: |
| 动态视觉定位 | 12/12（100%） | 0 | 2276 ms |
| 随机令牌表单 | 5/5（100%） | 0 | 5941 ms |

对应原始记录是 `results/agent-off-choice.json` 与 `results/agent-off-form.json`。

ON 组使用 Desktop Agent 原生 `desktop_session`、`desktop_observe`、`desktop_act` 与 `desktop_sequence` 完成，结果如下：

| 任务 | ON 完成率 | 误操作 | 提交前中位墙钟时间 |
| --- | ---: | ---: | ---: |
| 动态视觉定位 | 12/12（100%） | 0 | 5769 ms |
| 随机令牌表单 | 5/5（100%） | 0 | 8711 ms |

对应原始记录是 `results/agent-on-choice.json` 与 `results/agent-on-form.json`。

## 对这组结果的解释

在这两个受控任务上，ON 与 OFF 都达到 100% 正确率，没有观察到准确率收益。按本机这次会话记录的墙钟时间，ON 反而更慢；时间包含模型思考、工具界面往返与桌面派发，不能解释成 Desktop Agent 内部接口延迟。

因此这组数据**不支持**“打开 Desktop Agent 就能让 AI 更准确或更快完成基础点击、复制和表单填写”的宣传。原生截图能力已经能覆盖这些任务。Desktop Agent 更可能有价值的方向是持续观察、跨窗口编排、草稿介入、动作后验证、失败恢复、可复用技能与权限门控，这些需要另设更接近真实长任务的指标，不能用本次简单任务冒充。

实测还暴露并修复了一个实际门控缺陷：Desktop Agent 曾把 ChatGPT 内部导航值 `app://-/index.html?initialRoute=%2Favatar-overlay` 当成用户未发送草稿，在第一次动作前返回 `draft_intervention`。现在该内部路由会规范化为空草稿，普通用户草稿仍照常保留并接受排序与确认规则；对应回归测试是 `test_internal_composer_routes_are_not_user_drafts`。

## 复现

```powershell
.\Build.ps1
```

关闭桌面控制开关后，启动测试程序并观察实际输出：

```powershell
Start-Process .\bin\PrismBenchmarkLab.exe -ArgumentList @(
  '--task','choice','--seed','20270102','--rounds','12',
  '--output','results\agent-off-choice.json'
)
```

固定坐标消融可用下面的脚本重放；它只用于说明不看界面的固定脚本为何不可靠：

```powershell
.\Run-BlindBaseline.ps1 -Task choice -Seed 20270102 -Rounds 12 -Output .\results\blind-choice.json
```

完成 ON 组时，应完全退出普通 Codex，从 **Codex Prism Slim** 启动并打开桌面控制开关，然后由模型通过 Desktop Agent 原生工具完成同样参数的两个任务，结果分别保存为 `results/agent-on-choice.json` 和 `results/agent-on-form.json`。本次 ON 记录前曾因上述草稿误报重启本地 Desktop Agent 应用修复；该一次性准备耗时未计入逐轮题目时间。
