"""桌面客户端后端：任务清单、设备会话、任务执行器。

这一层**不依赖 PySide6**，方便离线测试；Qt 窗口只负责把这里的回调
映射成信号。CLI（app/headless.py）也复用同一套资源包顺序和任务执行逻辑。
"""

from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from agent.device.controller import MaaDevice
from agent.device.probe import (
    DeviceInfo,
    list_devices,
    pick_default_device,
    probe_default_device,
)
from agent.flow.daily_config import (
    TASK_ENTRY as DAILY_TASK_ENTRY,
    normalize_runs,
)
from agent.flow.demon_pillar_config import (
    INFINITE_QUEUE_SUFFIX,
    TASK_ENTRY as DEMON_TASK_ENTRY,
    is_demon_entry,
)
from agent.infra.logging import get_logger
from agent.infra.paths import paths as get_paths

log = get_logger("client")


@dataclass(frozen=True)
class TaskSpec:
    """interface.json 里的一条可执行任务。"""

    name: str
    label: str
    entry: str
    description: str = ""
    group: str = ""
    #: 功能要点（界面「功能介绍」弹窗按条罗列；缺失时从 description 按句拆）
    features: tuple[str, ...] = ()


_SENTENCE_SPLIT = re.compile(r"[。；;\n]+")


def task_feature_points(task: TaskSpec) -> list[str]:
    """返回任务的功能要点列表。

    优先用 interface.json 的 ``features`` 数组；没有就把 description 按句号 /
    分号 / 换行拆成短句，保证「功能介绍」弹窗永远按条罗列而不是一整段文字。
    """
    points = [str(item).strip() for item in task.features if str(item).strip()]
    if points:
        return points
    text = (task.description or "").strip()
    if not text:
        return []
    return [seg.strip() for seg in _SENTENCE_SPLIT.split(text) if seg.strip()]


