# OpenEyes Record - Spike

**Goal**: 让不支持图片（vision）的纯文本大模型也能驱动桌面 GUI 工作流。

**两条路径都保留**：

| 路径 | 范式参考 | 何时用 |
|---|---|---|
| **show, don''t prompt** | khvni/monkeybot, OS-Atlas PC-Agent-E | 用户能现场操作一遍 |
| **prompt, don''t show** | 腾讯 WorkBuddy「实践八」 | 用户描述需求就行 |

两条路径都产出**完全相同的 Trajectory JSONL**，下游 5 种 export / replay / DAG 全部复用。

## 包结构

```
openeyes_record/
├── __init__.py        # public API
├── event.py           # UIAEvent / InputEvent / Trajectory + JSONL I/O
├── recorder.py        # show 路径：Recorder.record_click / record_type / record_hotkey
├── replayer.py        # Replayer(dry_run=True)：把 Trajectory 翻译成 OpenEyes 调用计划
├── abstract.py        # merge_trajectories / to_natural_language / graph_to_natural_language
├── generator.py       # prompt 路径：generate_trajectory_from_prompt (real + mock backend)
├── prompt_template.py # SYSTEM + USER prompt 模板
└── export/
    ├── codex_skill.py     # 输出 Codex SKILL.md
    ├── action_receipt.py  # 输出 ai-action-trace-receipt-standard YAML
    └── opencua.py         # 输出 OpenCUA AgentNet 兼容 JSONL
examples/
├── demo_mock.py       # show 路径：FakeElement 跑完整链路
├── demo_prompt.py     # prompt 路径：自然语言 → Trajectory
└── demo_real.py       # show 路径 + 真实 OpenEyes + 真实 Edge 窗口
```

## 路径 A：show, don''t prompt

```python
from openeyes import find_window, detect_elements, click_by_selector
from openeyes_record import Recorder

rec = Recorder()
rec.start(name="rotate-anyvpn-server", app_name="AnyVPN")
wins = find_window(title_contains="AnyVPN")
hwnd = wins[0].hwnd

elems = detect_elements(hwnd, restore=True)
toggle = next(e for e in elems if e.automation_id == "ServerListToggle")
click_by_selector(hwnd, "automation_id=ServerListToggle", dry_run=False)
rec.record_click(hwnd, toggle, intent="Open the server list")
# ... 继续你的操作 ...
traj = rec.stop()
traj.save("trajectory.jsonl")
```

## 路径 B：prompt, don''t show

```python
from openeyes_record import generate_trajectory_from_prompt

traj = generate_trajectory_from_prompt(
    "Rotate AnyVPN to Hong Kong and reconnect.",
    app_name="AnyVPN",
    element_inventory=[...],   # 来自 openeyes.detect_elements 的快照
    backend="auto",             # auto = 真 LLM（有 key）或 mock（无 key）
    # backend="jev",            # TypeSafe JEV 选择 inventory；无 key 默认 FakeJev
)
traj.save("trajectory.jsonl")
```

`backend` 四个值：
- `"auto"`：有 `LLM_API_KEY` 就走真 LLM，没有就 fallback 到 mock
- `"real"`：强制真 LLM，没 key 抛 `LLMUnavailable`
- `"mock"`：永远用确定性模板
- `"jev"`：用 JEV 从 inventory 选择一个可执行目标；`TYPESAFE_API_KEY`
  存在时走 `/v1/systemone` 的 `choice` 协议，否则走 `FakeJevScorer`。
  置信度沿用 ACH FEAT-03：`>=0.85` ACT、`0.60~0.85` 标记
  `requires_review`、低于下限或落入 `0.30~0.70` 不确定带则返回空轨迹。

## 路径 C：show + prompt 混合（已实现 hybrid_generate）

- 用户操作一遍 → record 出 Trajectory
- `hybrid_generate(recorded, description)` 已实现：recorded trajectory 转自然语言 → LLM 合成增强轨迹；无 key fallback 到确定性 pass-through
- 支持 `few_shot=[traj1, traj2, ...]` 作为 LLM 上下文

