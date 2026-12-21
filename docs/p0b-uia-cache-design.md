# P0b — UIA「元素查找缓存 + 点击前重校验」原型设计

> 状态：**设计稿，未实现**。本文只描述可落地的原型方案与必须实测的验证点，
> 不含任何已验证的性能结论。文中「【推断】」表示从源码结构推导、尚未实测；
> 「【基线】」表示需求方已实测、本文不复测；「【待实测】」表示必须跑出来才能定论。

---

## 1. 目的与范围

`detect_elements` 对 ChatGPT 窗做**全树枚举**（411 元素）耗时 1.07–1.43 s【基线】，
而同一窗口 pywinauto 原生 `descendants()` 为 0.524 s【基线】，
按 `automation_id` / 控件名走原生条件查找仅 44–92 ms【基线】。
说明瓶颈集中在 `openeyes/backends/uia.py` 自写的 `_walk` 递归（逐节点做属性读取 +
Python 对象构造），而不是 UIA 后端本身。

目标：在**不改变任何 CLI / MCP 契约**的前提下，引入一层「元素查找缓存」，让
重复的 `scan` / `find` / `resolve` 调用命中缓存；同时用一道**点击前重校验**硬闸门，
保证缓存里带过来的坐标永远不会直接驱动指针。

不做的事：不改 `_walk` 算法本身（那是另一条优化路线），不改 `Element` schema，
不增删 MCP 工具，不新增必填参数。

---

## 2. 源码定位（已读，行号为准）

| 符号 | 位置 | 与缓存的关系 |
|---|---|---|
| `_walk` | `openeyes/backends/uia.py:172-209` | 全树枚举热点；每节点 `node.rectangle.*` 走 `_call`（:134-136）并构造 `Element`（:191-202） |
| `detect_elements` | `openeyes/backends/uia.py:212-237` | 缓存主入口；:227-236 每次都新建 `Desktop`、`window()`、`window_origin()`、再 `_walk` |
| `find_by_automation_id` | `openeyes/backends/uia.py:240-251` | 遍历 `detect_elements` 结果再线性过滤，是缓存的另一个受益点 |
| `_resolve_wrapper` | `openeyes/backends/uia.py:254-271` | 用原生 `child_window(**kwargs)` 解析**活体** wrapper；重校验会复用它 |
| `_ladder_for` / `LADDER` | `openeyes/backends/uia.py:274-290` | 点击投递阶梯 |
| `_deliver` | `openeyes/backends/uia.py:319-411` | pixel 梯 :357-387、foreground 梯 :392-408 用 `cx/cy` 调 `click_xy` |
| `click_element` | `openeyes/backends/uia.py:414-512` | 语义点击入口；:484-487 解析活体 wrapper，:496-501 **现读**矩形得 `cx/cy` |
| `click_element` 报告字段 | `openeyes/backends/uia.py:459-464` | 回执骨架，新增字段须追加而非替换 |
| `core.selector.detect_elements` | `openeyes/core/selector.py:10-21` | 转发层，CLI/MCP 实际调用它 |
| `core.selector.find_elements` | `openeyes/core/selector.py:24-46` | 内存过滤，缓存结果可直接喂给它 |
| `core.selector._window_origin` | `openeyes/core/selector.py:49-67` | 点击时现读窗口原点（其注释明确「不能缓存」），设计必须尊重这一约束 |
| `core.selector.click_by_selector` | `openeyes/core/selector.py:70-103` | **危险路径**：:85 取 `detect_elements`（会命中缓存）、:100-102 用 `target.center` 点坐标 |
| `core.selector.click_element` | `openeyes/core/selector.py:106-130` | 转发到 `uia.click_element` |
| MCP `detect_elements` 工具 | `openeyes/mcp/server.py:264-281` | 工具契约 |
| MCP `click` 工具 | `openeyes/mcp/server.py:283-316` | 工具契约 |
| MCP `click_by_id` | `openeyes/mcp/server.py:1072-1083` | 走语义点击，活体重解析 |
| MCP `act_and_verify` | `openeyes/mcp/server.py:1085-1135` | :1100-1108 dry-run 用 `_match_elements` 可能命中缓存，需带重校验状态 |
| CLI 调用点 | `openeyes/cli/main.py:806, 852, 904-915, 1098, 1106` | scan/find/click 相关 |
| CLI 退出码映射 | `openeyes/cli/main.py:136-142` | 未知 `error_code` 落到 5（动作没生效），与硬约束失败语义一致 |
| MCP 工具集锁定 | `tests/test_mcp_contract.py:18-45` | 精确 24 个工具名列表，增删/改名会红 |
| `Element` schema | `openeyes/core/schema.py:35-73` | `bbox` / `center` 均为不可变 dataclass，快照安全 |

