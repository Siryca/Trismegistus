"""Custom Action 的进程级上下文：重依赖缓存 + 出战从者映射单例。

MaaFW 的 Custom Action 每次触发都会 new 一个实例（run 里拿不到上次的状态），
所以跨节点共享的数据必须走进程级单例。这里缓存三类：

1. **TemplateLibrary**（模板库，`get_templates`）——页面识别、按钮定位、OCR 行定位都用它；
2. **ServantLibrary**（立绘库，1566 张，`get_library`）——只有编队识别进详情页匹配立绘时用；
3. ServantIndex / SkillConfigStore（从者索引、技能配置）。

⚠ **这两个库类型不同、不能混用**（2026-11-10 实机踩到）：
`get_library()` 返回的是 `ServantLibrary`，它**没有** `match()`。
之前 `ensure_home` / `select_support` / `auto_battle` 都拿 `get_library()` 当模板库用，
一上实机就 `AttributeError: 'ServantLibrary' object has no attribute 'match'`——
也就是说这条 pipeline 从来没真正跑通过（以前只跑过 tools/ 里自建模板库的脚本）。
现在模板匹配一律用 `get_templates()`。

注意：servant_map 是「本场战斗」的临时状态，任务开始时应 clear，避免跨场串用。
"""

from __future__ import annotations

import threading
from pathlib import Path

from agent.infra.paths import paths as _get_paths

_library = None
_templates = None
_pages = None
_index = None
_skill_config = None
_face_library = None
_ce_library = None
#: 指令卡从者归属库（CommandCards SIFT，仅魔神柱 γ/β 第 3 回合用，懒加载）。
_command_card_library = None
_servant_map: dict[int, str] = {}
#: 本场助战信息：slot → (职阶, 候选从者 ID)。编队页的助战位徽章会滞后/
#: 读错（2026-12-12 选 Castoria 后徽章仍显示 Berserker），用它给编队识别做纠正。
_support_hint: dict[int, tuple[str | None, tuple[str, ...]]] = {}

#: 最近一次安全停止（ADR-003）。Custom Action 只能返回 True/False，抛异常穿透
#: 会让 GUI 只看到「任务失败」；这里用进程级单例把「硬停还是软停、截图在哪」
#: 带出去，Runner 读完交给 GUI 决定是否给「继续」按钮。
_stop_info: dict[str, object] | None = None

#: 任务级「指定助战」候选（选关动作写，select_support 取走）。
#: 来源：每日任务设置里的指定助战（select_daily_quest），或任务级指定助战
#: （如刷量子本在任务页右侧栏配的，select_fixed_quest）。
#: 空列表 = 没配或已消费，按全局「助战选择」设置走。
_task_support_candidates: list[dict] = []
#: 本场战斗使用的专用打法脚本名（如魔神柱战 `demon_pillar`）。由对应任务的
#: 选关动作在进入战斗前写入；其它任务选关时清空，auto_battle 消费后清空。
_battle_script: str = ""
#: 用户停止旗标（进程级）。MaaFW 的 post_stop 只停调度器，不会打断已经在
#: 同步执行的 Python CustomAction（例如 select_support 的长重试循环）；
#: Runner.stop() 同时置位这里，长循环、可中断等待和控制器适配器都会检查它，
#: 保证点「停止」后不再继续点击/滑动（2026-12-25 实机问题）。
_stop_requested = threading.Event()
#: 当前这一轮之后还有同一任务的下一轮（运行次数 > 1 的魔神柱战）：战斗胜利后
#: ReturnHome 在「是否连续进行同一关卡？」弹窗里选择「连续出击」而不是关闭。
_continuous_next = False
#: 上一轮已经点了「连续出击」并停在助战选择页；下一轮入口动作消费它并直接走
#: 助战选择（跳过归位 / 进本 / 选关），同时重新登记任务级助战与固定打法。
_continuous_ready = False
#: 当前这一轮的助战选择属于连续作战：点完从者名后可能不再回编队确认页而是直接
#: 加载进战斗；select_support 据此兼容两种落地页（选完即消耗）。
_continuous_support = False


def _chaldea_dir() -> Path | None:
    """开发环境的 chaldea 原始数据目录（仅作为索引缺失时的兜底）。

    正式运行读 ``data/index/servant_index.json``（可热更），不再依赖这个目录。
    """
    import os  # noqa: PLC0415

    explicit = os.environ.get("MAA_FGO_CHALDEA_DIR")
    if explicit:
        candidate = Path(explicit)
        return candidate if candidate.is_dir() else None
    fallback = Path("G:/FGO_Auto/chaldea/userdata/game")
    return fallback if fallback.is_dir() else None