这正是 PC-Agent-E 论文的核心配方：312 条人工轨迹 + Claude 3.7 合成 → 训出超 Claude 的 agent。

## 共享的下游

不管哪条路径产出 Trajectory，下游完全一致：

```python
from openeyes_record import Replayer, merge_trajectories, to_natural_language
from openeyes_record.export import (
    to_codex_skill, to_action_receipt, to_opencua_trajectory,
)

# dry-run 回放（不真发输入）
Replayer(dry_run=True).replay(traj).to_dict()

# 真实回放（真发输入 + 逐步骤校验）
Replayer(dry_run=False).replay(traj).to_dict()

# 多个 variant → DAG
graph = merge_trajectories([traj1, traj2, traj3])
graph.to_dot()                      # Graphviz 可视化
to_natural_language(traj)          # 纯文本 LLM 可读

# 五种格式输出
to_codex_skill(traj, description="...")            # SKILL.md
to_action_receipt(traj, human_prompt="...")        # ai-action-trace YAML
to_opencua_trajectory(traj)                        # OpenCUA AgentNet JSONL
traj.save("trajectory.jsonl")                      # 原生 JSONL
graph.to_dot()                                      # DAG DOT
```

## 回放验证：三态与 `--live`

回放有两档，区别只在**是否把输入真的发到桌面**：

| 方式 | 行为 | 每步 `status` | 副作用 |
|---|---|---|---|
| `eyes record replay <t.jsonl>`（默认） | 只生成 `actuate()` 计划 | `planned` | 无：不读桌面、不发输入、不校验 |
| `eyes record replay <t.jsonl> --live` | 真实发送输入并轮询期望 | `verified` / `unverified` / `failed` | 会驱动本机键鼠，会改变前台窗口内容 |
| MCP `record_replay`（`live` 缺省 `false`） | 同上两档，返回 `report.to_dict()` | 同上 | 只有 `live=true` 才真实执行 |
| `Replayer(dry_run=False)`（Python API） | 真实发送 + 校验 | 同上 | 同上 |

### 三态语义

- `verified`：轨迹里记录了可判定的期望（`meta.expect` / `meta.verify` /
  `meta.expect_window_title`），且该期望在动作前**不成立**、动作后**被观察到成立**。
- `unverified`：动作已投递，但没有可判定期望；或期望的读取设备不可用（
  `hwnd=0`、无元素过滤条件）；或期望在动作前**已经成立**——此时事后看到它成立
  不能证明是本动作造成的。
- `failed`：动作在超时内没能让期望成立，或根本没有可投递的路径
  （既无结构化 selector 又无 bbox 中心）、或投递本身抛错。

`skipped` 是计划阶段就识别出的未知动作，单独计数，不进入上面三态。

### 「未投递」与「投递了但效果未验证」是两件事

三态里的 `failed` 混着两种事实：一是**根本没送到**（目标窗口拒绝激活、没有可投递
路径、投递抛错，`sent=false`），二是**送到了但期望没成立**。为了不让窗口拒绝变成
「跑了但没效果」，`summary` 另带三个投递口径的计数：

| 字段 | 含义 |
|---|---|
| `delivered` | `sent=true` 的步数：输入确实投递出去 |
| `not_delivered` | 已执行但 `sent=false` 的步数（含激活被拒） |
| `refused_activation` | 激活尝试过且被拒的步数（`activation.ok is false`），这些步一律未投递 |

dry-run 下 `delivered` / `not_delivered` 为 `null`（什么都没尝试，不等于什么都没送到），
`refused_activation` 为 0。`refused_activation` 是 `not_delivered` 的子集，不是并列计数。

### 「已发送」不等于「已生效」

报告里每步有 `sent` 字段，它只表示**输入已投递**，不表示界面状态发生了改变：

- 投递成功但期望未成立 → `failed`，`sent` 仍为 `true`；
- 投递成功且没有期望可判 → `unverified`，`sent` 为 `true`；
- 期望在动作前就已成立 → `unverified`，`sent` 为 `true`（`preexisting=true`）。