---

## 3. 缓存架构：两层

```text
detect_elements(hwnd, max_depth)
   ├─ 查 _tree_cache[(hwnd, pid, max_depth)]  ──命中且新鲜──> 返回快照 list[Element]
   └─ miss/过期/失效 → 真跑 _walk → 写入两层缓存 → 返回

find_by_automation_id(hwnd, auto_id)
   ├─ 查 _locator_cache[(hwnd, pid, auto_id)] ──命中且新鲜──> 返回快照 Element
   └─ miss → 走 detect_elements（再受益于 _tree_cache）→ 回填 locator
```

- **A 层「全树缓存」`_tree_cache`**：key = `(hwnd, pid, max_depth)`，value =
  `(list[Element], stamp)`。让 `detect_elements` 的重复调用直接复用整棵枚举结果。
- **B 层「定位缓存」`_locator_cache`**：key = 稳定身份（见 3.1），value =
  `(Element 快照, stamp)`。让 `find_by_automation_id` 及 selector 过滤的热点命中更快。

`pid` 由 `GetWindowThreadProcessId(hwnd)` 得到，进 key 是为了**捕获句柄复用**：
同一整数 hwnd 被关掉又新建给另一个进程时，仅靠 hwnd 会串味【推断】。

### 3.1 缓存键的构成（哪些进键、哪些不进）

| 字段 | 是否进键 | 理由 |
|---|---|---|
| `hwnd` | **进键** | 窗口身份；不同窗口结果必然不同 |
| `pid` | **进键** | 捕获 hwnd 复用（同上） |
| `max_depth` | **进键** | 直接影响枚举范围（`uia.py:179, 213`）；不同深度结果不可混用 |
| `automation_id` | **进键（B 层主键）** | 稳定锚点（`uia.py:242-246` 注释），变更频率最低 |
| `control_type` | **进键（B 层回退键的一部分）** | 当 `automation_id` 为空或重复时用于回退定位 |
| `name` | **进键（B 层回退键的一部分，且须归一化）** | 名称是可变标签（倒计时等），故只作回退且要先 `strip().lower()`；不能当主键 |
| `class_name` | **进键（B 层回退键的一部分）** | 辅助消歧 |
| `parent_chain` | **进键（B 层回退键的尾部）** | 同名控件在不同父路径下消歧；只取末 1–2 段以控制键长度【推断】 |
| `bbox` / `center`（矩形） | **不进键** | 矩形是最易变字段；进键会让每次移动/布局变化都 miss，缓存失去意义。矩形作为**快照值**存储，并受第 5 节重校验约束 |
| `restore` | **不进键，改为失效触发** | `restore=True` 会 `ShowWindow` 并 `sleep(0.25)`（`uia.py:221-226`），属状态变更，应使该 hwnd 缓存失效后重跑，而不是另存一份 |
| 前台窗口、树版本号 | **不进键，作为 stamp 校验** | 见第 4 节 |

B 层键的精确定义（伪码）：

```python
def _locator_key(hwnd, pid, e: Element) -> tuple:
    if e.automation_id:
        return (hwnd, pid, "auto_id", e.automation_id)
    # 回退：无稳定 id 时牺牲一点命中率换正确性
    tail = tuple(e.parent_chain[-2:])
    return (hwnd, pid, "composite", e.control_type,
            norm_name(e.name), e.class_name, tail)
```