def get_templates():
    """TemplateLibrary 单例（模板匹配 / 页面识别 / OCR 行定位）。

    这才是「模板库」——`match()` / `match_all()` 在这里。
    """
    global _templates
    if _templates is None:
        from agent.vision.matcher import TemplateLibrary  # noqa: PLC0415

        app = _get_paths()
        _templates = TemplateLibrary(
            app.resource / "base" / "templates.json",
            app.resource,
            image_roots=(app.resource, app.hot_resource),
            overlay_manifest=app.hot_resource / "base" / "templates.json",
        )
    return _templates


def get_pages():
    """PageRecognizer 单例（统一页面识别库：一帧 → 哪一页）。

    与 `get_templates()` 同样在热更后清缓存（`reload_after_update`）。
    """
    global _pages
    if _pages is None:
        from agent.vision.pages import PageRecognizer  # noqa: PLC0415

        _pages = PageRecognizer(get_templates())
    return _pages


def get_library():
    """ServantLibrary 单例（立绘库，构建慢，缓存）。

    ⚠ 这是**立绘**库，只有编队识别（点进详情页匹配从者立绘）用它。
    做模板匹配请用 `get_templates()`。
    """
    global _library
    if _library is None:
        from agent.vision.servant import ServantLibrary  # noqa: PLC0415

        app = _get_paths()
        _library = ServantLibrary(app.resource / "base" / "image", cache_dir=app.index)
    return _library


def get_index():
    """ServantIndex 单例。

    优先读版本化索引（用户数据热更 → 打包内置）；两者都没有时，
    开发环境才从 ``MAA_FGO_CHALDEA_DIR``/本地 chaldea 原始数据临时构建。
    """
    global _index
    if _index is None:
        from agent.data.servant_index import build_index, load_index  # noqa: PLC0415

        app = _get_paths()
        _index = load_index()
        if _index is None:
            raw_dir = _chaldea_dir()
            if raw_dir is not None:
                try:
                    _index = build_index(
                        raw_dir, app.resource / "base" / "servant_names_cn.json"
                    )
                except Exception:  # noqa: BLE001 - 数据坏了不能阻断识别
                    _index = None
    return _index


def get_face_library():
    """编队卡面 ORB 库单例（NarrowFigures，构建约 4s，必须缓存）。"""
    global _face_library
    if _face_library is None:
        from agent.vision.servant_face import ServantFaceLibrary  # noqa: PLC0415

        app = _get_paths()
        _face_library = ServantFaceLibrary(app.resource / "base" / "image")
    return _face_library


def get_ce_library():
    """概念礼装卡面向量库单例（缺失索引时返回 None）。"""
    global _ce_library
    if _ce_library is None:
        try:
            from agent.vision.ce_face import CraftEssenceLibrary  # noqa: PLC0415

            _ce_library = CraftEssenceLibrary()
        except Exception:  # noqa: BLE001 - 未构建索引时退化为不识别礼装
            _ce_library = False
    return _ce_library or None


def get_command_card_library():
    """指令卡从者归属库单例（CommandCards SIFT，构建 <0.1s，缓存）。

    仅魔神柱 γ/β 第 3 回合需要区分一号位奥尔加玛丽 / 所罗门指令卡；
    缺失资源或 OpenCV 不支持 SIFT 时返回 None（调用方按未知归属处理）。
    """
    global _command_card_library
    if _command_card_library is None:
        try:
            from agent.vision.command_card import CommandCardLibrary  # noqa: PLC0415

            app = _get_paths()
            _command_card_library = CommandCardLibrary(app.resource / "base" / "image")
        except Exception:  # noqa: BLE001 - 缺模板时退化为只按卡色/助战排序
            _command_card_library = False
    return _command_card_library or None


def reload_after_update() -> None:
    """资源/数据热更安装后清空缓存，让下一次任务读新文件。

    注意：已加载进 MaaFW Tasker 的 Resource 不能热替换，所以仍需新建任务队列。
    """
    global _templates, _index, _library, _face_library, _ce_library
    _templates = None
    _pages = None
    _index = None
    _library = None
    _face_library = None
    _ce_library = None
    _command_card_library = None


def get_skill_config():
    """SkillConfigStore 单例。"""
    global _skill_config
    if _skill_config is None:
        from agent.battle.skill_config import SkillConfigStore  # noqa: PLC0415

        _skill_config = SkillConfigStore()
    return _skill_config


def set_servant_map(servant_map: dict[int, str]) -> None:
    """写入本场战斗的出战从者映射（slot 1..3 → servant_id）。"""
    global _servant_map
    _servant_map = dict(servant_map)


def get_servant_map() -> dict[int, str]:
    """读取出战从者映射（副本，避免被调用方误改）。"""
    return dict(_servant_map)


def clear_servant_map() -> None:
    global _servant_map
    _servant_map = {}