因此 `summary.all_effect_verified` 只在「至少一个 verified，且 failed 与
unverified 都为 0」时为 `true`；dry-run 下该字段为 `null`（没有任何结论）。
录制器当前默认不写 `meta.expect`，所以录下来的轨迹直接 `--live` 回放通常是
`unverified`——要拿到 `verified`，录制时传入 `meta={"expect": {...}}`。

期望只在机器可复核时才成立：`window_title` / `app_name` / `pid` / `hwnd` 是
采集时上下文（回放开始时窗口通常已经在，标题「还在」证明不了任何事），
`intent` 是自然语言，`input_text` 只是按键内容（掩码框、焦点被抢、输入法都会
让「文本已输入」失真），这些都不作为期望。

### 一步只投一次输入（不可幂等动作的护栏）

回放走的是真实策略阶梯：先 UIA selector，再 bbox 中心。**投递失败的 rung 可以换
下一条**，但**已经投递成功的 rung 绝不重投**——打两遍字会把文本追加两遍，点两下
「提交」会提交两次。

| 情形 | 行为 |
|---|---|
| selector 投递失败（抛错） | 换到 bbox 再投一次；仍失败则该步 `sent=false` |
| selector 投递成功但期望未成立 | 不再投输入，只继续轮询期望；`paths` 只记真正投过的那条 |

由此每一步的输入**至多投递一次**，`sent=true` 即「输入已出进程一次」。
`attempts` 记的是这一轮试了几轮（投递 + 轮询），`paths` 记的是真正投出去的 rung，
所以已投递却在轮询的步会出现 `attempts` 大于 `len(paths)`。
`type` 的老护栏（重试只重新聚焦、不重复打字）仍然保留，由 `text_typed` 标记。

### 写法：把 expect 写进轨迹

录制时把期望放进该步的 `meta`，其余产物（JSONL / 5 种 export / DAG）不变：

```python
rec = Recorder()
rec.start(name="open-file-menu", app_name="Notepad")

# 期望 = 点完之后才出现的东西。清单里的名字要能在动作前被证明「不存在」，
# 否则只能算 unverified（见上文 preexisting 规则）。
rec.record_click(
    hwnd=hwnd, element=file_menu_item, window_title=win.title,
    intent="打开文件菜单",
    meta={"expect": {"element": {"name_contains": "保存"}, "timeout": 3.0}},
)

# 没有期望的动作：会投递，但只能报 unverified
rec.record_hotkey("esc", intent="关闭菜单")
traj = rec.stop()
traj.save("trajectory.jsonl")
```

可用的期望形状（`normalize_expectation` 归一化，无法证伪的 payload 一律
降级为 `unverified` 并写明原因）：

| payload | 等价含义 |
|---|---|
| `"保存"` | 元素名包含该字符串 |
| `{"element": {"name_contains": "保存", "control_type": "MenuItem"}}` | 带控件类型过滤 |
| `{"element": {...}, "present": False}` / `{"absent": True}` | 期望该元素**消失** |
| `{"window_title_contains": "*"}` | 窗口标题发生变化 |
| `meta={"expect_window_title": "*无标题 - 记事本"}` | 标题期望的简写 |
| `meta={"verify": ...}` | `expect` 的别名 |

`timeout` / `interval` / `retries` 写在 payload 里即只覆盖该步。

可跑样例：`python examples/record_demo_expect.py [--live] [--with-failure]`。
它先读一次真实窗口、点开一个菜单、用 Esc 复位，把「点开后新出现的名字」
写进 `meta.expect`，因此 `--live` 能拿到真的 `verified`；`--with-failure`
再追加一步不可能的期望，用来演示 `failed` 与退出码 1。

### 自动学出期望：让录制自带证据

手写 `meta.expect` 要求录制者事先知道「点完会出现什么」。若并不知道，可以让
Recorder 自己学：**动作前后各拍一次元素名快照，新出现的那个名字就是证据**。

```python
from openeyes.record import ExpectationLearner, Recorder

rec = Recorder()
rec.start(name="open-file-menu", app_name="Notepad")
rec.record_click(hwnd=hwnd, element=file_menu_item, intent="打开文件菜单")

# 拍前 → 动作 → 拍后，把新出现的名字写进该步 meta.expect
rec.expect_revealed(before_names, after_names)
traj = rec.stop()
```