> 【待实测】回退键的误配率：同名 + 同类型 + 同 class 的控件在真实页面（尤其
> WebView2 / Electron）有多少。若偏高，回退键应直接禁用、只保留 `auto_id` 命中。

---

## 4. TTL 与失效条件

### 4.1 TTL（初始值均为**推断**，必须实测标定）

| 缓存 | TTL 初值 | 标定方法 |
|---|---|---|
| `_tree_cache` | 400 ms | 全树枚举本身 1.07–1.43 s【基线】，TTL 必须短于一次枚举才有意义；用 agent 典型 scan→find 间隔分布定夺 |
| `_locator_cache` | 1500 ms | 稳定 id 存活更久；用「同一 auto_id 两次查询间真实变更间隔」分布定夺 |

TTL 用 `time.monotonic()` 计时（`uia.py:6` 已 `import time`），避免系统时钟回拨。

### 4.2 stamp：每条缓存附带一个 `(tree_version, fingerprint, foreground)` 印记

- **全局单调计数 `_tree_version[hwnd]`**：每次显式失效 +1。
- **廉价结构指纹 `structure_fingerprint(hwnd)`**：取根的一层子节点的
  `(control_type, automation_id)` 序列 + 根节点矩形，拼成哈希【推断：成本远低于全树，
  但是否足以覆盖常见树变更待实测】。UIA 本身不暴露版本号，故用此近似「树结构版本号」。
- **前台窗口**：`foreground_window()`（`uia.py:465` 已 import）。

命中条件必须同时满足：

```text
age <= TTL
and stamp.tree_version == _tree_version[hwnd]
and structure_fingerprint(hwnd) == stamp.fingerprint
and foreground_unchanged_or_unrelated(stamp.foreground, hwnd)
```

### 4.3 具体失效条件

1. **窗口句柄变化**：`hwnd` 在 key 中 → 天然隔离；`pid` 变化视为新条目。若 `IsWindow(hwnd)` 为 false，清掉该 hwnd 全部条目。
2. **前台切换**：`foreground` 从缓存时的值变了，且**新前台或旧前台就是目标 hwnd**（说明用户正在与该窗口交互）→ 失效。仅当切换发生在无关窗口之间时不失效，以降低误判【推断】。
3. **树结构版本号变化**：`structure_fingerprint` 不同，或 `_tree_version[hwnd]` 被显式 +1 → 失效。
4. **显式失效入口**（公开函数，供 actuation 调用）：

```python
def invalidate_cache(hwnd: int | None = None) -> None:
    """显式失效；hwnd=None 清全部。点击投递后必须调用。"""
```

调用点（设计，未实现）：
- `uia.click_element` 在 `_deliver` 返回前 / `finish` 中（`uia.py:508-512`）调用 —— 点击会改变状态。
- `uia.detect_elements` 当 `restore=True` 时（:221-226）先失效再重跑。
- `selector.click_by_selector` 真正 `click_xy` 后（`selector.py:102`）。
- `_deliver` 的 pixel / foreground 梯（`uia.py:376, 397`）成功投递后。

> 【推断】点击后失效会让「点击 → 立即 verify」的下一次 scan 走全量枚举，
> 这正是正确性的代价。`act_and_verify` 的 observe 路径应接受这一成本。

---

## 5. 硬约束：缓存绝不用于点击坐标

### 5.1 危险路径识别

| 路径 | 坐标来源 | 风险 |
|---|---|---|
| `uia.click_element` (`uia.py:414-512`) | `_resolve_wrapper`（:484）后**现读**矩形（:496-501），`cx/cy` 新鲜 | 低：此路径本就不吃缓存，`_deliver` 拿到的 `cx/cy` 是活体值 |
| `selector.click_by_selector` (`selector.py:70-103`) | :85 `detect_elements` 可能命中缓存 → :95 `target = matches[0]` 是**快照** → :100-102 用 `target.center` 转屏幕点并 `click_xy` | **高**：这是缓存坐标直达指针的唯一入口，必须加闸门 |
| `core.selector._window_origin` (`selector.py:49-67`) | 点击时现读窗口原点 | 低：其注释已明确「不能缓存」，保持不动；窗口移动时 window-relative bbox 不变，原点现读即可自动跟上 |
| `grid` / `anchor` 等 | 几何/模板，非 element 缓存 | 无 |

