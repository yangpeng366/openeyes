# P0-B — UIA 活体点击重校验与缓存原型

> 状态（2026-12-29）：**点击安全路径已接线，树缓存未接线**。
>
> - 事实：selector 点击现在会重新解析 UIA 活体 wrapper，并在点击前读取当前矩形。
> - 事实：`--x/--y` 只借命中元素做信任门控，点击仍严格使用原始绝对坐标。
> - 事实：`foreground` 聚焦失败时不再继续点击；指针未到目标点时底层不发按键。
> - 原型：`openeyes/backends/uia_cache.py` 与 `tests/test_uia_cache.py` 存在，但生产
>   `detect_elements` / CLI / MCP 尚未接入，故**没有任何缓存提速结论**。
> - 未实现：控件级 UIA `ElementFromPoint` 命中校验、稳定 handle/runtime-id 身份比对、
>   生产失效事件接线与命中率统计。
> - 未实测：缓存命中延迟、失效漏报率、同名无 `automation_id` 控件的重绑定率。

本文只记录代码事实、已验证结果和明确待验证项。“100 倍优化”不是承诺。

## 1. 当前实现

### 1.1 selector 点击走活体坐标

`openeyes/core/selector.py::click_by_selector` 的流程是：

1. 首次 `detect_elements` 只用于匹配目标；
2. 真点击时把定位条件交给 `click_element`；
3. `openeyes/backends/uia.py::click_element` 通过 `_resolve_wrapper` 重新解析当前控件；
4. 读取活体 `element_info.rectangle`，计算 absolute `screen_point`；
5. 用当前窗口原点换算 window-relative `local_center`；`center` 与
   `screen_point` 继续保持绝对屏幕坐标，兼容既有调用方；
6. pixel/foreground 分支才把 fresh absolute point 交给 `click_xy`。

CLI selector 输出的顶层 `center` 取 fresh `local_center`；MCP 保留历史
absolute `center`，并额外给 `local_center` 与 `screen_point`，避免两个坐标
空间在同一字段名下漂移。

因此 `Element.center` 的旧快照不进入指针动作。selector 测试同时固定了“初扫目标”
和“真点击目标”可以不同，以及活体目标消失时 fail-closed。

### 1.2 raw 坐标不重新解析

CLI 仍会读取点击点下的元素来做 prompt-injection 信任门控，但该元素只用于
`authorize_action`。`--x/--y` 的点击结果始终是原始绝对坐标，不转换成元素中心，
也不叠加窗口原点。回归测试：
`tests/test_cli_output_contract.py::test_raw_coordinates_ignore_a_matching_element`。

### 1.3 手势不再静默降级

- `auto + right/double` 跳过 `invoke/message`，强制走物理 `pixel` 分支。
- `invoke/message + right/double` 在 backend 层返回 `NO_SEMANTIC_PATH`。
- `button/double` 原样传到 `click_xy`。
- 只有在预算允许或显式指定 `pixel/foreground` 时才触碰指针。

### 1.4 两个 fail-closed 边界

- `foreground` 先调用 `focus_window(hwnd)`；返回 false 或抛异常时记录
  `BACKGROUND_UNAVAILABLE`，并且**不调用** `click_xy`。
- `openeyes/actuators/win32.py::click_xy` 在 `move_to` 未到点时返回 false，
  不发送 down/up；UIA/CLI/MCP 均记录 `INPUT_UNAVAILABLE`。
- `click_xy` 返回成功但 cursor 读数缺失/不符，或点击调用在尝试后抛异常时，
  记录 `INPUT_UNCONFIRMED`：按键可能已发出，不能宣称“未发送”。

## 2. 缓存原型是什么，不是什么

`uia_cache.py` 当前只供单元测试使用，提供：