驱动路径更省事——让学习器替你去点、去拍、去写：

```python
learner = ExpectationLearner(hwnd)                # 默认用 openeyes.detect_elements
expect = learner.learn_into(rec, lambda: click())  # 动作真跑一遍
```

学到的名字取自「动作前后名字集合的差」，所以它在动作前必然不成立——这正是回放
要的「动作前不成立、动作后被观测到」。没有任何名字新出现时，学习器返回 `None`
而不是猜一个：那一步就诚实地留在 `unverified`。已写过期望的步骤不会被覆盖。

| 入口 | 用途 |
|---|---|
| `element_names(elements)` | 元素列表 → 名字集合（吃 `Element` 或其 dict） |
| `revealed_names(before, after)` | 两份快照 → 新出现的名字（已排序） |
| `choose_expect(names)` | 在新出现的名字里挑最稳的一个（纯字母数字优先） |
| `learn_expectation(before, after)` | 两份快照 → 可判定的 `expect` payload（或 `None`） |
| `ExpectationLearner(hwnd)` | 拍快照、跑动作、算期望；元素列举器可注入，便于离线自测 |
| `Recorder.expect_revealed(before, after)` | 把学到的期望写进最近录的那一步 |

样例 `examples/record_demo_expect.py` 现在直接用这套库函数，不再自带一份拷贝。

### 下游产物带上学到的期望

学到的期望若只停在轨迹里，纯文本 LLM 看不到——而 LLM 恰恰是这些产物的读者。
故四种产物都带上它，各按其格式自身的规矩来：

| 产物 | 期望落在哪 | 依据 |
|---|---|---|
| Codex `SKILL.md` | 步骤表新增 `Expect` 列 | 纯文本，给 agent 读 |
| `to_natural_language` | 步骤下一行 `Expect: ...` | 纯文本，给 LLM 读 |
| OpenCUA AgentNet JSONL | 并入 `thought` | 上游把「对下一状态的预测」放在 CoT 文本里，不另造字段 |
| ai-action-trace YAML | 并入 `result.summary` | v0.5.0 每个对象都是 `additionalProperties: false`，无可加的槽位；`status` 枚举也无「已期望」一说，录制时结果本就是 `pending` |

措辞由回放器自己的归一化结果生成（`normalize_expectation`），所以文字说的与回放真正
会判的是同一件事：`name_contains` 是子串匹配、`control_type` 是全等、`present: false`
是「消失」而非「出现」。没有期望的步骤不留痕，也不猜。

### 前车之鉴：会「切换」的动作，回放需要它的前置状态

菜单栏、折叠面板这类控件是**开关**：开着时再点一下是关。录制阶段点开菜单、
学出期望（`meta.expect` = 「某个菜单项出现」），但录制收尾时菜单还开着；
回放再点同一个锚点，就变成了**把菜单关掉**——期望永远不成立，那一步只能报
`failed`，而输入明明送到了。

实测（Windows 11 新版记事本，`MenuItem '文件'`，2026-12-17）：

- 点一次「文件」→ 弹出菜单，主窗口的元素树里多出 15 个名字（含 `保存`/`打开`/`打印`）；
- 菜单开着时再点一次 → 菜单关闭（**toggle**，不是「再开一次」）；
- 单独按 `Esc` 也能关掉它；
- 所以「学完 → 直接回放」会必然失败，而**先把菜单关掉再回放**则是
  `0: verified / 1: unverified / 0 failed`。

`examples/record_demo_expect.py` 因此多了一步 `_ensure_revealed_gone()`：
用学习阶段自己学到的名字判断菜单是否还开着，若还开着就再点一次锚点把它关掉，
然后才回放。

更深一层：**回放器目前只检查「期望在动作前不成立」（preexisting），并不保证
动作的前置状态成立**。对开关类动作，这两者不是一回事——这正是下一步该补的
契约。

### 前车之鉴：`--live` 的输入只到前台窗口

