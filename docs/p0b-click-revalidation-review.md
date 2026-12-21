# UIA 缓存 + 点击前重校验风险评审

## 1. 可能让「缓存矩形」陈旧的场景

| # | 场景 | 可观测判据 | 检测手段 |
|---|-----|-----------|----------|
| 1 | **窗口重建** (窗口大小/位置/形状改变) | `detect_elements` 返回的 bbox 中 `x`, `y`, `w`, `h` 任意一项与上次捕获不符 | 在点击前重新 `detect_elements` 并对比 bbox；或比对 `window_origin(hwnd)` 是否变化 |
| 2 | **列表滚动 / 内容位移** | 同一 `automation_id` 的元素 bbox 偏移（通常 y 轴下移） | 点击前重 `detect_elements` 并校验该元素的 `bbox.y` 是否在上次缓存±N% 范围；若偏移超出则视为陈旧 |
| 3 | **虚拟化 / 瀑布流重排** | 元素在视口外时不在树中，或出现时坐标与先前不符 | 点击前 `detect_elements`；若元素不在返回列表中 → 视为 miss，需先滚动/展开 |
| 4 | **折叠/展开** | 树深度变化，原本被折叠的子元素 suddenly 出现 | 点击前检查元素是否仍在同一父级；或检查 parent_chain 是否变化 |
| 5 | **缩放 / DPI 变化** | 同一元素在不同 DPI 缩放下的 bbox 尺寸单位不同（如 96dpi vs 120dpi） | 点击前读取当前 DPI（`ensure_dpi_awareness`）并对比 scale_product；或在 receipt 中记录 `scale_product` 并校验 |
| 6 | **焦点切换** | 窗口被最小化/恢复，或被其他窗口遮盖后再显示 | 点击前检查 `foreground_window()` 是否为目标 hwnd；若不是 → 先 `focus_window` 再读取 |
| 7 | **多屏/ display 配置变化** | 窗口被移动到另一块屏幕，或屏幕分辨率/布局改变 | 点击前重 `detect_elements`；若坐标完全超出上一块屏幕的范围则视为陈旧 |
| 8 | **UIA provider 异步更新** | pywinauto 树在同一调用中可能部分过期；或后台线程实时更新属性 | 点击前始终重新 `detect_elements`；不得信任单次采集的树结构 |

## 2. 点击前的最小重校验步骤序列

每一步都是**必须**的，缺一步都可能导致误点：

1. **读取当前窗口句柄** — 确认目标 hwnd 是否仍在运行且可达。  
   *读什么*: `hwnd`；怎么比: 与上次使用的 hwnd 对比；失败: 中断并报告 `HWND_CHANGED`，不得使用缓存坐标。

2. **重新枚举元素（轻量）** — 获取该元素的当前矩形。  
   *读什么*: `detect_elements(hwnd, restore=True)` 中匹配 `automation_id`（或 `name_contains`/`control_type`）的 Element；取其 `bbox`（`x`, `y`, `w`, `h`）和 `center`。  
   *怎么比*: 与缓存的 bbox/center 进行坐标差比对；若任何坐标偏差超出阈值（建议 ≤ 5% 窗口宽/高或 ≤ 10 像素）则视为陈旧。  
   *失败*: 报告 `ELEMENT_STALE`，丢弃缓存坐标，回到步骤 1 重试最多 2 次后放弃。