**结论**：重校验闸门加在 `selector.click_by_selector`，并在 `uia.click_element`
加一道「防御性身份比对」作为纵深（即便它已现读矩形，也防止调用方把缓存快照当参数传入）。

### 5.2 点击前重校验三步

1. **重新读取矩形（live read）**：用稳定身份调 `_resolve_wrapper`（`uia.py:254-271`）
   拿到**活体** wrapper，现读其 `rectangle`，算出新的 `cx/cy`。绝不使用快照里的
   `Element.center`。
2. **中心仍命中同一元素 + 句柄有效**：对新的 `(cx, cy)` 做 UIA `ElementFromPoint`
   （pywinauto `from_point`），确认命中的 wrapper 与第 1 步的活体 wrapper 身份一致；
   并校验 `IsWindow(handle)` 仍为 true。此步针对 AGENTS.md 第 10 条「截图抓的是屏幕
   那块、不是那个窗口」的同类风险：中心点可能被另一个窗口/浮层盖住。
3. **控件身份一致**：比对活体 wrapper 与缓存快照的稳定字段 —— `automation_id`、
   `control_type`、`class_name`，以及可得时的 `handle` / `runtime_id`。任一不符即判失败。

> 第 2、3 步合起来回答三件事：**矩形中心是否仍在命中元素内**、**控件是否仍是同一控件**、
> **句柄是否仍有效**。

### 5.3 校验失败时的行为

- **不点击**，直接返回失败；绝不「退化成用缓存坐标点一下」。
- 回执带 `ok=False`、`revalidated=False`、`error_code="STALE_ELEMENT"`、
  `error` 写明哪一步失败（`"rect-unreadable"` / `"hit-mismatch"` /
  `"identity-mismatch"` / `"invalid-handle"`）。
- CLI 侧经 `_focus_exit_code`（`main.py:136-142`）未知 code 落 **exit 5（动作没生效）**，
  与契约一致；MCP 侧 `click` / `click_by_id` 返回同一 report JSON。
- dry-run 也要跑重校验并在回执里给 `revalidated` 状态，但不能移动指针或改状态。
- 失败后顺手 `invalidate_cache(hwnd)`，让下一次调用拿新鲜数据。

### 5.4 代码骨架（伪码，函数名 + 插入位置）

**(a) 新增活体重校验函数 —— `openeyes/backends/uia.py`，建议插在
`_resolve_wrapper` 之后（:271 之后、`LADDER` 之前）**

```python
# uia.py (new, after :271)
def revalidate_element(hwnd: int, target: Element) -> tuple[Center | None, str]:
    """返回 (新鲜中心, 失败原因)。失败原因非空表示不可点击。"""
    # 步 1：按稳定身份重新解析活体 wrapper，现读矩形
    try:
        wrapper = _resolve_wrapper(
            hwnd,
            automation_id=target.automation_id or None,
            name_contains=target.name or None,
            control_type=target.control_type or None,
        )
    except Exception as exc:
        return None, f"resolve-failed: {exc}"
    info = wrapper.element_info
    try:
        r = info.rectangle
        cx, cy = (r.left + r.right) // 2, (r.top + r.bottom) // 2
    except Exception:
        return None, "rect-unreadable"

    # 步 2：中心仍命中该元素 + 句柄有效
    try:
        hit = Desktop(backend="uia").from_point(cx, cy)
        if _stable_id(hit.element_info) != _stable_id(info):
            return None, "hit-mismatch"
    except Exception:
        return None, "hit-unreadable"           # 读不到命中即不可点，fail-closed
    handle = int(getattr(info, "handle", 0) or 0)
    if handle and not user32.IsWindow(handle):
        return None, "invalid-handle"

    # 步 3：控件身份一致（活体 vs 缓存快照）
    if (info.automation_id or "") != target.automation_id \
            or (info.control_type or "") != target.control_type \
            or (info.class_name or "") != target.class_name:
        return None, "identity-mismatch"
    return Center(x=cx, y=cy), ""

def _stable_id(info) -> tuple:
    return (info.automation_id or "", info.control_type or "",
            info.class_name or "", int(getattr(info, "handle", 0) or 0))
```