def load_tasks(interface_path: Path | str) -> list[TaskSpec]:
    """读取 interface.json 的 task 列表。

    只返回有 entry 的任务：没有 entry 的条目在 MaaFW 里点不动，
    不应该出现在客户端里。
    """
    path = Path(interface_path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        log.warning("读取 interface 失败: %s", exc)
        return []

    out: list[TaskSpec] = []
    for item in data.get("task", ()):
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        entry = str(item.get("entry") or "").strip()
        if not name or not entry:
            continue
        groups = item.get("group") or ()
        group = str(groups[0]) if groups else ""
        raw_features = item.get("features") or ()
        features: tuple[str, ...] = ()
        if isinstance(raw_features, (list, tuple)):
            features = tuple(
                str(point).strip() for point in raw_features if str(point).strip()
            )
        out.append(
            TaskSpec(
                name=name,
                label=str(item.get("label") or name),
                entry=entry,
                description=str(item.get("description") or ""),
                group=group,
                features=features,
            )
        )
    return out


def expand_task_queue(
    tasks: list[tuple[str, str]],
    *,
    daily_runs: int = 1,
    demon_runs: int = 1,
    demon_infinite: bool = False,
    demon_configs: dict[str, tuple[int, bool]] | None = None,
) -> list[tuple[str, str]]:
    """把任务队列按「每日任务 / 魔神柱任务」的运行次数展开成顺序队列项。

    - `entry == DAILY_TASK_ENTRY`（每日任务）按 ``daily_runs`` 展开成 N 条；
    - 任意魔神柱任务入口（δ / γ）在无限次数时只保留一条带「（无限次）」后缀的
      队列项，由 TaskWorker 循环执行直到手动停止或失败；否则按运行次数展开成 N 条，
      标签写成「标签（第 1/5 次）」。``demon_configs`` 可按 entry 分别指定
      ``(runs, infinite)``；未提供时旧 δ 入口继续沿用 ``demon_runs`` /
      ``demon_infinite``（兼容旧测试/调用），其它魔神柱入口按 1 次处理。
    - 其它任务原样保留；有限次数非法/越界按 1~99 归一（normalize_runs）。
    - 重复项仍是同一个 pipeline entry：每一项都是一轮完整流程。
    """
    runs = normalize_runs(daily_runs)
    demon_count = normalize_runs(demon_runs)
    out: list[tuple[str, str]] = []
    for label, entry in tasks:
        infinite = False
        if entry == DAILY_TASK_ENTRY:
            count = runs
        elif is_demon_entry(entry):
            entry_cfg = (demon_configs or {}).get(entry)
            if entry_cfg is not None:
                try:
                    count = normalize_runs(entry_cfg[0])
                    infinite = bool(entry_cfg[1])
                except (TypeError, ValueError, IndexError):
                    count = 1
                    infinite = False
            elif entry == DEMON_TASK_ENTRY:
                count = demon_count
                infinite = bool(demon_infinite)
            else:
                count = 1
                infinite = False
            if infinite:
                out.append((f"{label}{INFINITE_QUEUE_SUFFIX}", entry))
                continue
        else:
            count = 1
        if count > 1:
            for index in range(1, count + 1):
                out.append((f"{label}（第 {index}/{count} 次）", entry))
        else:
            out.append((label, entry))
    return out


def ordered_resource_packs(
    resource_root: Path | str,
    region: str = "cn",
    overlay_root: Path | str | None = None,
) -> list[Path]:
    """按 base → 区服 → 热更 base → 热更区服 的顺序返回资源包。

    后面的包只放改动文件，MaaFW 会以同名节点覆盖前面的包。
    """
    root = Path(resource_root)
    packs: list[Path] = []
    base = root / "base"
    if base.is_dir():
        packs.append(base)
    if region != "base":
        pack = root / region
        if pack.is_dir():
            packs.append(pack)
    if overlay_root is not None:
        hot = Path(overlay_root)
        hot_base = hot / "base"
        if hot_base.is_dir():
            packs.append(hot_base)
        if region != "base":
            hot_region = hot / region
            if hot_region.is_dir():
                packs.append(hot_region)
    return packs


def format_node_event(msg: str, details: dict[str, Any] | None = None) -> str | None:
    """把 MaaFW 的 raw notification 收敛成一行人类可读的状态。

    只保留流水线节点和任务级事件；识别/动作的每次成功都打会淹没日志。
    """
    d = details or {}
    node_details = d.get("node_details") or {}
    name = str(
        node_details.get("name") or d.get("name") or d.get("entry") or ""
    ).strip()
    node_id = d.get("node_id")
    if not name and node_id is not None:
        name = f"节点 #{node_id}"
    if msg == "Node.PipelineNode.Starting":
        return f"▶ {name}" if name else "▶ 节点开始"
    if msg == "Node.PipelineNode.Succeeded":
        return f"✓ {name}" if name else "✓ 节点完成"
    if msg == "Node.PipelineNode.Failed":
        return f"✗ {name} 失败" if name else "✗ 节点失败"
    if msg == "Node.Recognition.Failed":
        return f"  识别未命中：{name}" if name else "  识别未命中"
    if msg == "Node.NextList.Failed":
        return f"  next 未命中：{name}" if name else "  next 未命中"
    if msg == "Tasker.Task.Succeeded":
        return "任务完成"
    if msg == "Tasker.Task.Failed":
        return "任务失败"
    return None


class DeviceSession:
    """一个设备连接的生命周期。GUI 与 CLI 共用。"""

    def __init__(self) -> None:
        """初始化空会话：尚未探测、未连接。"""
        self.info: DeviceInfo | None = None
        self.device: MaaDevice | None = None
        self.available: list[DeviceInfo] = []

    @property
    def connected(self) -> bool:
        """当前是否持有一个已连接的设备。"""
        return bool(self.device and self.device.connected)

    def probe(self) -> DeviceInfo | None:
        """探测默认模拟器实例并记为当前选中；没找到返回 None。"""
        self.info = probe_default_device()
        return self.info

    def probe_all(self) -> list[DeviceInfo]:
        """枚举所有实例，并尽量保留用户当前选中的那一个。"""
        self.available = list_devices()
        if self.info is None or self.info not in self.available:
            self.info = pick_default_device(self.available)
        return self.available

    def select(self, info: DeviceInfo | None) -> None:
        """切换待连接实例；未连接时由连接页调用。"""
        if info is not None:
            self.info = info

    def connect(self, package: str = "", info: DeviceInfo | None = None) -> DeviceInfo:
        """连接设备（可指定实例）：未探测先探测，建 MaaDevice 并 connect，失败抛异常。"""
        if info is not None:
            self.info = info
        if self.info is None:
            self.probe()
        if self.info is None:
            raise RuntimeError("未发现可用设备")
        device = MaaDevice(self.info)
        device.connect(package=package)
        self.device = device
        return self.info

    def screencap(self) -> Any:
        """截一帧（预览线程用）；未连接抛 RuntimeError。"""
        if self.device is None:
            raise RuntimeError("设备尚未连接")
        return self.device.screencap()

    def disconnect(self) -> None:
        """断开并清空当前设备引用。"""
        self.device = None


class AutomationRunner:
    """加载资源并执行一个 pipeline 任务。

    `run()` 是阻塞的，调用方应放在工作线程里。`stop()` 可从其他线程调用。
    """

    def __init__(
        self,
        device: MaaDevice,
        region: str = "cn",
        on_node: Callable[[str], None] | None = None,
    ) -> None:
        """绑定设备与节点日志回调；region 决定加载哪套区服资源（cn / jp / base）。"""
        self._device = device
        self._region = region
        self._on_node = on_node
        self._stop = threading.Event()
        self._tasker: Any = None
        self._job: Any = None
        self._resource: Any = None
        self._sink: Any = None
        self._prepared = False
        self._maa_log = get_paths().logs / "maa"
        #: 最近一次任务的安全停止信息（None 表示没有停）。GUI 用它决定是否
        #: 给「继续」：软停可继续，硬停只能人工处理（ADR-003）。
        self._last_stop: dict[str, Any] | None = None

    @property
    def stopping(self) -> bool:
        """是否已收到 stop() 请求（供 BattleRuntime 等内部检查点轮询）。"""
        return self._stop.is_set()

    @property
    def prepared(self) -> bool:
        """资源是否已 prepare 过（同一实例重跑任务时不再重复加载）。"""
        return self._prepared

    @property
    def last_stop(self) -> dict[str, Any] | None:
        """最近一次任务的安全停止（`{"kind": "soft"|"hard", "reason", "screenshot"}`）。"""
        return dict(self._last_stop) if self._last_stop is not None else None

    def stop(self) -> None:
        """请求停止当前任务（可从任意线程调用；post_stop 异步生效，不阻塞 GUI 线程）。"""
        self._stop.set()
        # post_stop 不会打断正在同步执行的 CustomAction；同步置位进程级停止旗标，
        # 让 select_support 等长循环/可中断等待以及控制器 click/swipe 立刻停手。
        try:
            from agent.custom import context as battle_ctx  # noqa: PLC0415

            battle_ctx.request_stop()
        except Exception as exc:  # noqa: BLE001
            log.warning("写入停止旗标失败: %s", exc)
        tasker = self._tasker
        if tasker is not None:
            try:
                # 不在 GUI 线程 wait：post_stop 本身是异步的，job.wait() 会随任务结束返回。
                tasker.post_stop()
            except Exception as exc:  # noqa: BLE001
                log.warning("停止任务失败: %s", exc)

    def _emit(self, line: str) -> None:
        """把一行节点日志转给回调；停止后框架补发的「任务完成/任务失败」不算数，丢弃。"""
        # post_stop() 自身也会被 MaaFW 当成一个任务，回调会补一条「任务完成」。
        # 停止后这条不算成功，丢掉。
        if self._stop.is_set() and line in ("任务完成", "任务失败"):
            return
        if self._on_node is not None:
            try:
                self._on_node(line)
            except Exception:  # noqa: BLE001
                log.exception("节点回调异常")

    def _sink_classes(self):
        # 延迟导入：没有 MaaFw 时 app.client 仍可被测试/静态检查导入。
        from maa.context import ContextEventSink  # noqa: PLC0415
        from maa.tasker import TaskerEventSink  # noqa: PLC0415

        outer = self

        class _TaskSink(TaskerEventSink):
            def on_raw_notification(self, tasker, msg, details):  # noqa: ANN001
                line = format_node_event(msg, details)
                if line:
                    outer._emit(line)

        class _ContextSink(ContextEventSink):
            def on_raw_notification(self, context, msg, details):  # noqa: ANN001
                line = format_node_event(msg, details)
                if line:
                    outer._emit(line)

        return _TaskSink, _ContextSink

    def prepare(self) -> tuple[bool, str]:
        """加载资源、注册 Custom Action、绑定 Tasker。

        队列执行时只调用一次：Resource 的 bundle 加载和 custom 注册是 4–5 秒级
        开销，不能让队列里的每个任务都重付一遍。
        """
        if self._prepared:
            return True, "资源已加载"
        if self._stop.is_set():
            return False, "已停止（任务启动前）"

        from maa.define import LoggingLevelEnum  # noqa: PLC0415
        from maa.resource import Resource  # noqa: PLC0415
        from maa.tasker import Tasker  # noqa: PLC0415

        app = get_paths()
        packs = ordered_resource_packs(
            app.resource, self._region, overlay_root=app.hot_resource
        )
        if not packs:
            return False, f"没有可加载的资源包: {app.resource}"

        try:
            self._maa_log.mkdir(parents=True, exist_ok=True)
            Tasker.set_log_dir(self._maa_log)
            Tasker.set_stdout_level(LoggingLevelEnum.Info)
        except Exception as exc:  # noqa: BLE001
            log.warning("配置 MaaFW 日志失败: %s", exc)

        resource = Resource()
        for pack in packs:
            if self._stop.is_set():
                return False, "已停止"
            job = resource.post_bundle(str(pack)).wait()
            if not getattr(job.status, "succeeded", False):
                return False, f"资源加载失败: {pack} -> {job.status}"
            self._emit(f"资源已加载：{pack.name}")

        from agent.custom import context as battle_ctx  # noqa: PLC0415
        from agent.custom import register_all  # noqa: PLC0415

        battle_ctx.clear_servant_map()
        register_all(resource)

        tasker = Tasker()
        if not tasker.bind(resource, self._device.controller):
            return False, "Tasker 绑定控制器失败"
        self._resource = resource
        self._tasker = tasker
        task_sink_cls, context_sink_cls = self._sink_classes()
        task_sink = task_sink_cls()
        context_sink = context_sink_cls()
        tasker.add_sink(task_sink)
        tasker.add_context_sink(context_sink)
        self._sink = (task_sink, context_sink)
        self._prepared = True
        return True, "资源已加载"

    def preflight(self) -> tuple[bool, str]:
        """任务开跑前的一帧硬停检查（ADR-003 第 1 步）。

        为什么放在这里：这是所有任务唯一的共同入口。放到各 pipeline 里就等于
        每个任务各写一份，早晚会漏。只拦「命中危险模板」，不判软停——开跑前
        没有「停留了多久」可言。

        自检本身失败（截图失败、模板库加载失败）时**放过**：安全机制不能因为
        自身异常把用户彻底挡在门外；真正的兜底仍是 ClickInterceptor。
        """
        try:
            from agent.custom import context as battle_ctx  # noqa: PLC0415
            from agent.safety.guard import preflight  # noqa: PLC0415

            library = battle_ctx.get_templates()
            frame = self._device.screencap()
        except Exception as exc:  # noqa: BLE001
            log.warning("开跑前安全检查跳过：%s", exc)
            return True, "安全检查跳过"
        if frame is None:
            return True, "安全检查跳过（截图失败）"

        decision = preflight(frame, library)
        if decision.hard_stop:
            return False, (
                f"硬停：检测到「{decision.reason}」（{decision.template} "
                f"{decision.score:.2f}），已拒绝启动任务。请手动处理后重试。"
            )
        return True, ""

    def run(self, task_entry: str, *, continuous_next: bool = False) -> tuple[bool, str]:
        """执行一个 pipeline 任务；同一个 runner 可连续调用多次。

        `continuous_next=True` 表示本轮之后还有同一魔神柱任务的下一轮：战斗胜利后
        收尾器会在连续出击弹窗选「连续出击」并停在助战选择页，下一轮入口由
        `demon_run_entry` 直接接管。`prepare()` 失败或用户已停止时不会 post_task；
        任务失败不会销毁 Tasker，队列里的下一个任务仍可继续（是否继续由调用方决定）。
        """
        if self._stop.is_set():
            return False, "已停止"
        ok, message = self.prepare()
        if not ok:
            return False, message
        tasker = self._tasker
        if tasker is None:
            return False, "Tasker 未初始化"

        from agent.custom import context as battle_ctx  # noqa: PLC0415

        # 连续作战的下一轮要沿用上一场编队映射；普通新一轮才清空从者映射。
        if not battle_ctx.has_continuous_ready():
            battle_ctx.clear_servant_map()
        battle_ctx.set_continuous_next(bool(continuous_next))
        # 上一次的停止信息不能留到下一场，否则「继续」按钮会误判。
        battle_ctx.clear_stop_info()
        # 页面回退（page_gate）计数与失败标记按任务清零。
        battle_ctx.clear_page_recover()
        battle_ctx.clear_page_gate()
        # 清掉上一轮的停止旗标；若本 Runner 已在 stop() 后进入 run()，下面检查会拒绝启动。
        battle_ctx.clear_stop_request()
        self._last_stop = None
        if self._stop.is_set() or battle_ctx.stop_requested():
            return False, "已停止"

        safe, reason = self.preflight()
        if self._stop.is_set() or battle_ctx.stop_requested():
            return False, "已停止"
        if not safe:
            log.error("任务未启动：%s", reason)
            self._emit(reason)
            # 开跑前就硬停：也要让 GUI 显示「已硬停」，而不是只当普通失败。
            self._last_stop = {"kind": "hard", "reason": reason, "screenshot": None}
            return False, reason

        try:
            job = tasker.post_task(task_entry)
        except Exception as exc:  # noqa: BLE001
            log.exception("提交任务失败: %s", task_entry)
            return False, f"提交任务失败：{exc}"
        self._job = job
        job.wait()
        ok = bool(getattr(job.status, "succeeded", False))
        # Custom Action 跑在 MaaFW 自己的线程里，只能把停止信息写进进程级
        # 单例；任务结束后由这里读走，再交给 GUI。
        self._last_stop = battle_ctx.get_stop_info()
        if self._stop.is_set():
            return False, "已停止"
        return ok, ("成功" if ok else f"失败（MaaFW 日志: {self._maa_log}）")