- `Locator`：定位条件；
- `ElementSnapshot`：定位身份、窗口相对矩形与采集时间；
- `CacheEntry`：TTL、树版本、指纹、前台句柄与尺度记录；
- `revalidate`：以活体读取结果更新坐标，检查定位字段，并记录矩形/DPI 漂移；
- 明确区分 stale reason 与“使用 fresh 坐标仍可继续”的情况。

它不是生产缓存：

- 没有替换 `detect_elements`；
- 没有在 CLI/MCP 中创建或读取缓存的入口；
- TTL 和每窗口树版本只存在于原型；没有 UIA 事件自动失效接线；
- 没有生产回执、生产命中/失效/前台切换统计；
- 没有性能基线。

## 3. 已验证与待验证

| 项目 | 状态 | 证据 |
|---|---|---|
| selector 不再直接使用首次快照中心 | 已验证 | `tests/test_selector_coords.py`，真实 fake UIA backend |
| raw 坐标不被元素中心替换 | 已验证 | `tests/test_cli_output_contract.py` |
| backend `center` 仍为绝对屏幕坐标，新增 `local_center` | 已验证 | `tests/test_uia_ladder.py`、`tests/test_mcp_act_tools.py` |
| right/double 不被静默改成左键单点 | 已验证 | `tests/test_uia_ladder.py` |
| foreground 失败不点击 | 已验证 | `tests/test_uia_ladder.py` |
| 指针明确未落点时不发按键 | 已验证（底层单测） | `tests/test_uia_ladder.py` |
| 点击调用异常/落点不可确认时不误报未发送 | 已验证（单元测试） | `tests/test_uia_ladder.py`、`tests/test_cli_output_contract.py`、`tests/test_mcp_act_tools.py` |
| 无 `automation_id` 的同名控件重绑定 | 待验证 | 需真实应用或可模拟 runtime id 的夹具 |
| UIA hit-test（ElementFromPoint） | 未实现 | 当前只验证活体定位与矩形 |
| 缓存命中后的 p50/p95、CPU、RSS | 待实测 | 生产未接线，不能报收益 |
| 原生条件查找 44–92 ms 的重复测量 | 待实测 | 本轮未重跑窗口基准 |
| “100 倍优化” | 待验证假设 | 无生产接线、无端到端数据 |

## 4. 为什么暂不把缓存接进 `detect_elements`

当前缺口不是字典查询本身，而是失效语义：

1. 真实 UIA 树没有通用版本号；
2. 低成本结构指纹是否足以发现局部替换，尚未用真实窗口证明；
3. 同名、无 `automation_id` 的控件即使活体重读，也可能解析到另一个元素；
4. 点击后失效、前台切换、WebView2 异步更新都可能造成“列表看着新、实际已旧”；
5. 在这些问题解决前接入缓存，只会把误判从坐标层推到决策层。

所以本轮只保留原型和回归测试，不宣称提速。

## 5. 后续验收顺序

1. 用真实 ChatGPT/WebView2 窗口采集 9 次以上 `detect_elements` 基线，报告 p50/p95。
2. 在同一窗口用原生 `child_window(auto_id=...)` 复测 9 次以上，确认 44–92 ms 是否可复现。
3. 为无 `automation_id` 控件设计稳定身份：至少比较 runtime id、parent chain 与命名条件；
   找不到稳定身份时禁用缓存回填或 fail-closed。
4. 实现 UIA hit-test 或可证明等价的遮挡检查，再决定是否把缓存用于决策。
5. 缓存只加速“读树”，永不提供点击坐标；所有物理点击继续走活体矩形。
6. 用 9 次以上运行给出命中率、p50/p95、失效漏报和误拒绝率，才讨论性能倍数。

## 6. 明确不做

- 不以 TTL 代替活体点击校验；
- 不把缓存矩形送进 `click_xy`；
- 不把 `landed=False` 当成功；
- 不在聚焦失败后继续发鼠标事件；
- 不因“常见情况没问题”而给同名无 ID 控件加静默首匹配；
- 不承诺“100 倍”，先以可复现基线决定是否值得继续。