**(b) 把闸门接到危险路径 —— `openeyes/core/selector.py`，
插在 `click_by_selector` 的 `if not dry_run:` 块内、:100 `origin = ...` 之前**

```python
# selector.py:96  if not dry_run:
#   <<< INSERT START >>>
from openeyes.backends.uia import revalidate_element
fresh_center, why = revalidate_element(hwnd, target)
if why:
    from openeyes.backends.uia import invalidate_cache
    invalidate_cache(hwnd)
    raise StaleElementError(why)        # 新异常；CLI/MCP 捕获后填 STALE_ELEMENT
target = replace(target, center=fresh_center)   # 用新鲜中心，不用快照
#   <<< INSERT END >>>
#  selector.py:100  origin = _window_origin(hwnd)
#  selector.py:101  x, y = to_screen_point(target, window_origin=origin)
#  selector.py:102  click_xy(x, y, ...)
```

> `StaleElementError` 应在 `selector.py` 顶部定义，并带 `error_code="STALE_ELEMENT"`；
> CLI 的 click 命令（`main.py:904-915`）与 MCP 的 `_call` 捕获后写进回执，`_focus_exit_code`
> 自然落 exit 5。

**(c) 纵深防御 —— `openeyes/backends/uia.py`，`click_element` 内
:492 `info = wrapper.element_info` 之后**

```python
# uia.py:492 之后（仅当上游曾使用缓存快照时；本函数已现读矩形，主要是防误传）
if target_snapshot is not None:            # 预留参数，默认 None，不破坏现有调用
    fresh, why = revalidate_element(hwnd, target_snapshot)
    if why:
        report.update(ok=False, revalidated=False, error_code="STALE_ELEMENT",
                      error=why)
        return finish(report)
    report["revalidated"] = True
```

> (c) 中的 `target_snapshot` 是**可选**新参数，默认 `None`，现有调用方零改动。

---

## 6. 与现有 CLI / MCP 契约的兼容性

**总原则：不新增必填参数，不增删/改名工具，只加可选字段与追加式回执字段。**

- **MCP 工具集**（`tests/test_mcp_contract.py:18-45` 精确锁定 24 名）：不变。
- **`detect_elements` 工具**（`server.py:264-281`）：可加可选 `use_cache: bool = True`
  （默认开启，旧调用无感）与 `no_cache: bool = False`。`inputSchema` 追加可选属性
  不会破坏「精确工具名列表」断言【推断：契约测试只锁工具名与 required，需实测确认】。
  回执追加 `cache_hit: bool` / `cache_age_ms: int` / `tree_version: int`，均为**追加**。
- **`click` / `click_by_id` 工具**（`server.py:283-316, 1072-1083`）：不新增参数；
  重校验恒定开启。回执追加 `revalidated: bool`、`revalidation_error: str | None`。
- **`act_and_verify`**（`server.py:1085-1135`）：dry-run 的 `target`（:1108）若来自缓存，
  回执追加 `revalidated` 字段说明是否通过重校验；不达标则 `resolved=False`。
- **CLI**：`scan` / `find` 可加可选 `--no-cache`（默认关闭=用缓存）；`click` 不加参数，
  重校验恒定开启。JSON 回执追加上述字段。
- **`Element` schema**（`schema.py:35-73`）：不改。`replace(target, center=...)` 只替换
  快照副本，不污染缓存中的原对象。
- **退出码**：重校验失败复用现有 exit 5（动作没生效），不引入新码。

---

## 7. 预期收益

- **源码推断**：`detect_elements` 的重复调用（同一 hwnd / max_depth、TTL 内、树未变）
  从「每次全量 `_walk`」降为「一次 stamp 校验 + 返回快照」。全量枚举基线 1.07–1.43 s【基线】，
  命中后理论只剩指纹探针开销【推断，未测】。