`click_selector` / `click_xy` 走的是真实鼠标坐标，**不会先把目标窗口提到
前台**（`restore_window` 有意用 `SW_SHOWNOACTIVATE`，不抢焦点）。所以当
目标窗口在后台时，点击会落到前台那个窗口上，期望自然不成立，回放报
`failed`——这是「输入没送到」，不是「界面没变」。

实测同一份 3 步轨迹：

- 窗口在前台 → `0: verified / 1: unverified / 2: failed(deliberate)`，退出码 1；
- 窗口被抢到后台 → `0: failed / 1: unverified / 2: failed`，退出码 1。

要稳定复现 `verified`，用 opt-in 的 `--activate`：回放会在向每一步投递前把该步
的目标窗口激活到前台，**并且只在确认前台真的是它之后才发送输入**；激活失败
（如 `FOCUS_OCCLUDED`：标题栏落点被另一个窗口盖住）就不投递，该步直接标
`failed` 并写明原因，而不是把点击打给错误的窗口。

```powershell
eyes record replay trajectory.jsonl --live --activate          # 文本输出
eyes record replay trajectory.jsonl --live --activate --json   # 每步带 activation 回执
eyes focus --window <hwnd> --go                                # 手工只激活、不回放时
```

`activation` 回执（每步一个）包含 `ok` / `focused` / `foreground_before` /
`foreground_after` / `reason` / `error_code`，`reason=already-foreground`
表示目标已在前台、没有调用抢焦点原语（不扰动用户）。

文本输出（不加 `--json`）在每一步的 `index: status reason` 行下，**仅对激活
失败的步骤**再补一行 `activate hwnd=<hwnd> ok=False <error>`：状态行只有
「not activated」，看不出是哪个窗口拒绝，补这一行才能直接定位要恢复的窗口。
激活成功的步骤不补行——它的 `verified` / `unverified` 已经说明了结果。

- 默认关闭：它会抢焦点、会取消最小化（可见副作用），不想被动桌面时不要开。
- 每个 `hwnd` 每次回放只激活一次：逐步抢焦点会与用户的窗口操作打架。
- 不带 `--live` 的 `--activate` 被忽略（计划不发送任何输入，没有可激活的对象）。
- MCP 侧同名参数：`record_replay(..., live=true, activate=true)`。

实测（Notepad hwnd=23924796）：

- `--live --activate` → `0: verified / 1: unverified`，退出码 0，
  `activation.ok=true`（`reason=already-foreground`，未抢焦点）；
- 不开 `--activate` 且目标在后台 → `0: failed / 1: unverified`，`sent=true`、
  `last_observed` 为空——这就是「输入送到了别的窗口」的形态。


### CLI 退出码与输出

- 无 `failed` → `0`；有 `failed` → `1`（stderr 另打一行 `error: N of M steps failed`）；
  参数/文件错误仍由 click 返回 `2`。
- `--json` 在两种模式下都只把 `report.to_dict()` 打到 stdout，便于管道解析。
- 不带 `--json`：dry-run 保持原有计划输出；`--live` 逐步打印
  `index: status reason`，末两行分别为
  `N verified / N delivered, effect unverified / N failed` 与
  `delivery: N delivered / N not delivered (N activation refused)`（没有拒绝时不带括号）。
  第一行标出 `unverified` 是**已投递**、只是效果没被证明；第二行单独给出投递口径，
  这样「没送到」不会被读成「送到了没生效」。

### MCP

`record_replay(trajectory_path, live=false, activate=false, retries=2, timeout=2.0, interval=0.1)`
返回 `report.to_dict()` 外加 `ok`（无 failed 即为 `true`）与 `failed_steps`
（每个失败步骤的 `index` / `action` / `reason` / `error` / `activation`）。`actions[]` 原样保留，
（每个失败步骤的 `index` / `action` / `reason` / `error` / `activation` / `sent`）。`actions[]` 原样保留，
失败明细不会被摘要覆盖。参数错误与读不到文件时返回 `{"error": ..., "tool": "record_replay"}`。