def set_support_hint(
    slot: int,
    class_name: str | None,
    servant_ids: tuple[str, ...] = (),
) -> None:
    """记录刚选中的助战落在第几格、职阶与候选 ID。

    编队页的助战位职阶徽章可能滞后或读错，识别从者时用这里的 hint
    覆盖该格的职阶，避免同名多版本（如 Castoria Caster/Berserker）
    按错误徽章选错 ID。
    """
    global _support_hint
    _support_hint = dict(_support_hint)
    _support_hint[int(slot)] = (class_name, tuple(str(x) for x in servant_ids))


def get_support_hint() -> dict[int, tuple[str | None, tuple[str, ...]]]:
    return dict(_support_hint)


def clear_support_hint() -> None:
    global _support_hint
    _support_hint = {}


def set_task_support_candidates(candidates: list[dict] | None) -> None:
    """记下本次任务的「指定助战」候选（选关成功后写）。

    内容与 select_support 的 candidate 字典同格式（servant/servant_ids/ce/
    ce_ids/player）。空列表表示没指定。
    """
    global _task_support_candidates
    _task_support_candidates = [
        dict(item) for item in (candidates or []) if isinstance(item, dict)
    ]


def take_task_support_candidates() -> list[dict]:
    """取出并清空任务级「指定助战」候选（select_support 调用一次即消费）。"""
    global _task_support_candidates
    out = list(_task_support_candidates)
    _task_support_candidates = []
    return out


def clear_task_support_candidates() -> None:
    global _task_support_candidates
    _task_support_candidates = []


def set_battle_script(name: str) -> None:
    """记下本场战斗的专用打法脚本名（空串 = 走通用自动战斗）。"""
    global _battle_script
    _battle_script = str(name or "").strip()


def get_battle_script() -> str:
    """读取当前战斗脚本名（不消费；消费方按需 clear）。"""
    return _battle_script


def clear_battle_script() -> None:
    global _battle_script
    _battle_script = ""


def set_stop_info(
    kind: str,
    reason: str = "",
    screenshot: str | None = None,
) -> None:
    """记录最近一次安全停止。`kind` 取 `hard` / `soft`（ADR-003 两档）。"""
    global _stop_info
    _stop_info = {
        "kind": str(kind),
        "reason": str(reason),
        "screenshot": str(screenshot) if screenshot else None,
    }


def get_stop_info() -> dict[str, object] | None:
    return dict(_stop_info) if _stop_info is not None else None


def clear_stop_info() -> None:
    global _stop_info
    _stop_info = None


def request_stop() -> None:
    """记录用户已请求停止（由 AutomationRunner.stop 调用，跨线程安全）。"""
    _stop_requested.set()


def clear_stop_request() -> None:
    """新任务开始前清掉上一轮的停止旗标。"""
    _stop_requested.clear()


def is_stop_requested() -> bool:
    """是否已收到用户停止请求（不依赖 MaaFW Context）。"""
    return _stop_requested.is_set()


def stop_requested(context=None) -> bool:
    """是否应该立刻停止：进程级停止旗标或 MaaFW Tasker 正在停止。

    `context` 可以为 None / 测试里的假对象；任何属性缺失都当作「未停止」，
    不影响离线单测。MaaFW `Tasker.stopping` 是补充判据（例如其它入口直接
    调 post_stop()），进程级旗标则能覆盖「post_stop 已返回但 CustomAction
    仍在同步循环」的场景。
    """
    if _stop_requested.is_set():
        return True
    tasker = getattr(context, "tasker", None) if context is not None else None
    try:
        return bool(getattr(tasker, "stopping", False))
    except Exception:  # noqa: BLE001 - 取停止状态失败按未停止处理
        return False


def set_continuous_next(value: bool) -> None:
    """设置当前这轮之后是否还有同一任务的下一轮（供战斗收尾决定是否连续出击）。"""
    global _continuous_next
    _continuous_next = bool(value)


def continuous_next_available() -> bool:
    """当前这轮之后是否还有同一任务的下一次运行。"""
    return _continuous_next


def set_continuous_ready(value: bool = True) -> None:
    """标记上一轮已选择「连续出击」并停在助战选择页。"""
    global _continuous_ready
    _continuous_ready = bool(value)


def has_continuous_ready() -> bool:
    """是否存在待续的连续作战状态（不消费）。"""
    return _continuous_ready


def take_continuous_ready() -> bool:
    """消费连续作战待续标记；返回是否处于待续状态。"""
    global _continuous_ready
    out = _continuous_ready
    _continuous_ready = False
    return out


def set_continuous_support(value: bool = True) -> None:
    """标记本轮助战选择为连续作战场景（选完可能直接进入战斗加载）。"""
    global _continuous_support
    _continuous_support = bool(value)


def take_continuous_support() -> bool:
    """消费连续作战助战场景标记（select_support 入口调用一次）。"""
    global _continuous_support
    out = _continuous_support
    _continuous_support = False
    return out