- **源码推断**：`find_by_automation_id`（`uia.py:240-251`）从「全树枚举 + 线性过滤」
  降为「B 层字典命中」，省掉那次枚举。
- **源码推断**：`resolve_elements` 的 UIA 梯（`core/resolve.py:56-59, 102-112`）与
  `act_and_verify` 的 dry-run 探测会连带受益。
- **确定性收益（来自源码）**：点击前重校验把 `click_by_selector` 从「用可能过期的快照
  坐标点击」变成「用活体坐标点击」，消除一类静默点错控件的风险。

## 8. 风险

1. **最大风险点 —— 缓存新鲜度与点击安全的张力**：任何失效判定漏报（树真变了却判没变）
   都会让缓存快照进入 `scan`/`find` 结果；虽然第 5 节闸门保证**坐标不会直达指针**，
   但用户仍可能**看着过期列表做决策**（例如以为按钮还在、实际已被替换）。指纹探针的
   覆盖率是【待实测】的核心。
2. **指纹探针自身的成本**：若 `structure_fingerprint` 接近全树枚举，缓存命中就省不了多少。
   必须实测其耗时（目标应远小于 1.07 s）【待实测】。
3. **前台切换误判**：第 4.3 节规则可能过度失效（agent 在后台窗口工作、前台无关切换），
   让缓存几乎不命中；需实测命中率【待实测】。
4. **B 层回退键误配**：同名 + 同类型控件可能映射到错误元素【待实测】。
5. **点击后失效拖慢 verify 循环**：`act_and_verify` 的 observe 会触发全量枚举【推断】。
6. **`from_point` 的可用性 / 开销**：`ElementFromPoint` 在部分控件（无窗口的 UIA 元素）
   上可能失败或语义不同；失败走 fail-closed 不点，但可能抬高「误拒绝率」【待实测】。
7. **并发**：`click_element` 的 `lease`（`uia.py:369-373`）已处理输入互斥，但缓存字典
   本身尚未加锁；多 agent 同时读写需加 `threading.Lock`【推断，未实现】。

---

## 9. 推断 / 实测 对照表

| 结论 | 属性 |
|---|---|
| 全树枚举 1.07–1.43 s、原生 descendants 0.524 s、原生条件查找 44–92 ms | 【基线】需求方已实测，本文不复测 |
| `_walk` 是主要热点（逐节点属性读取 + 对象构造） | 【推断】来自 `uia.py:172-209` 源码结构 |
| 缓存命中后仅需 stamp 校验开销 | 【推断】未实测 |
| 400 ms / 1500 ms 两个 TTL 初值 | 【推断】待用真实调用间隔标定 |
| `structure_fingerprint` 一层探针成本远低于全树枚举 | 【推断】待实测 |
| 前台切换规则会误判/漏判的比例 | 【待实测】 |
| B 层回退键误配率 | 【待实测】 |
| MCP 契约测试只锁工具名与 required，追加可选字段安全 | 【推断】待用 `test_mcp_contract.py` 实测确认 |
| 重校验闸门使 `click_by_selector` 不再用快照坐标 | 【源码确定】只要按 5.4 插入即成立 |
| 重校验失败走 exit 5 | 【源码确定】`_focus_exit_code` 未知 code 落 5（`main.py:136-142`） |

---

## 10. 实施顺序建议（未执行）

1. 只实现 A 层 `_tree_cache` + stamp 失效 + 显式换无效入口，先跑 `test_mcp_contract.py`
   与 `test_cli_output_contract.py` 确认契约不红。
2. 加 B 层 `_locator_cache` 与回退键，实测误配率再决定是否启用回退。
3. 实现 `revalidate_element` 并插入 `click_by_selector` 闸门；用「点击后立即移动/替换
   目标控件」的夹具验证 fail-closed 生效。
4. 用 `examples/quality-gate.ps1` 跑全量（ruff / BOM / MCP 契约 / pytest），再测真实
   ChatGPT 窗的命中率与收益。