`failed_steps[]` 每步的 `sent` 把两种 failed 分开：`sent=true` 是**已送达未生效**（输入已出进程，
效果没被观测到）；`sent=false` 是**从未送出**（如窗口拒绝激活，输入根本没发）。只看 `status=failed`
分不出这两者——前者未必无解，后者重试必然同样失败。

`activate` 契约：`live=false` 时强制不激活（dry-run 不会把任何窗口提到前台，`activation` 恒为 `null`）；
`live=true, activate=true` 时每个 `hwnd` 每次回放只激活一次，激活失败则该步 `sent=false` 并直接判 failed，
失败的 `activation` 回执（`{"ok": false, "hwnd": ...}`）随 `failed_steps[]` 返回，便于定位「没送到」的原因。

## 降低门槛的设计要点（适用于所有路径）

1. **不录截图**：Element schema 完全结构化（name / automation_id / control_type / hint / parent_chain / state），没有 pixel。
2. **可文本消费**：所有产物（trajectory JSONL / SKILL.md / action_trace YAML）都是纯文本，**纯文本 LLM 也能读懂、也能写出新轨迹**。
3. **回放不需要 vision**：Replayer 用 `click_by_selector(automation_id=...)` 直接命中 UIA 元素，不截图识别坐标。
4. **多源兼容**：同一个 trajectory 可以输出 Codex skill / ai-action-trace / OpenCUA 三种下游格式。
5. **DAG 抽象自动去重**：录同一任务 3 次（不同元素名 / 不同 hotkey），`merge_trajectories` 自动生成 happy path + 备选分支。

## 已参考的开源项目

| 项目 | 用法 |
|---|---|
| `khvni/monkeybot` (★0) | show 路径范式，「show, don''t prompt」 |
| 腾讯 WorkBuddy「实践八」| prompt 路径范式，「prompt, don''t show」 |
| `xlang-ai/OpenCUA` (★833) | AgentNet 数据集 + AgentNetTool 标注工具 |
| `xlang-ai/PC-Agent-E` | 312 轨迹 + AI 增强（arxiv:2505.13909） |
| `SamuraiWriter7/ai-action-trace-receipt-standard` (v0.5.0) | AI Action Trace Receipt 开放标准 |

## Spike 已验证

| Demo | 路径 | 状态 |
|---|---|---|
| `python examples/demo_mock.py` | show (FakeElement) | 跑通：7 步 / DAG 10 nodes / 5 种格式 |
| `python examples/demo_prompt.py` | prompt (mock backend) | 跑通：2 个 trajectory / DAG 8 nodes / 3 种格式 |
| `python examples/demo_real.py Edge` | show (真实 OpenEyes) | 跑通：真实 Edge 50 元素 / 5 步 trajectory |
| `python examples/record_demo_real.py Edge` + chrome bridge probe | 双路径 schema | 2026-09-22：真实 Edge 428 元素 / 5 步；bridge 语义合并后 Python `Trajectory.load` 与 JS `parseJSONL` 双向读取 5 步 |
| examples/record_edge_demo.js | 双路径 schema | 2026-09-22 Round 595：可复现 headless Edge 录制 example；5 个动作语义合并为 5 步，Python/JS 双向验证通过；无绝对路径依赖 |
| `LLM_API_KEY=... python examples/demo_prompt.py --real` | prompt (real backend) | 待用户配置 key 后跑 |
| `examples/verify_record_schema.py` | dual-source contract | Round 598: Python round-trip, Node bridge reparse, and JSON evidence report |

输出在 `examples/out/`：
- `trajectory.jsonl` (3.2 KB) — show mock 主产物
- `SKILL.md` (1.6 KB) — Codex skill
- `action_trace.yaml` (6.4 KB) — ai-action-trace
- `opencua.jsonl` (3.7 KB) — OpenCUA AgentNet
- `trajectory.dot` (2.1 KB) — DAG 可视化
- `trajectory_real.jsonl` (3.8 KB) — show 真实
- `SKILL_real.md` (1.7 KB) — 真实 SKILL
- `prompt_skill.md` (1.5 KB) — prompt 路径产物
- `prompt_action_trace.yaml` (6.3 KB)
- `prompt_opencua.jsonl` (3.6 KB)