def clear_continuous_state() -> None:
    """任务队列开始时清掉连续作战状态，避免上一队列/异常退出残留。"""
    global _continuous_next, _continuous_ready, _continuous_support
    _continuous_next = False
    _continuous_ready = False
    _continuous_support = False


# ---- 页面校验门（page_gate）的进程级状态 ----

#: 任务入口 → 已自动「回主界面重来」的次数（每次任务开跑前清零）
_page_recover_counts: dict[str, int] = {}
#: 最近一次页面校验失败的类型：{"kind": "recover"|"blocked", "detail": ...}
_page_gate_flag: dict[str, str] | None = None


def bump_page_recover(key: str) -> int:
    """记一次页面回退尝试，返回这是第几次（从 1 开始）。上限由调用方判断。"""
    _page_recover_counts[key] = _page_recover_counts.get(key, 0) + 1
    return _page_recover_counts[key]


def page_recover_count(key: str) -> int:
    return _page_recover_counts.get(key, 0)


def clear_page_recover(key: str | None = None) -> None:
    """清零页面回退计数（任务开始前调一次；不给 key 清全部）。"""
    if key is None:
        _page_recover_counts.clear()
    else:
        _page_recover_counts.pop(key, None)


def set_page_gate(kind: str, detail: str = "") -> None:
    """记下最近一次页面校验失败的类型（"recover" / "blocked"）与详情。"""
    global _page_gate_flag
    _page_gate_flag = {"kind": str(kind), "detail": str(detail or "")}


def take_page_gate() -> dict[str, str] | None:
    """取出并清空页面校验失败标记（page_recover 消费一次即清）。"""
    global _page_gate_flag
    out = _page_gate_flag
    _page_gate_flag = None
    return dict(out) if out is not None else None


def clear_page_gate() -> None:
    global _page_gate_flag
    _page_gate_flag = None


def controller_adapters(context):
    """把 MaaFW 原生 controller 包装成 screencap/click 函数。

    返回 (screencap, click)，供 identify_formation 与 BattleRuntime 复用。
    """
    controller = context.tasker.controller

    def screencap():
        job = controller.post_screencap().wait()
        if not getattr(job.status, "succeeded", False):
            return None
        return job.get()

    def click(x: int, y: int) -> bool:
        # 停止后拒绝任何点击：即使某个同步循环慢了一拍才检查到停止旗标，
        # 也不会再把操作落到游戏画面上（双保险）。
        if stop_requested(context):
            return False
        job = controller.post_click(int(x), int(y)).wait()
        return bool(getattr(job.status, "succeeded", False))

    return screencap, click


def app_control_adapters(context):
    """把 MaaFW 原生 controller 包装成 start_app/stop_app 函数。

    返回 (start_app, stop_app)：`start_app(package) -> bool` 启动（或唤起）
    游戏；`stop_app(package) -> bool` force-stop。都是 MaaFW 的
    `post_start_app` / `post_stop_app`，签名只收 intent/包名字符串。
    """
    controller = context.tasker.controller

    def start_app(package: str) -> bool:
        job = controller.post_start_app(str(package)).wait()
        return bool(getattr(job.status, "succeeded", False))

    def stop_app(package: str) -> bool:
        job = controller.post_stop_app(str(package)).wait()
        return bool(getattr(job.status, "succeeded", False))

    return start_app, stop_app


def long_press_adapter(context):
    """长按句柄：`long_press(x, y, hold_s) -> bool`。

    用 MaaFW 原生的 touch_down / 等待 / touch_up 实现。
    编队页要「长按从者格子」才能打开详情（短按进的是「从者选择」，
    那里没有从者名）。
    """

    def long_press(x: int, y: int, hold_s: float = 1.2) -> bool:
        import time  # noqa: PLC0415

        if stop_requested(context):
            return False
        controller = context.tasker.controller
        down = controller.post_touch_down(int(x), int(y), 0, 1).wait()
        if not getattr(down.status, "succeeded", False):
            return False
        time.sleep(float(hold_s))
        up = controller.post_touch_up(0).wait()
        return bool(getattr(up.status, "succeeded", False))

    return long_press


def swipe_adapter(context):
    """单独的滑动句柄（列表滚动用）。

    没有并进 `controller_adapters` 的返回值：那样会改掉所有调用方的解包，
    而大多数动作（战斗、编队识别）并不需要滑动。
    """

    def swipe(x1: int, y1: int, x2: int, y2: int, duration: int = 400) -> bool:
        if stop_requested(context):
            return False
        job = context.tasker.controller.post_swipe(
            int(x1), int(y1), int(x2), int(y2), int(duration)
        ).wait()
        return bool(getattr(job.status, "succeeded", False))

    return swipe