3. **校验窗口焦点** — 确认目标窗口位于前台。  
   *读什么`: `foreground_window()` 的返回 hwnd。  
   *怎么比: 与目标 hwnd 对比；失败: 执行 `focus_window_checked(hwnd)` 后再重试步骤 2。

4. **校验 DPI/缩放一致性** *(可选但推荐)*。  
   *读什么*: 当前系统 DPI 因子（通过 `ensure_dpi_awareness` 获取）以及 `scale_product`（若在 receipt 中缓存过）。  
   *怎么比: 如 DPI 变化超出 10%，视为坐标可能偏移，重新按步骤 2 读取并按实际坐标点击。

5. **最终坐标确认** — 使用当前读取到的 `center` (cx, cy) 进行点击，而**不使用**任何缓存坐标。  
   *读什么*: 步骤 2 得到的 `center`。  
   *怎么比: 无需比对——始终使用最新读取的坐标。

> **关键原则**：**任何缓存都不得用于点击坐标**。缓存仅用于加速 `detect_elements` 的树遍历，坐标必须始终在点击前的重校验中获取。

## 3. 回执字段清单

在点击/探针的 receipt JSON 中必须新增/复用以下字段。向后兼容通过「未出现则默认/跳过」实现：

| 字段名 | 含义 | 取值示例 |
|--------|------|----------|
| `cache_used` | 是否使用了元素缓存（用于调试/审计） | `true` / `false` |
| `tree_cache_used` | 树遍历是否走了缓存（仅加速枚举，不参与坐标） | `true` / `false` |
| `cache_ttl_seconds` | 缓存生存时间（秒） | `125` / `null`（无缓存） |
| `element_stale_reason` | 重校验失败的原因码 | `HWND_CHANGED` / `ELEMENT_STALE` / `FOCUS_LOST` / `DPI_CHANGED` / `none` |
| `scale_product` | 校验时的 DPI/缩放因子 | `1.25` / `null` |
| `revalidation_steps` | 实际运行的重校验步骤清单 | `["focus", "re-read", "dpi_check"]` |
| `click_source` | 坐标的来源标识 | `revalidated`（唯一合法值）——坐标恒来自点击前的重读 |

**向后兼容说明**：
- 旧版 client 读取 receipt 时，若缺少 `cache_used`，默认 `cache_used=false`，回退至不使用缓存行为。
- `click_source` 恒为 `revalidated`：**点击坐标永远来自重读**，`cached` 不是合法取值。若某实现上报 `click_source=cached`，视为契约违例（它把缓存坐标送进了点击路径），应拒绝该回执而不是放行。缓存的加速效果记在 `tree_cache_used` / `cache_used` 上，不进坐标。
- `element_stale_reason != "none"` 时，坐标重读失败，必须放弃点击并报错，不得回退到任何缓存坐标。
- `scale_product` 如缺失，由调用方按需推断或置 `null`。

## 4. 无法被重校验覆盖的场景 & TTL 兜底策略

以下场景即使在点击前重校验后，坐标仍可能失效。必须依靠 **TTL + 失效事件** 兜底：

| 场景 | 兜底策略 |
|------|----------|
| **窗口被彻底关闭并重启**（同名新进程） | TTL 置短（建议 30 s），失效后重新 `detect_elements` 并建立新缓存。receipt 中记录 `cache_ttl_seconds` 与 `last_seen`。 |
| **元素被动态删除并重创**（如计数器、实时刷新列表） | TTL 置极短（建议 2-5 s），或在每次 `detect_elements` 后检查元素是否仍在列表中；若不在，清除缓存并报告 `ELEMENT_REMOVED`。 |
| **UIA provider 延迟更新**（后台线程异步刷新属性） | 依靠 `detect_elements` 的 `restore=True` 确保窗口恢复后重新枚举；若仍不稳定，使用 `cache_ttl_seconds=0`（每次都重新读取），牺牲性能换稳定。 |
| **多显示器切换**（窗口被移动到另一块屏幕） | receipt 中记录 `window_screen_id`（监视器 ID）；如变化，清除坐标缓存并重新定位。 |
| **系统睡眠/唤醒** | 睡眠后 TTL 置 0，唤醒时必须完整重校验（步骤 1-5）。 |

**TTL 失效机制建议**：
- 写入 receipt 的 `cache_ttl_seconds` 由首次成功捕获的元素间隔决定（如首次 1.2s，第二次 1.3s，取中位数）。
- 每次使用缓存前检查 `current_time - last_captured < cache_ttl_seconds`；若超出，则视为缓存过期，重新 `detect_elements`。
- TTL 必须写入 receipt，以便审计和后续调试。

## 依据标记汇总

- 【源码事实】：基于 `openeyes/backends/uia.py` 的 `detect_elements` (line 212-237)、`_walk` (line 172-209)、`click_element` (line 414-511) 与 `openeyes/cli/main.py` 的 click/commands 以及 `openeyes/mcp/server.py` 的 tool definitions 直接阅读所得。
- 【推断】：基于 UIA 树结构、DPI 缩放、窗口管理机制的常识性推导，未通过实测验证的部分已标注。
- 【待实测】：部分需要在真实窗口环境下通过实验验证的边缘情况，待实测后再补全。

---
*本文件仅用于评审，不作任何代码修改。新建文件仅此一处。*
