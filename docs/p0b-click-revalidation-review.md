# UIA 点击重校验评审与残余风险

> 状态（2026-12-29）：本文件记录**已接线保护**、**未实现保护**与**待验证风险**。
> 不把缓存原型当成生产缓存，也不把单元测试当成真实应用成功率。

## 1. 已接线的保护

| 场景 | 当前行为 | 回归证据 |
|---|---|---|
| selector 目标在扫描后移动 | 真点击前重新解析活体 wrapper，并现读矩形 | `tests/test_selector_coords.py` |
| selector 目标消失 | `click_element` 返回失败，`click_by_selector` 抛出，不点击旧坐标 | `tests/test_selector_coords.py` |
| raw `--x/--y` 命中某元素 | 元素只进信任门控，点击仍使用 raw 绝对坐标 | `tests/test_cli_output_contract.py` |
| `auto + right/double` | 跳过 `invoke/message`，直接选择物理 `pixel` 分支 | `tests/test_uia_ladder.py` |
| `invoke/message + right/double` | 返回 `NO_SEMANTIC_PATH`，不静默改成左键 | `tests/test_uia_ladder.py` |
| `foreground` 置前失败 | 返回 `BACKGROUND_UNAVAILABLE`，不调用 `click_xy` | `tests/test_uia_ladder.py` |
| 指针明确没有到达目标点 | 底层 `click_xy` 不发按键，回执为 `INPUT_UNAVAILABLE` | `tests/test_uia_ladder.py` |
| 调用已尝试但落点不可确认 | 回执为 `INPUT_UNCONFIRMED`，不宣称未发送 | `tests/test_uia_ladder.py`、`tests/test_cli_output_contract.py`、`tests/test_mcp_act_tools.py` |
| 光标复位 | `--return-to-origin` 保存并在动作后恢复原坐标 | CLI 路径已接线；真实指针测试待补 |
| MCP 旧坐标字段 | `center/screen_point` 保持绝对屏幕坐标，新增 `local_center` 表达窗口内坐标 | `tests/test_mcp_act_tools.py`、`tests/test_uia_ladder.py` |

## 2. 当前点击链

```text
CLI selector:
  detect_elements(snapshot)
    -> require exactly one match
    -> click_element(automation_id/name/control_type, method)
       -> _resolve_wrapper(live)
       -> read live rectangle
       -> compute absolute screen_point
       -> invoke/message OR pixel/foreground
       -> report absolute center/screen_point + local_center

CLI raw coordinates:
  detect_elements only for trust context
    -> click_xy(raw x, raw y) verbatim
```

Backend/MCP compatibility: `center` stays absolute screen pixels,
`local_center` is the fresh window-relative point, and `screen_point` is
the absolute point sent to the pointer. The CLI selector summary uses
`local_center` for its historical `center` field.

`openeyes/backends/uia_cache.py::revalidate` 是独立原型，生产链当前不调用它。

## 3. 仍然存在的风险

### 3.1 同名无 `automation_id` 控件可能重绑定

活体解析会再次要求当前条件只命中一个控件，但没有 `automation_id` 时并无 runtime id
或父链等稳定身份可证明它仍是初始扫描的同一实例。若唯一匹配的控件实例被替换为同名、
同类型且尺寸相近的控件，仍可能无法识别重绑定。

- 属性：**源码推断 + 待验证**。
- 当前缓解：优先使用 `automation_id`；没有 ID 时记录为残余风险。
- 未实现：runtime id、UIA handle、parent chain 的稳定身份比对。
- 验收：构建“两个同名按钮互换顺序”的 fake wrapper 与真实 WebView2 夹具，证明
  系统会拒绝重绑定或明确标记。

### 3.2 点击点只做窗口级遮挡检查

物理按下前会要求目标窗口仍在前台，并用 `WindowFromPoint` 检查点击点的根窗口仍属于
目标窗口。当前没有调用 UIA `ElementFromPoint` 校验“该像素下仍是同一个控件”；同窗口
浮层、下拉框或 tooltip 仍可能吞掉点击。

- 属性：**窗口级检查已接线，控件级 hit-test 未实现**。
- 验收：做同窗口遮挡夹具，比较 UIA `ElementFromPoint`、窗口矩形与活体控件身份。

### 3.3 `target` 仍是初次扫描快照

CLI 顶层 `center` / `screen_point` 优先使用活体回执；`target` 字段仍保留初次匹配的
`Element.to_dict()`。元素移动时，同一 JSON 中可能出现“顶层 fresh 坐标”和
“target 内旧快照坐标”。

- 属性：**源码事实**。
- 当前用途：保留旧契约，便于审计“初扫命中了什么”。
- 语义：CLI selector 顶层 `center` 是 fresh window-relative；UIA/MCP
  backend 的 `center/screen_point` 是 fresh absolute，另有 `local_center`。
- 待定：下一版可增加 `matched_before_click` / `clicked_live`，在保持旧字段兼容的
  前提下明确两者语义；未拍板前不改字段名。

### 3.4 缓存原型尚未接入

未接入带来零性能收益，但也避免了未经验证的失效策略进入动作链。

- 无 TTL、命中率、失败率、p50/p95；
- 无生产回执字段；
- 无“缓存列表导致 agent 基于过期界面决策”的实测。

## 4. 回执与错误码

新增两个输入失败码：`INPUT_UNAVAILABLE` 表示指针明确未到达目标点，
因此没有发送按键；`INPUT_UNCONFIRMED` 表示点击调用在尝试后返回/抛异常，
但落点无法确认，按键可能已经发送。其他动作失败继续复用现有码：

| 码 | 含义 |
|---|---|
| `BACKGROUND_UNAVAILABLE` | 语义路径不可用，或不允许/无法取得前台 |
| `BUDGET_EXCEEDED` | 干扰预算耗尽 |
| `LEASE_TIMEOUT` | 未取得物理输入租约 |
| `NO_SEMANTIC_PATH` | 控件没有可用的无指针投递路径 |
| `INPUT_UNAVAILABLE` | 指针未落点，按键事件未发送 |
| `INPUT_UNCONFIRMED` | 点击调用已尝试，但无法确认落点/是否已发按键 |

## 5. 下一步验收

1. 对真实窗口跑 9 次以上基线：全树枚举、原生条件查找、selector 点击端到端。
2. 加 hit-test 和稳定身份夹具，先证明失败关闭，再讨论缓存。
3. 记录 `focus_before`、`resolved_at`、`click_at`、`landed`，验证顺序与时间差。
4. 对 raw 坐标、right/double、foreground 做真实前台 A/B，不只看 mock。
5. 若接入缓存，必须同时报告命中率、失效漏报、误拒绝与性能收益；任一项未测则缓存
   不进入生产默认路径。

## 6. 本轮自动化验证（2026-12-29）

- `ruff check .`：通过。
- `python -m pytest tests/ -q`：`1974 passed, 7 skipped`，183.76 秒，Python 3.11.5；
  使用临时 venv 的 `mcp 1.30.0`（符合项目 `mcp>=1,<2`）。
- `python examples/bom-sweep.py`：446 个文件均为 UTF-8、无 BOM。
- `python examples/mcp-stdio-probe.py`：通过，24 个 MCP 工具，动作探针保持 dry-run。
- 此处是自动化验证，不代表真实前台窗口、遮挡场景或真实指针动作已验收。
