"""PySide6 桌面客户端：连接设备 → 选择任务 → 运行 / 停止 / 看画面与日志。

设计约束：
- MaaFW 的 Resource/Tasker 只在工作线程里创建和运行，Qt 主线程只收信号；
- 设备探测/连接也在工作线程，避免 ADB 超时把窗口卡死；
- 预览是独立的截图线程，任务运行时仍能刷新，但截图失败只降级不弹窗；
- 不把 PySide6 依赖带进 headless 路径（本模块只由 app/gui.py 延迟导入）。
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
import time
import hashlib
from pathlib import Path
from typing import Any

from PySide6.QtCore import QEvent, QObject, QSize, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QFont, QIcon, QImage, QPixmap
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QCompleter,
    QDialog,
    QFrame,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QTabBar,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from agent.data.atlas_index import ATLAS_KIND_LABELS, ATLAS_KINDS, AtlasEntry, load_atlas
from agent.data.servant_index import ServantIndex, build_index, load_index
from agent.battle.skill_config import SkillConfigStore
from agent.battle.support_config import (
    CLASS_CHOICES,
    SOURCE_CHOICES,
    SOURCE_LABELS,
    SupportConfig,
    SupportConfigStore,
)
from agent.flow.daily_config import (
    CATEGORY_CHOICES,
    CATEGORY_SHORT_LABELS,
    DEFAULT_CATEGORY,
    DEFAULT_DIFFICULTY,
    DEFAULT_FRUIT,
    DEFAULT_RUNS,
    DIFFICULTIES,
    FRUIT_CHOICES,
    RUNS_MAX,
    RUNS_MIN,
    TASK_ENTRY as DAILY_TASK_ENTRY,
    DailyQuestConfig,
    DailyQuestConfigStore,
    normalize_quest,
    quest_options,
    today_weekday,
)
from agent.flow.demon_pillar_config import (
    TASK_ENTRY as DEMON_TASK_ENTRY,
    TASK_ENTRY_BETA as DEMON_TASK_ENTRY_BETA,
    TASK_ENTRY_GAMMA as DEMON_TASK_ENTRY_GAMMA,
    DemonPillarConfig,
    DemonPillarConfigStore,
    is_demon_entry,
    is_infinite_queue_label,
)
from agent.flow.demon_tasks import SPEC_DELTA, spec_for_entry
from agent.flow.task_support import (
    TASK_QP_ENTRY,
    TaskSupportConfig,
    TaskSupportStore,
)
from agent.infra.logging import get_logger
from agent.infra.paths import paths as get_paths
from agent.infra.runtime_settings import (
    FRIEND_REQUEST_APPLY,
    FRIEND_REQUEST_CHOICES,
    FRIEND_REQUEST_LABELS,
    FRIEND_REQUEST_REJECT,
    REGION_CHOICES,
    REGION_LABELS,
    RuntimeSettingsStore,
    UPDATE_CHANNEL_CHOICES,
    UPDATE_CHANNEL_LABELS,
)
from agent.update import ResourceUpdater, manifest_sources
from agent.version import APP_VERSION
from app.client import (
    AutomationRunner,
    DeviceSession,
    TaskSpec,
    expand_task_queue,
    load_tasks,
    task_feature_points,
)

log = get_logger("window")

# 服务端/开发环境的 chaldea 原始数据目录。正式版读 data/index/servant_index.json。
_DEFAULT_CHALDEA = Path("G:/FGO_Auto/chaldea/userdata/game")


def _name_cn_path() -> Path:
    return get_paths().resource / "base" / "servant_names_cn.json"


def _build_index() -> ServantIndex | None:
    """加载从者索引。

    优先读热更/打包的 ``servant_index.json``；开发环境若索引还没生成，
    才从本地 chaldea 原始数据临时构建。页面在索引缺失时降级为手输。
    """
    index = load_index()
    if index is not None:
        return index
    if not _DEFAULT_CHALDEA.is_dir():
        return None
    try:
        return build_index(_DEFAULT_CHALDEA, _name_cn_path())
    except Exception:  # noqa: BLE001
        return None


def _build_ce_entries() -> list[tuple[int, str, int]]:
    """礼装下拉列表数据：[(ce_id, 中文名, 稀有度)]，按稀有度降序、名字排序。

    来自数据资源图鉴（chaldea craft_essence，2757 条）；索引缺失时返回空表，
    「指定礼装」降级为手输名字（名字只做展示与日志，匹配靠 ce_ids）。
    """
    try:
        atlas = load_atlas()
    except Exception:  # noqa: BLE001
        return []
    if atlas is None:
        return []
    out: list[tuple[int, str, int]] = []
    try:
        entries = atlas.entries("craft_essence")
    except Exception:  # noqa: BLE001
        return []
    for entry in entries:
        try:
            ce_id = int(entry.entry_id)
        except (TypeError, ValueError):
            continue
        name = str(entry.display_name or "").strip()
        if not name:
            continue
        try:
            rarity = int(entry.rarity or 0)
        except (TypeError, ValueError):
            rarity = 0
        out.append((ce_id, name, rarity))
    out.sort(key=lambda item: (-item[2], item[1]))
    return out


def _open_path(path: Path) -> None:
    """在资源管理器里打开目录/文件；失败只记日志。"""
    try:
        if sys.platform == "win32":
            os.startfile(str(path))  # type: ignore[attr-defined]  # noqa: S606
        else:
            subprocess.Popen(["xdg-open", str(path)])  # noqa: S603,S607
    except Exception:  # noqa: BLE001
        log.exception("打开路径失败: %s", path)


# ---------------------------------------------------------------------------
# 与 MaaFW 交互的工作线程
# ---------------------------------------------------------------------------


class DeviceWorker(QThread):
    """探测 / 连接设备。结果通过信号回主线程。"""

    done = Signal(object)
    failed = Signal(str)

    def __init__(self, session: DeviceSession, mode: str, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._session = session
        self._mode = mode

    def run(self) -> None:
        try:
            if self._mode == "probe":
                devices = self._session.probe_all()
                self.done.emit(devices)
                return

            info = self._session.connect()
            size = self._session.device.image_size() if self._session.device else (0, 0)
            ms = self._session.device.benchmark_screencap(rounds=3) if self._session.device else 0.0
            self.done.emit({"info": info, "size": size, "ms": ms})
        except Exception as exc:  # noqa: BLE001
            log.exception("设备操作失败")
            self.failed.emit(str(exc))


class PreviewWorker(QThread):
    """独立截图线程：主线程只负责把 QImage 画出来。"""

    frame = Signal(object)
    error = Signal(str)

    def __init__(
        self,
        session: DeviceSession,
        interval_ms: int = 500,
        parent: QObject | None = None,
        frame_ack: threading.Event | None = None,
    ) -> None:
        super().__init__(parent)
        self._session = session
        self._interval = max(8, interval_ms)
        self._frame_ack = frame_ack
        self._stop = False

    def set_interval(self, interval_ms: int) -> None:
        self._interval = max(8, interval_ms)

    def stop(self) -> None:
        self._stop = True

    def run(self) -> None:
        errors = 0
        while not self._stop:
            started = time.perf_counter()
            try:
                if not self._session.connected:
                    self.msleep(self._interval)
                    continue
                image = self._session.screencap()
                # 上一帧还在主线程转换时直接丢掉这一帧，避免信号队列
                # 在高帧率下越积越多；下一帧永远是最新画面。
                if self._frame_ack is None or self._frame_ack.is_set():
                    if self._frame_ack is not None:
                        self._frame_ack.clear()
                    self.frame.emit(image)
                errors = 0
            except Exception as exc:  # noqa: BLE001
                errors += 1
                if errors == 1:
                    log.warning("预览截图失败: %s", exc)
                    self.error.emit(str(exc))
                self.msleep(min(2000, 300 * errors))
                continue
            elapsed = (time.perf_counter() - started) * 1000
            self.msleep(max(1, int(self._interval - elapsed)))


class ResourceUpdateWorker(QThread):
    """后台检查并安装资源/数据热更，避免网络阻塞 GUI。"""

    done = Signal(object)
    failed = Signal(str)

    def __init__(self, parent: object | None = None, channel: str = "stable") -> None:
        super().__init__(parent)  # type: ignore[arg-type]
        self.channel = channel

    def run(self) -> None:
        try:
            updater = ResourceUpdater(channel=self.channel)
            manifest, plan, result = updater.check_and_apply(manifest_sources(self.channel))
            self.done.emit((manifest, plan, result))
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))


class TaskWorker(QThread):
    """在后台按队列顺序跑多个 pipeline 任务；stop() 可停止整个队列。

    资源只加载一次（`AutomationRunner.prepare()`），后续任务复用同一个
    `Tasker`，避免每个任务重复 4–5 秒的资源加载。某个任务失败不会中断
    队列，最终汇总为一次 `finished_ok(False, ...)`；用户停止则立即结束队列。
    """

    node = Signal(str)
    task_started = Signal(int, int, str)  # index(1-based), total, label
    task_finished = Signal(int, bool, str)  # index, ok, message
    #: (kind, index, label, entry, reason, screenshot)。kind 为 soft/hard。
    safety_stop = Signal(str, int, str, str, str, str)
    finished_ok = Signal(bool, str)

    def __init__(
        self,
        device: Any,
        tasks: list[tuple[str, str]],
        region: str,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._device = device
        self._tasks = list(tasks)
        self._region = region
        self._runner: AutomationRunner | None = None
        self._stop_requested = False

    def stop(self) -> None:
        self._stop_requested = True
        if self._runner is not None:
            self._runner.stop()

    @property
    def region(self) -> str:
        return self._region

    def remaining_after(self, index: int) -> list[tuple[str, str]]:
        """`index`（1-based）之后的任务。软停时用它拼「继续」的队列。"""
        return list(self._tasks[int(index) :])

    def _emit_node(self, line: str) -> None:
        # MaaFW 的 stop 回调可能在 QThread 已经结束、对象被 deleteLater 之后
        # 才把最后几个节点事件送上来；此时信号源已删除，直接丢弃即可。
        try:
            self.node.emit(line)
        except RuntimeError:
            pass

    def run(self) -> None:
        total = len(self._tasks)
        if total == 0:
            self.finished_ok.emit(False, "任务队列为空")
            return
        try:
            from agent.custom import context as battle_ctx  # noqa: PLC0415

            battle_ctx.clear_continuous_state()
        except Exception:  # noqa: BLE001 - 状态清理失败不阻断任务
            pass
        try:
            runner = AutomationRunner(
                self._device,
                region=self._region,
                on_node=self._emit_node,
            )
            self._runner = runner
            if self._stop_requested:
                self.finished_ok.emit(False, "已停止")
                return
            ok, message = runner.prepare()
            if not ok:
                self.finished_ok.emit(False, message)
                return

            failures: list[str] = []
            completed = 0
            # 同一个任务入口失败过一次后，队列里后续重复项（每日任务按运行次数展开）
            # 不再继续重试——否则 AP 不足 / 关卡找不到会被重复执行 99 遍。
            failed_entries: set[str] = set()
            for index, (label, entry) in enumerate(self._tasks, start=1):
                if self._stop_requested or runner.stopping:
                    self.finished_ok.emit(
                        False, f"已停止（完成 {completed}/{total} 个任务）"
                    )
                    return
                if entry in failed_entries:
                    self.task_started.emit(index, total, label)
                    completed += 1
                    skip_msg = "跳过（同任务上一次已失败）"
                    self.task_finished.emit(index, False, skip_msg)
                    failures.append(f"{label}：{skip_msg}")
                    continue
                # 魔神柱无限次数队列项：不展开有限轮次，循环执行当前任务直到
                # 用户停止或某轮失败；每轮都传 continuous_next=True，胜利后
                # 自动选择「连续出击」接续下一轮。
                if is_infinite_queue_label(label, entry):
                    round_no = 0
                    completed_rounds = 0
                    while True:
                        if self._stop_requested or runner.stopping:
                            self.task_finished.emit(index, False, "已停止")
                            self.finished_ok.emit(
                                False, f"已停止（无限运行完成 {completed_rounds} 轮）"
                            )
                            return
                        round_no += 1
                        self.task_started.emit(index, total, f"{label} · 第 {round_no} 次")
                        ok, message = runner.run(entry, continuous_next=True)
                        if ok:
                            completed_rounds += 1
                            continue
                        self.task_finished.emit(index, False, message)
                        # 安全停止与有限任务走同一套队列暂停/硬停语义。
                        stop = getattr(runner, "last_stop", None) or {}
                        kind = str(stop.get("kind") or "")
                        if kind in ("soft", "hard"):
                            reason = str(stop.get("reason") or message)
                            shot = str(stop.get("screenshot") or "")
                            self.safety_stop.emit(kind, index, label, entry, reason, shot)
                            if kind == "soft":
                                self.finished_ok.emit(
                                    False, f"软停：{reason}（已暂停队列，处理后点「继续」）"
                                )
                            else:
                                self.finished_ok.emit(
                                    False, f"硬停：{reason}（需手动处理后重新开始任务）"
                                )
                            return
                        if "已停止" in message or self._stop_requested or runner.stopping:
                            self.finished_ok.emit(
                                False, f"已停止（无限运行完成 {completed_rounds} 轮）"
                            )
                            return
                        completed += 1
                        failures.append(f"{label}（第 {round_no} 次）：{message}")
                        failed_entries.add(entry)
                        break
                    continue
                self.task_started.emit(index, total, label)
                # 魔神柱战有限运行次数 > 1 时，若后面还有同一任务的轮次，非最终轮胜利后
                # 自动选择连续出击；最后一轮与其它任务走普通收尾回主界面。
                remaining_same = sum(
                    1 for _label, next_entry in self._tasks[index:] if next_entry == entry
                )
                continuous_next = bool(
                    is_demon_entry(entry) and remaining_same > 0
                )
                ok, message = runner.run(entry, continuous_next=continuous_next)
                completed += 1
                self.task_finished.emit(index, ok, message)
                if not ok:
                    # 安全停止要暂停整条队列：画面还停在未知/危险页，
                    # 让下一个任务接着跑只会把情况弄得更糟（ADR-003）。
                    stop = getattr(runner, "last_stop", None) or {}
                    kind = str(stop.get("kind") or "")
                    if kind in ("soft", "hard"):
                        reason = str(stop.get("reason") or message)
                        shot = str(stop.get("screenshot") or "")
                        self.safety_stop.emit(kind, index, label, entry, reason, shot)
                        if kind == "soft":
                            self.finished_ok.emit(
                                False, f"软停：{reason}（已暂停队列，处理后点「继续」）"
                            )
                        else:
                            self.finished_ok.emit(
                                False, f"硬停：{reason}（需手动处理后重新开始任务）"
                            )
                        return
                    if "已停止" in message:
                        self.finished_ok.emit(
                            False, f"已停止（完成 {completed}/{total} 个任务）"
                        )
                        return
                    failures.append(f"{label}：{message}")
                    failed_entries.add(entry)

            if failures:
                self.finished_ok.emit(
                    False,
                    f"完成 {completed}/{total} 个任务，失败 {len(failures)} 个："
                    + "；".join(failures),
                )
            else:
                self.finished_ok.emit(True, f"全部完成（{completed}/{total} 个任务）")
        except Exception as exc:  # noqa: BLE001
            log.exception("任务线程异常")
            self.finished_ok.emit(False, f"线程异常：{exc}")



# ---------------------------------------------------------------------------
# 日志桥
# ---------------------------------------------------------------------------


class LogBridge(QObject):
    message = Signal(str)


class QtLogHandler(logging.Handler):
    """把 maafgo logger 的记录发到 Qt 信号。"""

    def __init__(self, bridge: LogBridge) -> None:
        super().__init__()
        self._bridge = bridge
        self.setFormatter(logging.Formatter("%(asctime)s  %(message)s", "%H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._bridge.message.emit(self.format(record))
        except Exception:  # noqa: BLE001
            self.handleError(record)


# ---------------------------------------------------------------------------
# 通用小部件
# ---------------------------------------------------------------------------


class Card(QFrame):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("card")
        self.setFrameShape(QFrame.Shape.NoFrame)


class StatusPill(QLabel):
    def __init__(self, text: str = "未连接", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setObjectName("statusPill")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setFixedHeight(26)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.set_state("idle", text)

    def set_state(self, state: str, text: str) -> None:
        self.setProperty("state", state)
        self.setText(text)
        self.style().unpolish(self)
        self.style().polish(self)


class PreviewView(QLabel):
    """保持 16:9、居中缩放的黑底画面。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("preview")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumSize(320, 180)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setText("连接设备后显示实时画面")
        self._pixmap: QPixmap | None = None
        self.frame_ack = threading.Event()
        self.frame_ack.set()
        self._shown = 0
        self._fps_mark = time.perf_counter()
        self._fps_mark_frames = 0
        self._fps = 0

    def set_frame(self, image: Any) -> None:
        try:
            height, width, channels = image.shape
            fmt = QImage.Format.Format_BGR888 if channels == 3 else QImage.Format.Format_Grayscale8
            qimage = QImage(image.data, width, height, channels * width, fmt).copy()
            self._pixmap = QPixmap.fromImage(qimage)
            self._apply()
            self._shown += 1
        except Exception as exc:  # noqa: BLE001
            log.warning("预览帧转换失败: %s", exc)
        finally:
            self.frame_ack.set()

    def take_fps(self) -> int:
        """返回最近一段时间的实际显示帧率，供运行页每秒刷新。"""
        now = time.perf_counter()
        elapsed = now - self._fps_mark
        if elapsed >= 0.8:
            self._fps = round((self._shown - self._fps_mark_frames) / elapsed)
            self._fps_mark = now
            self._fps_mark_frames = self._shown
        return self._fps

    def clear_frame(self) -> None:
        self._pixmap = None
        self._shown = 0
        self._fps_mark = time.perf_counter()
        self._fps_mark_frames = 0
        self._fps = 0
        self.frame_ack.set()
        self.setText("连接设备后显示实时画面")
        self.setPixmap(QPixmap())

    def _apply(self) -> None:
        if self._pixmap is None or self._pixmap.isNull():
            return
        size = self.size() - QSize(16, 16)
        if size.width() <= 0 or size.height() <= 0:
            return
        self.setPixmap(
            self._pixmap.scaled(
                size,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._apply()


# ---------------------------------------------------------------------------
# 连接页
# ---------------------------------------------------------------------------


class ConnectionPage(QWidget):
    connect_requested = Signal()
    disconnect_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._session: DeviceSession | None = None
        self._worker: DeviceWorker | None = None
        self._connected = False
        self._devices: list[Any] = []

        outer = QVBoxLayout(self)
        outer.setContentsMargins(28, 24, 28, 24)
        outer.setSpacing(16)

        title = QLabel("连接设备")
        title.setObjectName("pageTitle")
        subtitle = QLabel("自动探测 MuMu / 雷电实例；多开时可选择要连接的那一个。")
        subtitle.setObjectName("muted")
        outer.addWidget(title)
        outer.addWidget(subtitle)

        card = Card()
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(22, 20, 22, 20)
        card_layout.setSpacing(14)

        head = QHBoxLayout()
        head.addWidget(QLabel("检测到的实例"))
        self.count_label = QLabel("—")
        self.count_label.setObjectName("muted")
        head.addWidget(self.count_label)
        head.addStretch(1)
        self.pill = StatusPill("未探测")
        head.addWidget(self.pill)
        card_layout.addLayout(head)

        self.device_combo = QComboBox()
        self.device_combo.setObjectName("deviceCombo")
        self.device_combo.setMinimumHeight(36)
        self.device_combo.currentIndexChanged.connect(self._on_device_changed)
        card_layout.addWidget(self.device_combo)

        self.device_name = QLabel("尚未探测设备")
        self.device_name.setObjectName("deviceName")
        card_layout.addWidget(self.device_name)

        grid = QGridLayout()
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(8)
        self._detail_labels: dict[str, QLabel] = {}
        for row, (key, label) in enumerate(
            (
                ("address", "ADB 地址"),
                ("emulator", "模拟器"),
                ("adb", "ADB 路径"),
                ("resolution", "画面尺寸"),
                ("speed", "单帧耗时"),
            )
        ):
            name = QLabel(label)
            name.setObjectName("muted")
            value = QLabel("—")
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            grid.addWidget(name, row, 0)
            grid.addWidget(value, row, 1)
            self._detail_labels[key] = value
        grid.setColumnStretch(1, 1)
        card_layout.addLayout(grid)

        buttons = QHBoxLayout()
        self.refresh_btn = QPushButton("刷新设备")
        self.refresh_btn.clicked.connect(self.refresh)
        self.connect_btn = QPushButton("连接设备")
        self.connect_btn.setObjectName("primary")
        self.connect_btn.clicked.connect(self.connect_requested.emit)
        self.disconnect_btn = QPushButton("断开")
        self.disconnect_btn.setObjectName("danger")
        self.disconnect_btn.clicked.connect(self.disconnect_requested.emit)
        self.disconnect_btn.setEnabled(False)
        buttons.addWidget(self.refresh_btn)
        buttons.addWidget(self.connect_btn)
        buttons.addWidget(self.disconnect_btn)
        buttons.addStretch(1)
        card_layout.addLayout(buttons)
        outer.addWidget(card)

        tip = Card()
        tip_layout = QVBoxLayout(tip)
        tip_layout.setContentsMargins(18, 14, 18, 14)
        tip_title = QLabel("连接前检查")
        tip_title.setObjectName("cardTitle")
        tip_layout.addWidget(tip_title)
        for text in (
            "模拟器已启动，且在设置里开启了 ADB 调试；",
            "游戏已登录到主界面（或任意可识别页面）；",
            "多开会列出所有实例，优先选中 ADB 就绪的实例；",
            "可在下拉框里切换到其他实例后再连接。",
        ):
            row = QLabel(f"·  {text}")
            row.setObjectName("muted")
            row.setWordWrap(True)
            tip_layout.addWidget(row)
        outer.addWidget(tip)
        outer.addStretch(1)

    def bind(self, session: DeviceSession) -> None:
        self._session = session

    def set_busy(self, busy: bool, text: str = "") -> None:
        self.refresh_btn.setEnabled(not busy)
        self.connect_btn.setEnabled(not busy and not self._connected and self._selected_info() is not None)
        self.device_combo.setEnabled(not busy and not self._connected and bool(self._devices))
        if busy:
            self.pill.set_state("busy", text or "处理中…")

    def show_devices(self, devices: object) -> None:
        self.set_busy(False)
        self._devices = list(devices) if isinstance(devices, (list, tuple)) else []
        self.device_combo.blockSignals(True)
        self.device_combo.clear()
        for info in self._devices:
            self.device_combo.addItem(self._combo_text(info), info)
        self.count_label.setText(f"{len(self._devices)} 个")

        if not self._devices:
            self.device_combo.blockSignals(False)
            self.device_combo.setEnabled(False)
            self.device_name.setText("未发现可用设备")
            self.pill.set_state("error", "未发现")
            for label in self._detail_labels.values():
                label.setText("—")
            self.connect_btn.setEnabled(False)
            return

        selected = 0
        current = self._session.info if self._session is not None else None
        if current is not None:
            for index, info in enumerate(self._devices):
                if info == current:
                    selected = index
                    break
        else:
            for index, info in enumerate(self._devices):
                if info.running and info.adb_ready:
                    selected = index
                    break
        self.device_combo.setCurrentIndex(selected)
        self.device_combo.blockSignals(False)
        self._on_device_changed(selected)

    @staticmethod
    def _combo_text(info: Any) -> str:
        suffix = " · ADB 就绪" if info.running and info.adb_ready else ""
        return f"{info.label}    {info.address}{suffix}"

    def _selected_info(self) -> Any:
        return self.device_combo.currentData()

    def _on_device_changed(self, index: int) -> None:
        info = self._selected_info()
        if info is None:
            return
        if self._session is not None and not self._connected:
            self._session.info = info
        self._show_device(info)

    def _show_device(self, info: Any) -> None:
        self.device_name.setText(info.label)
        self._detail_labels["address"].setText(info.address)
        self._detail_labels["emulator"].setText(info.emulator)
        self._detail_labels["adb"].setText(str(info.adb_path))
        self._detail_labels["resolution"].setText("—")
        self._detail_labels["speed"].setText("—")
        if info.running and info.adb_ready:
            self.pill.set_state("ok", "ADB 就绪")
        elif info.running:
            self.pill.set_state("warn", "ADB 未就绪")
        else:
            self.pill.set_state("warn", "未启动")
        self.connect_btn.setEnabled(
            not self._connected and info.running and info.adb_ready
        )
        self.disconnect_btn.setEnabled(self._connected)

    def set_connected(self, data: dict[str, Any]) -> None:
        self.set_busy(False)
        info = data["info"]
        width, height = data.get("size", (0, 0))
        ms = data.get("ms", 0.0)
        self._connected = True
        self.device_name.setText(info.label)
        self._detail_labels["resolution"].setText(f"{width} × {height}")
        self._detail_labels["speed"].setText(f"{ms:.1f} ms")
        self.pill.set_state("ok", "已连接")
        self.refresh_btn.setEnabled(False)
        self.device_combo.setEnabled(False)
        self.connect_btn.setEnabled(False)
        self.disconnect_btn.setEnabled(True)

    def set_disconnected(self) -> None:
        self._connected = False
        self.pill.set_state("idle", "未连接")
        self.refresh_btn.setEnabled(True)
        self.device_combo.setEnabled(bool(self._devices))
        info = self._selected_info()
        self.connect_btn.setEnabled(bool(info and info.running and info.adb_ready))
        self.disconnect_btn.setEnabled(False)

    def show_error(self, message: str) -> None:
        self.set_busy(False)
        self.pill.set_state("error", "失败")
        self.device_name.setText(message)
        self.connect_btn.setEnabled(False)

    def refresh(self) -> None:
        if self._session is None:
            return
        if self._worker is not None and self._worker.isRunning():
            return
        self.set_busy(True, "探测中…")
        worker = DeviceWorker(self._session, "probe", self)
        self._worker = worker
        worker.done.connect(self.show_devices)
        worker.failed.connect(self.show_error)
        worker.finished.connect(self._clear_worker)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _clear_worker(self) -> None:
        self._worker = None

    def shutdown(self) -> None:
        worker = self._worker
        if worker is not None and worker.isRunning():
            worker.wait(15000)
        self._worker = None


# ---------------------------------------------------------------------------
# 任务页
# ---------------------------------------------------------------------------


class TaskListWidget(QListWidget):
    """支持内部拖动排序，并在 drop 后保留多选项。"""

    order_changed = Signal()

    @staticmethod
    def _task_name(item: QListWidgetItem | None) -> str:
        if item is None:
            return ""
        task = item.data(Qt.ItemDataRole.UserRole)
        return str(getattr(task, "name", "") or "")

    def dropEvent(self, event) -> None:  # noqa: N802
        selected = {
            self._task_name(item) for item in self.selectedItems() if self._task_name(item)
        }
        current = self._task_name(self.currentItem())
        super().dropEvent(event)
        # InternalMove 会重建行，Qt 不保证选中状态跟着走；按任务名恢复。
        self.clearSelection()
        current_item: QListWidgetItem | None = None
        for row in range(self.count()):
            item = self.item(row)
            name = self._task_name(item)
            if name and name in selected:
                item.setSelected(True)
            if name and name == current:
                current_item = item
        if current_item is not None:
            self.setCurrentItem(current_item)
        self.order_changed.emit()


class TaskFeaturesDialog(QDialog):
    """功能介绍弹窗：按功能要点依次罗列（不把一整段长文直接丢给用户）。

    ``blocks`` 是 ``[(任务标题, [要点, ...]), ...]``：单选一个任务就一块；
    多选时按队列顺序每个任务一块，带序号标题。
    """

    def __init__(
        self, blocks: list[tuple[str, list[str]]], parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("功能介绍")
        self.setModal(True)
        self.setMinimumWidth(520)
        self.setMaximumWidth(640)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(12)

        header = QLabel("功能介绍")
        header.setObjectName("deviceName")
        layout.addWidget(header)
        if len(blocks) > 1:
            order_hint = QLabel("已选多个任务，按执行顺序依次列出：")
            order_hint.setObjectName("muted")
            order_hint.setWordWrap(True)
            layout.addWidget(order_hint)

        scroll = QScrollArea()
        scroll.setObjectName("pageScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        col = QVBoxLayout(content)
        col.setContentsMargins(0, 0, 4, 0)
        col.setSpacing(10)
        self._point_labels: list[QLabel] = []
        for block_index, (title, points) in enumerate(blocks):
            if len(blocks) > 1:
                head = QLabel(f"{block_index + 1}. {title}")
                head.setObjectName("featureTitle")
                head.setWordWrap(True)
                col.addWidget(head)
            if not points:
                empty = QLabel("（暂无功能要点）")
                empty.setObjectName("muted")
                col.addWidget(empty)
                continue
            for point in points:
                row = QHBoxLayout()
                row.setContentsMargins(0, 0, 0, 0)
                row.setSpacing(8)
                bullet = QLabel("•")
                bullet.setObjectName("featureBullet")
                bullet.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
                bullet.setFixedWidth(12)
                row.addWidget(bullet, 0, Qt.AlignmentFlag.AlignTop)
                text = QLabel(point)
                text.setObjectName("featurePoint")
                text.setWordWrap(True)
                text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                text.setSizePolicy(
                    QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
                )
                row.addWidget(text, 1)
                col.addLayout(row)
                self._point_labels.append(text)
        col.addStretch(1)
        scroll.setWidget(content)
        scroll.setMinimumHeight(120)
        scroll.setMaximumHeight(430)
        layout.addWidget(scroll, 1)

        footer = QHBoxLayout()
        footer.addStretch(1)
        close_btn = QPushButton("关闭")
        close_btn.setObjectName("primary")
        close_btn.setDefault(True)
        close_btn.clicked.connect(self.accept)
        footer.addWidget(close_btn)
        layout.addLayout(footer)

        self.setMinimumHeight(220)
        self.resize(560, 380)

    def points(self) -> list[str]:
        """弹窗里逐条罗列的功能要点文本（测试与无障碍读取用）。"""
        return [label.text() for label in self._point_labels]

    def popup(self) -> int:
        """居中弹在父窗口中央再模态显示。"""
        parent = self.parentWidget()
        if parent is not None:
            geo = parent.window().frameGeometry()
            self.adjustSize()
            self.move(
                geo.center().x() - self.width() // 2,
                geo.center().y() - self.height() // 2,
            )
        return self.exec()


class _SupportFields:
    """任务页「指定助战」三项控件（从者 / 礼装 / 好友，三项均可留空）。

    刷量子本与每日任务共用这一套控件与读写逻辑（``TaskSupportConfig``），
    只是保存目标不同：刷量子本存 ``TaskSupportStore``（按任务 entry 分键），
    每日任务存 ``config/daily.json`` 的 support_* 字段。
    """

    def __init__(
        self,
        parent: QWidget,
        entries: list[Any],
        ce_entries: list[tuple[int, str, int]],
        role_name: int,
        on_changed,
    ) -> None:
        self._entries = entries
        self._ce_entries = ce_entries
        self._role_name = role_name
        self._on_changed = on_changed

        self.servant = QComboBox(parent)
        self.servant.setEditable(True)
        self.servant.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.servant.setMaxVisibleItems(18)
        self.servant.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.servant.setMinimumContentsLength(26)
        self.servant.lineEdit().setPlaceholderText("留空 = 不指定；例：摩根")
        servant_completer = QCompleter(self.servant.model(), parent)
        servant_completer.setFilterMode(Qt.MatchFlag.MatchContains)
        servant_completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        servant_completer.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        self.servant.setCompleter(servant_completer)
        self.servant.addItem("（不指定）", None)
        for entry in entries:
            self.servant.addItem(
                f"{entry.display_name} · {entry.class_name} · ★{entry.rarity}",
                entry.servant_id,
            )
            self.servant.setItemData(
                self.servant.count() - 1, entry.display_name, role_name
            )

        self.ce = QComboBox(parent)
        self.ce.setEditable(True)
        self.ce.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.ce.setMaxVisibleItems(18)
        self.ce.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.ce.setMinimumContentsLength(26)
        self.ce.lineEdit().setPlaceholderText("留空 = 不指定；例：万华镜")
        ce_completer = QCompleter(self.ce.model(), parent)
        ce_completer.setFilterMode(Qt.MatchFlag.MatchContains)
        ce_completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        ce_completer.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        self.ce.setCompleter(ce_completer)
        self.ce.addItem("（不指定）", None)
        for ce_id, name, rarity in ce_entries:
            label = f"{name} · ★{rarity}" if rarity else name
            self.ce.addItem(label, ce_id)
            self.ce.setItemData(self.ce.count() - 1, name, role_name)

        self.friend = QLineEdit(parent)
        self.friend.setPlaceholderText("可选；例：伊兰迪斯")

        self.servant.currentIndexChanged.connect(self._changed)
        self.servant.lineEdit().editingFinished.connect(self._changed)
        self.ce.currentIndexChanged.connect(self._changed)
        self.ce.lineEdit().editingFinished.connect(self._changed)
        self.friend.editingFinished.connect(self._changed)

    def _changed(self, *_args) -> None:
        """任一控件变化时回调（由所属卡片决定保存到哪里）。"""
        if callable(self._on_changed):
            self._on_changed()

    def add_rows(self, form: QFormLayout) -> None:
        """把「从者 / 礼装 / 好友」三行加到表单。"""
        form.addRow("从者", self.servant)
        form.addRow("礼装", self.ce)
        form.addRow("好友", self.friend)

    def widgets(self) -> tuple[QComboBox, QComboBox, QLineEdit]:
        return self.servant, self.ce, self.friend

    def current(self) -> TaskSupportConfig:
        """从三个控件读出当前指定助战（留空 = 不指定）。"""
        index = self.servant.currentIndex()
        servant = self.servant.currentText().strip()
        ids: tuple[str, ...] = ()
        if index == 0:
            servant = ""
        elif index > 0:
            servant = str(self.servant.itemData(index, self._role_name) or servant)
            raw_id = self.servant.itemData(index)
            if raw_id is not None:
                ids = (str(raw_id),)
        elif servant == "（不指定）":
            servant = ""

        ce_index = self.ce.currentIndex()
        ce = self.ce.currentText().strip()
        ce_ids: tuple[str, ...] = ()
        if ce_index == 0:
            ce = ""
        elif ce_index > 0:
            ce = str(self.ce.itemData(ce_index, self._role_name) or ce)
            raw_ce_id = self.ce.itemData(ce_index)
            if raw_ce_id is not None:
                ce_ids = (str(raw_ce_id),)
        elif ce == "（不指定）":
            ce = ""

        return TaskSupportConfig(
            servant=servant,
            servant_ids=ids,
            ce=ce,
            ce_ids=ce_ids,
            friend=self.friend.text().strip(),
        ).normalized()

    def load(self, cfg: TaskSupportConfig) -> None:
        """把配置回填到三个控件（回填期间屏蔽信号，避免触发自动保存）。"""
        widgets = self.widgets()
        for widget in widgets:
            widget.blockSignals(True)
        try:
            self.servant.setCurrentIndex(0)
            if cfg.servant_ids and str(cfg.servant_ids[0]).isdigit():
                found = self.servant.findData(int(cfg.servant_ids[0]))
                if found >= 0:
                    self.servant.setCurrentIndex(found)
            if self.servant.currentIndex() <= 0 and cfg.servant:
                self.servant.setEditText(cfg.servant)
                exact = [
                    e
                    for e in self._entries
                    if e.display_name == cfg.servant or e.name == cfg.servant
                ]
                if len(exact) == 1:
                    found = self.servant.findData(exact[0].servant_id)
                    if found >= 0:
                        self.servant.setCurrentIndex(found)

            self.ce.setCurrentIndex(0)
            if cfg.ce_ids and str(cfg.ce_ids[0]).isdigit():
                found = self.ce.findData(int(cfg.ce_ids[0]))
                if found >= 0:
                    self.ce.setCurrentIndex(found)
            if self.ce.currentIndex() <= 0 and cfg.ce:
                self.ce.setEditText(cfg.ce)
                exact_ce = [item for item in self._ce_entries if item[1] == cfg.ce]
                if len(exact_ce) == 1:
                    found = self.ce.findData(exact_ce[0][0])
                    if found >= 0:
                        self.ce.setCurrentIndex(found)

            self.friend.setText(cfg.friend)
        finally:
            for widget in widgets:
                widget.blockSignals(False)


class TaskPage(QWidget):
    start_requested = Signal(object)  # list[TaskSpec]（区服在设置页统一管理）

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._tasks: list[TaskSpec] = []
        self._connected = False
        self._support_store = TaskSupportStore()
        self._daily_store = DailyQuestConfigStore()
        # 多个魔神柱任务各自独立保存运行次数/无限/果实与指定助战；
        # `_demon_store` 保持指向旧 δ 任务（兼容既有测试对它的替换）。
        self._demon_store = DemonPillarConfigStore()
        self._demon_gamma_store = DemonPillarConfigStore(entry=DEMON_TASK_ENTRY_GAMMA)
        self._demon_beta_store = DemonPillarConfigStore(entry=DEMON_TASK_ENTRY_BETA)
        self._demon_current_entry = DEMON_TASK_ENTRY
        self._support_index = _build_index()
        self._support_entries = (
            self._support_index.all_entries() if self._support_index is not None else []
        )
        self._support_ce_entries = _build_ce_entries()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(28, 24, 28, 24)
        outer.setSpacing(16)

        title = QLabel("选择任务")
        title.setObjectName("pageTitle")
        subtitle = QLabel(
            "任务来自 interface.json。Ctrl / Shift 可多选，拖动任务可调整顺序；"
            "开始后会按列表顺序依次执行，资源只加载一次。区服资源在「设置 → 常规」里统一选择。"
        )
        subtitle.setObjectName("muted")
        subtitle.setWordWrap(True)
        outer.addWidget(title)
        outer.addWidget(subtitle)

        body = QHBoxLayout()
        body.setSpacing(16)

        left = Card()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(14, 14, 14, 14)
        left_layout.setSpacing(10)
        list_head = QHBoxLayout()
        list_head.addWidget(QLabel("可用任务"))
        list_head.addStretch(1)
        self.selected_label = QLabel("已选 0 个")
        self.selected_label.setObjectName("muted")
        list_head.addWidget(self.selected_label)
        self.count_label = QLabel("0 个")
        self.count_label.setObjectName("muted")
        list_head.addWidget(self.count_label)
        left_layout.addLayout(list_head)

        self.list = TaskListWidget()
        self.list.setObjectName("taskList")
        self.list.setSpacing(6)
        self.list.setWordWrap(True)
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.list.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.list.setDragEnabled(True)
        self.list.setAcceptDrops(True)
        self.list.setDropIndicatorShown(True)
        self.list.setDragDropOverwriteMode(False)
        self.list.itemSelectionChanged.connect(self._on_selection_changed)
        self.list.order_changed.connect(self._on_order_changed)
        left_layout.addWidget(self.list, 1)
        drag_hint = QLabel("Ctrl / Shift 多选 · 拖动排序 · 按从上到下的顺序执行")
        drag_hint.setObjectName("muted")
        drag_hint.setWordWrap(True)
        left_layout.addWidget(drag_hint)
        body.addWidget(left, 3)

        right = Card()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(22, 20, 22, 20)
        right_layout.setSpacing(12)
        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        self.detail_title = QLabel("请选择任务")
        self.detail_title.setObjectName("deviceName")
        self.detail_title.setWordWrap(True)
        title_row.addWidget(self.detail_title, 1)
        # 功能简述不再铺在侧栏里：只留一个「功能介绍」按钮，点击后在中央弹窗按要点罗列
        self.features_btn = QPushButton("功能介绍")
        self.features_btn.setObjectName("flat")
        self.features_btn.setToolTip("查看所选任务的功能要点")
        self.features_btn.clicked.connect(self._open_features)
        self.features_btn.setVisible(False)
        title_row.addWidget(self.features_btn, 0, Qt.AlignmentFlag.AlignTop)
        right_layout.addLayout(title_row)

        # 只放操作提示 / 多选队列顺序（单任务时隐藏；功能简述在弹窗里）
        self.detail_desc = QLabel("")
        self.detail_desc.setObjectName("muted")
        self.detail_desc.setWordWrap(True)
        right_layout.addWidget(self.detail_desc)

        meta = QGridLayout()
        meta.setHorizontalSpacing(14)
        meta.setVerticalSpacing(8)
        self.entry_label = QLabel("—")
        self.group_label = QLabel("—")
        for row, (name, value) in enumerate((("入口", self.entry_label), ("分组", self.group_label))):
            meta.addWidget(QLabel(name), row, 0)
            meta.addWidget(value, row, 1)
        meta.setColumnStretch(1, 1)
        right_layout.addLayout(meta)

        # 任务级设置框：每日任务（类别/副本/难度/次数/果实 + 指定助战）与刷量子本（指定助战）
        self._daily_box = self._build_daily_box()
        right_layout.addWidget(self._daily_box)
        self._daily_support_box, self._daily_support_fields = self._make_support_card(
            "每日任务 · 指定助战",
            "仅用于「每日任务」任务；三项均可留空——留空时按「设置 → 助战选择」的全局助战执行。",
            self._on_daily_changed,
        )
        self._daily_support_servant = self._daily_support_fields.servant
        self._daily_support_ce = self._daily_support_fields.ce
        self._daily_support_friend = self._daily_support_fields.friend
        self._daily_support_box.setVisible(False)
        right_layout.addWidget(self._daily_support_box)

        self._support_box = self._build_support_box()
        right_layout.addWidget(self._support_box)

        # 魔神柱战 · 运行次数（1~99）+ 任务级指定助战（与刷量子本同一套控件）
        self._demon_box = self._build_demon_box()
        right_layout.addWidget(self._demon_box)
        self._demon_support_box, self._demon_support_fields = self._make_support_card(
            "魔神柱战 · 指定助战",
            "仅用于当前魔神柱战任务（马亚尔 δ / 旋涡γ / 阔边帽β 各自独立保存）；三项均可留空——"
            "留空时按「设置 → 助战选择」的全局助战执行。",
            self._on_demon_support_changed,
        )
        self._demon_support_status = QLabel("")
        self._demon_support_status.setObjectName("muted")
        self._demon_support_status.setWordWrap(True)
        self._demon_support_box.layout().addWidget(self._demon_support_status)
        self._demon_support_box.setVisible(False)
        right_layout.addWidget(self._demon_support_box)

        right_layout.addStretch(1)
        self.start_btn = QPushButton("开始任务")
        self.start_btn.setObjectName("primary")
        self.start_btn.setMinimumHeight(42)
        self.start_btn.setToolTip("请先在“连接设备”页连接模拟器")
        self.start_btn.clicked.connect(self._emit_start)
        self.start_btn.setEnabled(False)
        right_layout.addWidget(self.start_btn)
        body.addWidget(right, 2)
        outer.addLayout(body, 1)

    _SUPPORT_ROLE_NAME = int(Qt.ItemDataRole.UserRole) + 2

    def _make_support_card(
        self, title_text: str, hint_text: str, on_changed
    ) -> tuple[Card, _SupportFields]:
        """构造一张「指定助战」卡片（标题 + 说明 + 从者/礼装/好友），任务页两处共用。"""
        box = Card()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)

        title = QLabel(title_text)
        title.setStyleSheet("font-size:13px;font-weight:600;")
        layout.addWidget(title)

        hint = QLabel(hint_text)
        hint.setWordWrap(True)
        hint.setObjectName("muted")
        layout.addWidget(hint)

        form = QFormLayout()
        form.setSpacing(8)
        fields = _SupportFields(
            self,
            self._support_entries,
            self._support_ce_entries,
            self._SUPPORT_ROLE_NAME,
            on_changed,
        )
        fields.add_rows(form)
        layout.addLayout(form)
        return box, fields

    def _build_support_box(self) -> QWidget:
        """刷量子本的任务级「指定助战」框（从者 / 礼装 / 好友，三项均可留空）。"""
        box, fields = self._make_support_card(
            "刷量子本 · 指定助战",
            "仅用于「刷量子本」任务；三项均可留空——留空时按「设置 → 助战选择」的全局助战执行。",
            self._on_task_support_changed,
        )
        self._support_fields = fields
        # 兼容既有属性名（测试与旧代码直接读 page._support_servant 等）
        self._support_servant = fields.servant
        self._support_ce = fields.ce
        self._support_friend = fields.friend
        self._support_status = QLabel("")
        self._support_status.setObjectName("muted")
        self._support_status.setWordWrap(True)
        box.layout().addWidget(self._support_status)
        box.setVisible(False)
        return box

    def _build_daily_box(self) -> QWidget:
        """每日任务的任务级设置框：副本类别 / 副本选择 / 难度 / 运行次数 / 指定果实。

        修改即自动保存到 config/daily.json（与刷量子本指定助战框一样不需要保存按钮）。
        """
        box = Card()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)

        title = QLabel("每日任务设置")
        title.setStyleSheet("font-size:13px;font-weight:600;")
        layout.addWidget(title)

        hint = QLabel(
            "仅用于「每日任务」任务；修改后自动保存。AP 不足时自动吃指定果实，"
            "运行次数 1~99，每轮完整执行一次每日任务。"
        )
        hint.setWordWrap(True)
        hint.setObjectName("muted")
        layout.addWidget(hint)

        form = QFormLayout()
        form.setSpacing(8)

        self._daily_category = QComboBox()
        for value in CATEGORY_CHOICES:
            self._daily_category.addItem(CATEGORY_SHORT_LABELS[value], value)
        form.addRow("副本类别", self._daily_category)

        self._daily_quest = QComboBox()
        form.addRow("副本选择", self._daily_quest)

        self._daily_difficulty = QComboBox()
        for difficulty in DIFFICULTIES:
            self._daily_difficulty.addItem(difficulty, difficulty)
        form.addRow("难度", self._daily_difficulty)

        self._daily_runs = QSpinBox()
        self._daily_runs.setRange(RUNS_MIN, RUNS_MAX)
        self._daily_runs.setValue(DEFAULT_RUNS)
        self._daily_runs.setSuffix(" 次")
        form.addRow("运行次数", self._daily_runs)

        self._daily_fruit = QComboBox()
        for fruit in FRUIT_CHOICES:
            self._daily_fruit.addItem(fruit, fruit)
        form.addRow("AP 不足吃", self._daily_fruit)
        self._daily_smart = QCheckBox("启用智能通关（实验）")
        self._daily_smart.setToolTip(
            "需先在左侧「智能通关」页生成方案并点击「设为当前战斗方案」；"
            "启用后本任务选关成功会交给智能通关实机脚本，方案编队须与当前出战从者一致。"
        )
        form.addRow("战斗模式", self._daily_smart)
        layout.addLayout(form)

        self._daily_status = QLabel("")
        self._daily_status.setObjectName("muted")
        self._daily_status.setWordWrap(True)
        layout.addWidget(self._daily_status)

        self._daily_category.currentIndexChanged.connect(self._on_daily_category_changed)
        self._daily_quest.currentIndexChanged.connect(self._on_daily_changed)
        self._daily_difficulty.currentIndexChanged.connect(self._on_daily_changed)
        self._daily_runs.valueChanged.connect(self._on_daily_changed)
        self._daily_fruit.currentIndexChanged.connect(self._on_daily_changed)
        self._daily_smart.stateChanged.connect(self._on_daily_changed)
        box.setVisible(False)
        return box

    # ---- 刷量子本 · 指定助战 ----

    def _current_task_support(self) -> TaskSupportConfig:
        """从右侧栏三个控件读出「刷量子本」的任务级助战设置（留空 = 不指定）。"""
        return self._support_fields.current()

    def _load_task_support(self) -> None:
        cfg = self._support_store.load(TASK_QP_ENTRY)
        self._support_fields.load(cfg)
        self._support_status.setText(f"当前：{cfg.describe()}")

    def _on_task_support_changed(self, *_args) -> None:
        if not hasattr(self, "_support_box") or self._support_box.isHidden():
            return
        cfg = self._support_store.set(TASK_QP_ENTRY, self._current_task_support())
        self._support_status.setText(
            f"已保存（仅刷量子本）：{cfg.describe() if cfg.has_support() else '未指定，使用全局助战选择'}"
        )

    def _build_demon_box(self) -> QWidget:
        """魔神柱战的任务级设置框：运行次数 1~99 / 无限次数（修改即自动保存）。"""
        box = Card()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)

        title = QLabel("魔神柱战设置")
        title.setStyleSheet("font-size:13px;font-weight:600;")
        layout.addWidget(title)

        hint = QLabel(
            "仅用于魔神柱战系列任务（马亚尔 δ / 旋涡γ / 阔边帽β 各自独立保存）；修改后自动保存。"
            "每轮打一次对应终章 2.0 魔神柱关卡，使用各自固定打法脚本；AP 不足时"
            "自动吃指定果实，运行次数 > 1 或勾选「无限次数」时胜利后自动选择"
            "连续作战（连续出击时体力不足会自动吃果实后直接进入助战选择页）。"
            "无限次数会持续循环，直到手动停止或任务失败；如同时排队多个任务，"
            "建议把魔神柱战放在最后。"
        )
        hint.setWordWrap(True)
        hint.setObjectName("muted")
        layout.addWidget(hint)

        form = QFormLayout()
        form.setSpacing(8)
        self._demon_runs = QSpinBox()
        self._demon_runs.setRange(RUNS_MIN, RUNS_MAX)
        self._demon_runs.setValue(DEFAULT_RUNS)
        self._demon_runs.setSuffix(" 次")
        self._demon_runs.valueChanged.connect(self._on_demon_changed)
        form.addRow("运行次数", self._demon_runs)

        self._demon_infinite = QCheckBox("无限次数（手动停止或失败时结束）")
        self._demon_infinite.toggled.connect(self._on_demon_changed)
        form.addRow("无限次数", self._demon_infinite)

        self._demon_fruit = QComboBox()
        for fruit in FRUIT_CHOICES:
            self._demon_fruit.addItem(fruit, fruit)
        self._demon_fruit.currentIndexChanged.connect(self._on_demon_changed)
        form.addRow("AP 不足吃", self._demon_fruit)
        layout.addLayout(form)

        self._demon_status = QLabel("")
        self._demon_status.setObjectName("muted")
        self._demon_status.setWordWrap(True)
        layout.addWidget(self._demon_status)
        box.setVisible(False)
        return box

    # ---- 魔神柱战设置（按当前任务 entry 读写各自的配置） ----

    def _demon_store_for(self, entry: str | None = None) -> DemonPillarConfigStore:
        """返回指定魔神柱任务对应的配置存储；默认取当前右栏选中的任务。"""
        key = str(entry or self._demon_current_entry or DEMON_TASK_ENTRY)
        if key == DEMON_TASK_ENTRY_GAMMA:
            return self._demon_gamma_store
        if key == DEMON_TASK_ENTRY_BETA:
            return self._demon_beta_store
        return self._demon_store

    def _load_demon(self) -> None:
        """从当前魔神柱任务对应的配置文件回填右侧栏控件（屏蔽信号）。"""
        store = self._demon_store_for()
        cfg = store.load()
        self._demon_runs.blockSignals(True)
        self._demon_infinite.blockSignals(True)
        self._demon_fruit.blockSignals(True)
        try:
            self._demon_runs.setValue(cfg.runs)
            self._demon_infinite.setChecked(bool(cfg.infinite))
            self._demon_runs.setEnabled(not cfg.infinite)
            idx = self._demon_fruit.findData(cfg.fruit)
            if idx >= 0:
                self._demon_fruit.setCurrentIndex(idx)
        finally:
            self._demon_runs.blockSignals(False)
            self._demon_infinite.blockSignals(False)
            self._demon_fruit.blockSignals(False)
        self._demon_status.setText(f"当前：{store.describe(cfg)}")

    def _on_demon_changed(self, *_args) -> None:
        """运行次数/无限开关/果实变化：自动保存当前魔神柱任务的配置并刷新预览。"""
        if not hasattr(self, "_demon_box") or self._demon_box.isHidden():
            return
        store = self._demon_store_for()
        spec = spec_for_entry(self._demon_current_entry) or SPEC_DELTA
        fruit = self._demon_fruit.currentData() or self._demon_fruit.currentText()
        infinite = bool(self._demon_infinite.isChecked())
        self._demon_runs.setEnabled(not infinite)
        cfg = store.set(
            DemonPillarConfig(
                runs=int(self._demon_runs.value()),
                fruit=str(fruit),
                infinite=infinite,
            )
        )
        self._demon_status.setText(
            f"已保存（仅{spec.task_name}）：{store.describe(cfg)}"
        )

    def demon_runs(self, entry: str | None = None) -> int:
        """当前/指定魔神柱任务的有限运行次数（开始任务时按 entry 展开队列）。"""
        try:
            return self._demon_store_for(entry).load().runs
        except Exception:  # noqa: BLE001
            return DEFAULT_RUNS

    def demon_infinite(self, entry: str | None = None) -> bool:
        """当前/指定魔神柱任务是否设置为无限次数运行。"""
        try:
            return bool(self._demon_store_for(entry).load().normalized().infinite)
        except Exception:  # noqa: BLE001
            return False

    def demon_config(self, entry: str) -> tuple[int, bool]:
        """某个魔神柱任务的 ``(运行次数, 是否无限)``，供队列展开使用。"""
        return self.demon_runs(entry), self.demon_infinite(entry)

    # ---- 魔神柱战 · 指定助战 ----

    def _load_demon_support(self) -> None:
        """回填当前魔神柱任务的任务级指定助战（存 config/task_support.json）。"""
        cfg = self._support_store.load(self._demon_current_entry)
        self._demon_support_fields.load(cfg)
        self._demon_support_status.setText(f"当前：{cfg.describe()}")

    def _on_demon_support_changed(self, *_args) -> None:
        """魔神柱指定助战变化：按当前任务 entry 单独保存，不影响其他任务/全局设置。"""
        if not hasattr(self, "_demon_support_box") or self._demon_support_box.isHidden():
            return
        spec = spec_for_entry(self._demon_current_entry) or SPEC_DELTA
        cfg = self._support_store.set(
            self._demon_current_entry, self._demon_support_fields.current()
        )
        self._demon_support_status.setText(
            f"已保存（仅{spec.task_name}）："
            f"{cfg.describe() if cfg.has_support() else '未指定，使用全局助战选择'}"
        )

    # ---- 每日任务设置 ----

    def _refresh_daily_quests(self, category: str, selected: str = "") -> None:
        """按副本类别重建「副本选择」下拉，并尽量选中 selected（非法值回落自动项）。"""
        self._daily_quest.blockSignals(True)
        try:
            self._daily_quest.clear()
            for option in quest_options(category):
                self._daily_quest.addItem(option.label, option.value)
            target = normalize_quest(category, selected)
            index = self._daily_quest.findData(target)
            if index < 0:
                index = 0
            self._daily_quest.setCurrentIndex(index)
        finally:
            self._daily_quest.blockSignals(False)

    def _daily_current_config(self) -> DailyQuestConfig:
        """从右侧栏每日任务控件读出完整配置（含指定助战三项）。"""
        support = self._daily_support_fields.current()
        return DailyQuestConfig(
            category=str(self._daily_category.currentData() or DEFAULT_CATEGORY),
            difficulty=str(self._daily_difficulty.currentData() or DEFAULT_DIFFICULTY),
            quest=str(self._daily_quest.currentData() or ""),
            runs=int(self._daily_runs.value()),
            fruit=str(self._daily_fruit.currentData() or DEFAULT_FRUIT),
            support_servant=support.servant,
            support_servant_ids=support.servant_ids,
            support_ce=support.ce,
            support_ce_ids=support.ce_ids,
            support_friend=support.friend,
            smart_plan=bool(self._daily_smart.isChecked()),
        ).normalized()

    def _refresh_daily_status(self, cfg: DailyQuestConfig) -> None:
        self._daily_status.setText(f"当前：{cfg.describe(today_weekday())}")

    def _load_daily(self) -> None:
        """从 config/daily.json 回填每日任务右侧栏所有控件（屏蔽信号）。"""
        cfg = self._daily_store.load()
        widgets = (
            self._daily_category,
            self._daily_difficulty,
            self._daily_runs,
            self._daily_fruit,
            self._daily_smart,
        )
        for widget in widgets:
            widget.blockSignals(True)
        try:
            found = self._daily_category.findData(cfg.category)
            if found >= 0:
                self._daily_category.setCurrentIndex(found)
            self._refresh_daily_quests(cfg.category, cfg.quest)
            found = self._daily_difficulty.findData(cfg.difficulty)
            if found >= 0:
                self._daily_difficulty.setCurrentIndex(found)
            self._daily_runs.setValue(cfg.runs)
            found = self._daily_fruit.findData(cfg.fruit)
            if found >= 0:
                self._daily_fruit.setCurrentIndex(found)
            self._daily_smart.setChecked(bool(cfg.smart_plan))
        finally:
            for widget in widgets:
                widget.blockSignals(False)
        self._daily_support_fields.load(
            TaskSupportConfig(
                servant=cfg.support_servant,
                servant_ids=cfg.support_servant_ids,
                ce=cfg.support_ce,
                ce_ids=cfg.support_ce_ids,
                friend=cfg.support_friend,
            )
        )
        self._refresh_daily_status(cfg)

    def _on_daily_category_changed(self, *_args) -> None:
        """切换副本类别：按新类别重建副本选择（默认自动/唯一项），再自动保存。"""
        if not hasattr(self, "_daily_box"):
            return
        category = str(self._daily_category.currentData() or DEFAULT_CATEGORY)
        self._refresh_daily_quests(category, "")
        self._on_daily_changed()

    def _on_daily_changed(self, *_args) -> None:
        """任一每日任务控件变化：自动保存 config/daily.json 并刷新预览行。"""
        if not hasattr(self, "_daily_box") or self._daily_box.isHidden():
            return
        cfg = self._daily_store.set(self._daily_current_config())
        self._refresh_daily_status(cfg)

    def daily_runs(self) -> int:
        """每日任务当前设置的运行次数（开始任务时按它展开队列）。"""
        try:
            return self._daily_store.load().runs
        except Exception:  # noqa: BLE001
            return DEFAULT_RUNS

    # ---- 任务列表 / 选择 ----

    def load(self, tasks: list[TaskSpec]) -> None:
        self._tasks = tasks
        self.list.clear()
        for task in tasks:
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, task)
            # 可用任务列表只显示任务名（功能简述在右侧栏「功能介绍」弹窗里按要点罗列）
            item.setText(task.label)
            item.setSizeHint(QSize(0, 44))
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsDragEnabled)
            self.list.addItem(item)
        self.count_label.setText(f"共 {len(tasks)} 个")
        if tasks:
            self.list.setCurrentRow(0)
            self._on_selection_changed()
        else:
            self.detail_title.setText("没有可执行任务")
            self._set_detail_hint("请检查 interface.json 的 task 列表。")
            self.features_btn.setVisible(False)
            self.selected_label.setText("已选 0 个")
            self.start_btn.setEnabled(False)

    def selected_tasks(self) -> list[TaskSpec]:
        """按当前列表从上到下的顺序返回选中任务。"""
        items = [item for item in self.list.selectedItems() if item is not None]
        items.sort(key=self.list.row)
        out: list[TaskSpec] = []
        for item in items:
            task = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(task, TaskSpec):
                out.append(task)
        return out

    def _on_order_changed(self) -> None:
        self._tasks = [
            task
            for row in range(self.list.count())
            if isinstance(
                (task := self.list.item(row).data(Qt.ItemDataRole.UserRole)), TaskSpec
            )
        ]
        self._on_selection_changed()

    def _set_detail_hint(self, text: str) -> None:
        """右侧栏提示行：有字才显示，避免单任务时空出一块留白。"""
        self.detail_desc.setText(text)
        self.detail_desc.setVisible(bool(text))

    def _feature_blocks(self) -> list[tuple[str, list[str]]]:
        """当前所选任务的功能要点块：单选 1 块；多选按队列顺序各一块。"""
        return [
            (task.label, task_feature_points(task)) for task in self.selected_tasks()
        ]

    def _open_features(self) -> None:
        blocks = self._feature_blocks()
        if not blocks:
            return
        TaskFeaturesDialog(blocks, self).popup()

    def _hide_task_boxes(self) -> None:
        """隐藏全部任务级设置框（多选 / 未选中 / 其它任务）。"""
        self._support_box.setVisible(False)
        self._daily_box.setVisible(False)
        self._daily_support_box.setVisible(False)
        self._demon_box.setVisible(False)
        self._demon_support_box.setVisible(False)

    def _on_selection_changed(self) -> None:
        tasks = self.selected_tasks()
        self.selected_label.setText(f"已选 {len(tasks)} 个")
        if not tasks:
            self.detail_title.setText("请选择任务")
            self._set_detail_hint("Ctrl / Shift 多选；拖动任务可调整执行顺序。")
            self.entry_label.setText("—")
            self.group_label.setText("—")
            self.features_btn.setVisible(False)
            self._hide_task_boxes()
            self.start_btn.setEnabled(False)
            return
        self.features_btn.setVisible(True)
        if len(tasks) == 1:
            task = tasks[0]
            self.detail_title.setText(task.label)
            self._set_detail_hint("")
            self.entry_label.setText(task.entry)
            self.group_label.setText(task.group or "—")
            is_qp = task.entry == TASK_QP_ENTRY
            is_daily = task.entry == DAILY_TASK_ENTRY
            is_demon = is_demon_entry(task.entry)
            if is_qp:
                self._load_task_support()
            if is_daily:
                self._load_daily()
            if is_demon:
                self._demon_current_entry = task.entry
                self._load_demon()
                self._load_demon_support()
            self._support_box.setVisible(is_qp)
            self._daily_box.setVisible(is_daily)
            self._daily_support_box.setVisible(is_daily)
            self._demon_box.setVisible(is_demon)
            self._demon_support_box.setVisible(is_demon)
        else:
            self.detail_title.setText(f"已选 {len(tasks)} 个任务")
            lines = [
                f"{index}. {task.label}"
                for index, task in enumerate(tasks, start=1)
            ]
            self._set_detail_hint("将按列表顺序依次执行：\n" + "\n".join(lines))
            self.entry_label.setText("按队列顺序")
            self.group_label.setText("—")
            self._hide_task_boxes()
        self.start_btn.setEnabled(self._connected)

    def set_device_connected(self, connected: bool) -> None:
        self._connected = connected
        self.start_btn.setToolTip(
            "" if connected else "请先在“连接设备”页连接模拟器"
        )
        self.start_btn.setEnabled(connected and bool(self.selected_tasks()))

    def current_task(self) -> TaskSpec | None:
        tasks = self.selected_tasks()
        return tasks[0] if tasks else None

    def _emit_start(self) -> None:
        tasks = self.selected_tasks()
        if not tasks or not self._connected:
            return
        if not self._support_box.isHidden():
            self._on_task_support_changed()
        if not self._daily_box.isHidden():
            self._on_daily_changed()
        if not self._demon_box.isHidden():
            self._on_demon_changed()
        if not self._demon_support_box.isHidden():
            self._on_demon_support_changed()
        self.start_requested.emit(tasks)

    def set_running(self, running: bool) -> None:
        self.start_btn.setEnabled(
            not running and self._connected and bool(self.selected_tasks())
        )
        self.list.setEnabled(not running)
        self._support_box.setEnabled(not running)
        self._daily_box.setEnabled(not running)
        self._daily_support_box.setEnabled(not running)
        self._demon_box.setEnabled(not running)
        self._demon_support_box.setEnabled(not running)


# ---------------------------------------------------------------------------
# 数据资源图鉴
# ---------------------------------------------------------------------------


class AtlasImageLoader(QObject):
    """图鉴图片懒加载：先读本地缓存，再按需下载。"""

    ready = Signal(str, object)
    failed = Signal(str)

    def __init__(self, cache_dir: Path, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._cache_dir = cache_dir
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        self._manager = QNetworkAccessManager(self)
        self._pending: dict[str, QNetworkReply] = {}

    def load(self, url: str) -> None:
        if not url.startswith(("http://", "https://")):
            self.failed.emit(url)
            return
        digest = hashlib.sha1(url.encode("utf-8")).hexdigest()
        cached = self._cache_dir / f"{digest}.img"
        if cached.is_file():
            pixmap = QPixmap(str(cached))
            if not pixmap.isNull():
                self.ready.emit(url, pixmap)
                return
        if url in self._pending:
            return
        request = QNetworkRequest(QUrl(url))
        request.setRawHeader(b"User-Agent", b"Trismegistus/atlas")
        reply = self._manager.get(request)
        self._pending[url] = reply
        reply.finished.connect(lambda r=reply, u=url, c=cached: self._finish(r, u, c))

    def _finish(self, reply: QNetworkReply, url: str, cached: Path) -> None:
        try:
            self._pending.pop(url, None)
            if reply.error() != QNetworkReply.NetworkError.NoError:
                self.failed.emit(url)
                return
            data = bytes(reply.readAll())
            pixmap = QPixmap()
            if not data or not pixmap.loadFromData(data):
                self.failed.emit(url)
                return
            try:
                cached.write_bytes(data)
            except OSError:
                pass
            self.ready.emit(url, pixmap)
        finally:
            reply.deleteLater()


class AtlasPage(QWidget):
    """浏览 chaldea 导出的从者、礼装、道具与关卡数据。"""

    def __init__(self, parent: QWidget | None = None, *, image_enabled: bool = True) -> None:
        super().__init__(parent)
        self._atlas: Any = None
        self._kind = "servant"
        self._current: AtlasEntry | None = None
        self._image_enabled = image_enabled
        self._split: QSplitter | None = None
        self._image_loader = (
            AtlasImageLoader(get_paths().userdata / "cache" / "atlas", self) if image_enabled else None
        )
        if self._image_loader is not None:
            self._image_loader.ready.connect(self._on_image_ready)
            self._image_loader.failed.connect(self._on_image_failed)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(28, 24, 28, 24)
        outer.setSpacing(12)

        head = QHBoxLayout()
        title = QLabel("数据资源图鉴")
        title.setObjectName("pageTitle")
        head.addWidget(title)
        head.addStretch(1)
        self._meta = QLabel("等待加载")
        self._meta.setObjectName("muted")
        head.addWidget(self._meta)
        outer.addLayout(head)

        subtitle = QLabel("基于 chaldea 本地数据库构建的只读图鉴；支持中文名、日文名、ID 和字段搜索。")
        subtitle.setObjectName("muted")
        subtitle.setWordWrap(True)
        outer.addWidget(subtitle)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        self._search = QLineEdit()
        self._search.setPlaceholderText("搜索从者名 / 礼装名 / 道具 / 关卡 / ID…")
        self._search.setClearButtonEnabled(True)
        self._search.setMinimumWidth(180)
        self._search.textChanged.connect(self._on_search_changed)
        toolbar.addWidget(self._search, 1)

        self._facet = QComboBox()
        self._facet.setMinimumWidth(104)
        self._facet.currentIndexChanged.connect(self._apply_filters)
        toolbar.addWidget(self._facet)

        self._rarity = QComboBox()
        self._rarity.setMinimumWidth(88)
        self._rarity.currentIndexChanged.connect(self._apply_filters)
        toolbar.addWidget(self._rarity)

        self._count = QLabel("—")
        self._count.setObjectName("muted")
        self._count.setMinimumWidth(84)
        toolbar.addWidget(self._count)
        outer.addLayout(toolbar)

        self._tabs = QTabBar()
        self._tabs.setExpanding(False)
        self._tabs.setDrawBase(False)
        for kind in ATLAS_KINDS:
            self._tabs.addTab(ATLAS_KIND_LABELS[kind])
        self._tabs.currentChanged.connect(self._on_tab_changed)
        outer.addWidget(self._tabs)

        split = QSplitter(Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)
        self._split = split

        left = Card()
        left.setMinimumWidth(270)
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(14, 14, 14, 14)
        left_layout.setSpacing(8)
        left_head = QHBoxLayout()
        left_title = QLabel("条目")
        left_title.setObjectName("cardTitle")
        left_head.addWidget(left_title)
        left_head.addStretch(1)
        self._list_hint = QLabel("")
        self._list_hint.setObjectName("muted")
        left_head.addWidget(self._list_hint)
        left_layout.addLayout(left_head)
        self._list = QListWidget()
        self._list.setObjectName("atlasList")
        self._list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._list.setUniformItemSizes(True)
        self._list.currentItemChanged.connect(self._on_current_item_changed)
        left_layout.addWidget(self._list, 1)
        split.addWidget(left)

        right = Card()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(18, 16, 18, 14)
        right_layout.setSpacing(10)
        self._detail_scroll = QScrollArea()
        self._detail_scroll.setWidgetResizable(True)
        self._detail_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._detail_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._detail_body = QWidget()
        self._detail_layout = QVBoxLayout(self._detail_body)
        self._detail_layout.setContentsMargins(0, 0, 4, 0)
        self._detail_layout.setSpacing(8)

        detail_head = QHBoxLayout()
        detail_head.setSpacing(16)
        self._image = QLabel("暂无图片")
        self._image.setObjectName("atlasImage")
        self._image.setFixedSize(184, 184)
        self._image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._image.setWordWrap(True)
        detail_head.addWidget(self._image, 0, Qt.AlignmentFlag.AlignTop)

        info = QVBoxLayout()
        info.setSpacing(5)
        self._detail_title = QLabel("请选择条目")
        self._detail_title.setObjectName("atlasTitle")
        self._detail_title.setWordWrap(True)
        self._detail_subtitle = QLabel("")
        self._detail_subtitle.setObjectName("muted")
        self._detail_subtitle.setWordWrap(True)
        self._detail_tags = QLabel("")
        self._detail_tags.setObjectName("atlasTags")
        self._detail_tags.setWordWrap(True)
        info.addWidget(self._detail_title)
        info.addWidget(self._detail_subtitle)
        info.addWidget(self._detail_tags)
        info.addStretch(1)
        detail_head.addLayout(info, 1)
        self._detail_layout.addLayout(detail_head)

        self._detail_desc = QLabel("")
        self._detail_desc.setObjectName("atlasDesc")
        self._detail_desc.setWordWrap(True)
        self._detail_desc.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._detail_desc.hide()
        self._detail_layout.addWidget(self._detail_desc)

        self._field_grid = QGridLayout()
        self._field_grid.setHorizontalSpacing(16)
        self._field_grid.setVerticalSpacing(6)
        self._field_grid.setColumnStretch(1, 1)
        self._detail_layout.addLayout(self._field_grid)
        self._detail_layout.addStretch(1)

        self._detail_scroll.setWidget(self._detail_body)
        right_layout.addWidget(self._detail_scroll, 1)
        split.addWidget(right)
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setSizes([390, 620])
        outer.addWidget(split, 1)

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(120)
        self._search_timer.timeout.connect(self._apply_filters)

    # ---- 数据 ----

    def ensure_loaded(self) -> None:
        if self._atlas is not None:
            return
        self._meta.setText("加载图鉴…")
        atlas = load_atlas()
        if atlas is None:
            self._meta.setText("未找到图鉴索引")
            self._detail_title.setText("未找到图鉴数据")
            self._detail_subtitle.setText("请运行 tools/build_atlas.py 生成 data/index/atlas_index.json")
            self._list.addItem("未找到图鉴数据")
            return
        self.set_atlas(atlas)

    def reload(self) -> None:
        """热更安装完成后重读图鉴索引。"""
        self._atlas = None
        self._current = None
        self._list.clear()
        self._show_detail(None)
        self.ensure_loaded()

    def set_atlas(self, atlas: Any) -> None:
        self._atlas = atlas
        counts = atlas.counts() if hasattr(atlas, "counts") else {}
        meta = getattr(atlas, "meta", {}) or {}
        version = str(meta.get("data_version") or "未知版本")
        self._meta.setText(f"chaldea {version} · {len(atlas)} 条")
        for index, kind in enumerate(ATLAS_KINDS):
            self._tabs.setTabText(index, f"{ATLAS_KIND_LABELS[kind]} {counts.get(kind, 0)}")
        if self._tabs.currentIndex() != 0:
            self._tabs.setCurrentIndex(0)
        else:
            self._on_tab_changed(0)

    def entries_for_current(self) -> list[AtlasEntry]:
        if self._atlas is None:
            return []
        facet = self._facet.currentData()
        rarity = self._rarity.currentData()
        return self._atlas.filter(
            self._kind,
            self._search.text(),
            str(facet or ""),
            int(rarity or 0),
        )

    # ---- 交互 ----

    def _on_tab_changed(self, index: int) -> None:
        if index < 0 or index >= len(ATLAS_KINDS) or self._atlas is None:
            return
        self._kind = ATLAS_KINDS[index]
        self._search.blockSignals(True)
        self._search.clear()
        self._search.blockSignals(False)
        self._populate_filters()
        self._apply_filters()

    def _populate_filters(self) -> None:
        if self._atlas is None:
            return
        self._facet.blockSignals(True)
        self._rarity.blockSignals(True)
        self._facet.clear()
        first = "全部职阶" if self._kind == "servant" else "全部分类"
        self._facet.addItem(first, "")
        for value in self._atlas.facets(self._kind):
            self._facet.addItem(value, value)
        self._rarity.clear()
        self._rarity.addItem("全部星级", "")
        rarities = self._atlas.rarities(self._kind)
        for rarity in rarities:
            self._rarity.addItem(f"★{rarity}", rarity)
        self._rarity.setVisible(bool(rarities))
        self._facet.blockSignals(False)
        self._rarity.blockSignals(False)

    def _on_search_changed(self, _text: str) -> None:
        self._search_timer.start()

    def _apply_filters(self) -> None:
        if self._atlas is None:
            return
        entries = self.entries_for_current()
        total = self._atlas.counts().get(self._kind, 0)
        self._list.blockSignals(True)
        self._list.clear()
        for entry in entries:
            item = QListWidgetItem(f"{entry.display_name}\n{entry.subtitle}")
            item.setData(Qt.ItemDataRole.UserRole, entry.entry_id)
            item.setToolTip(f"{entry.name}\n{entry.subtitle}")
            item.setSizeHint(QSize(0, 56))
            self._list.addItem(item)
        self._list.blockSignals(False)
        self._count.setText(f"{len(entries)} / {total} 条")
        self._list_hint.setText(f"{total} 条")
        if entries:
            self._list.setCurrentRow(0)
        else:
            self._show_detail(None)

    def _on_current_item_changed(self, current: QListWidgetItem | None, _previous: QListWidgetItem | None) -> None:
        if self._atlas is None or current is None:
            self._show_detail(None)
            return
        entry_id = current.data(Qt.ItemDataRole.UserRole)
        if entry_id is None:
            self._show_detail(None)
            return
        self._show_detail(self._atlas.get(self._kind, int(entry_id)))

    # ---- 详情 ----

    def _clear_fields(self) -> None:
        while self._field_grid.count():
            item = self._field_grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def _show_detail(self, entry: AtlasEntry | None) -> None:
        self._current = entry
        self._clear_fields()
        if entry is None:
            self._detail_title.setText("请选择条目")
            self._detail_subtitle.setText("左侧列表会随搜索和筛选更新。")
            self._detail_tags.setText("")
            self._detail_desc.setText("")
            self._detail_desc.hide()
            self._image.setPixmap(QPixmap())
            self._image.setText("暂无图片")
            return

        title = entry.display_name
        self._detail_title.setText(title)
        self._detail_subtitle.setText(entry.subtitle)
        self._detail_tags.setText("  ·  ".join(entry.tags))
        if entry.description:
            self._detail_desc.setText(entry.description)
            self._detail_desc.show()
        else:
            self._detail_desc.setText("")
            self._detail_desc.hide()

        for row, (label, value) in enumerate(entry.fields):
            name = QLabel(label)
            name.setObjectName("muted")
            name.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignRight)
            text = QLabel(value)
            text.setWordWrap(True)
            text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self._field_grid.addWidget(name, row, 0)
            self._field_grid.addWidget(text, row, 1)

        self._image.setPixmap(QPixmap())
        if self._image_loader is not None and entry.image:
            self._image.setText("加载图片…")
            self._image_loader.load(entry.image)
        elif entry.image:
            self._image.setText("图片加载未启用")
        else:
            self._image.setText("暂无图片")

    def _on_image_ready(self, url: str, pixmap: Any) -> None:
        if self._current is None or self._current.image != url:
            return
        if pixmap is None or pixmap.isNull():
            self._image.setText("图片加载失败")
            return
        self._image.setPixmap(
            pixmap.scaled(
                self._image.size() - QSize(12, 12),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )

    def _on_image_failed(self, url: str) -> None:
        if self._current is not None and self._current.image == url:
            self._image.setText("图片加载失败")

    # ---- 自适应 ----
    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._apply_responsive_layout()

    def _apply_responsive_layout(self) -> None:
        """窄窗口把列表/详情改为上下排列，避免右侧详情被挤到边框外。"""
        split = self._split
        if split is None or not hasattr(self, "_image"):
            return
        vertical = self.width() < 900
        wanted = Qt.Orientation.Vertical if vertical else Qt.Orientation.Horizontal
        if split.orientation() != wanted:
            split.setOrientation(wanted)
            if vertical:
                split.setSizes([max(220, self.height() * 2 // 5), max(240, self.height() * 3 // 5)])
            else:
                split.setSizes([390, 620])
        image_side = 184 if self.width() >= 900 else 160 if self.width() >= 620 else 128
        if self._image.width() != image_side:
            self._image.setFixedSize(image_side, image_side)
        if hasattr(self, "_tabs"):
            self._tabs.setStyleSheet("QTabBar::tab { padding: 8px 8px; }" if vertical else "")


# ---------------------------------------------------------------------------
# 运行页
# ---------------------------------------------------------------------------


class RunPage(QWidget):
    stop_requested = Signal()
    resume_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._started_at: float | None = None
        self._node_count = 0
        self._total = 0
        self._completed = 0
        self._safety_kind = ""

        outer = QVBoxLayout(self)
        outer.setContentsMargins(28, 24, 28, 20)
        outer.setSpacing(14)

        head = QHBoxLayout()
        title_box = QVBoxLayout()
        title = QLabel("运行")
        title.setObjectName("pageTitle")
        self.task_title = QLabel("尚未开始任务")
        self.task_title.setObjectName("muted")
        title_box.addWidget(title)
        title_box.addWidget(self.task_title)
        head.addLayout(title_box)
        head.addStretch(1)
        self.state = StatusPill("空闲")
        head.addWidget(self.state)
        self.stop_btn = QPushButton("停止任务")
        self.stop_btn.setObjectName("danger")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self._stop)
        head.addWidget(self.stop_btn)
        outer.addLayout(head)

        safety_row = QHBoxLayout()
        safety_row.setSpacing(10)
        self.safety_banner = QLabel("")
        self.safety_banner.setWordWrap(True)
        self.safety_banner.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.safety_banner.setStyleSheet(
            "background: #3a2f1f; color: #ffd782; border: 1px solid #7a5a20;"
            " border-radius: 6px; padding: 8px 10px;"
        )
        self.safety_banner.setVisible(False)
        safety_row.addWidget(self.safety_banner, 1)
        self.resume_btn = QPushButton("继续")
        self.resume_btn.setVisible(False)
        self.resume_btn.setToolTip("重新感知当前画面，从停止的任务继续跑剩余队列")
        self.resume_btn.clicked.connect(self.resume_requested.emit)
        safety_row.addWidget(self.resume_btn)
        outer.addLayout(safety_row)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        preview_card = Card()
        preview_layout = QVBoxLayout(preview_card)
        preview_layout.setContentsMargins(12, 12, 12, 12)
        preview_layout.setSpacing(8)
        preview_head = QHBoxLayout()
        preview_head.addWidget(QLabel("实时画面"))
        preview_head.addStretch(1)
        self.fps_label = QLabel("— FPS")
        self.fps_label.setObjectName("muted")
        preview_head.addWidget(self.fps_label)
        preview_head.addSpacing(10)
        self.preview_hint = QLabel("等待连接")
        self.preview_hint.setObjectName("muted")
        preview_head.addWidget(self.preview_hint)
        preview_layout.addLayout(preview_head)
        self.preview = PreviewView()
        preview_layout.addWidget(self.preview, 1)
        splitter.addWidget(preview_card)

        side = Card()
        side_layout = QVBoxLayout(side)
        side_layout.setContentsMargins(18, 16, 18, 16)
        side_layout.setSpacing(8)
        side_layout.addWidget(QLabel("当前节点"))
        self.node_label = QLabel("—")
        self.node_label.setObjectName("nodeName")
        self.node_label.setWordWrap(True)
        self.node_label.setMinimumHeight(52)
        side_layout.addWidget(self.node_label)

        info = QGridLayout()
        info.setHorizontalSpacing(12)
        info.setVerticalSpacing(6)
        self.elapsed_label = QLabel("00:00")
        self.progress_label = QLabel("0/0")
        self.nodes_label = QLabel("0")
        self.region_label = QLabel("—")
        for row, (name, value) in enumerate(
            (
                ("已运行", self.elapsed_label),
                ("任务进度", self.progress_label),
                ("完成节点", self.nodes_label),
                ("区服", self.region_label),
            )
        ):
            info.addWidget(QLabel(name), row, 0)
            info.addWidget(value, row, 1)
        info.setColumnStretch(1, 1)
        side_layout.addLayout(info)
        side_layout.addSpacing(6)
        side_layout.addWidget(QLabel("最近事件"))
        self.recent = QPlainTextEdit()
        self.recent.setObjectName("recent")
        self.recent.setReadOnly(True)
        self.recent.setMaximumBlockCount(8)
        self.recent.setPlaceholderText("任务节点事件会显示在这里")
        side_layout.addWidget(self.recent, 1)
        splitter.addWidget(side)
        splitter.setSizes([760, 360])
        outer.addWidget(splitter, 1)

        log_card = Card()
        log_layout = QVBoxLayout(log_card)
        log_layout.setContentsMargins(12, 10, 12, 10)
        log_layout.setSpacing(6)
        log_head = QHBoxLayout()
        log_head.addWidget(QLabel("运行日志"))
        log_head.addStretch(1)
        clear_btn = QPushButton("清空")
        clear_btn.setObjectName("flat")
        clear_btn.clicked.connect(self.clear_log)
        open_btn = QPushButton("打开日志目录")
        open_btn.setObjectName("flat")
        open_btn.clicked.connect(lambda: _open_path(get_paths().logs))
        log_head.addWidget(clear_btn)
        log_head.addWidget(open_btn)
        log_layout.addLayout(log_head)
        self.log = QPlainTextEdit()
        self.log.setObjectName("log")
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(3000)
        self.log.setPlaceholderText("运行日志")
        log_layout.addWidget(self.log)
        outer.addWidget(log_card, 1)

        self._clock = QTimer(self)
        self._clock.setInterval(1000)
        self._clock.timeout.connect(self._tick)
        self._clock.start()

    # ---- 状态 ----

    def begin(self, task_labels: list[str], region: str) -> None:
        labels = list(task_labels)
        self._total = len(labels)
        self._completed = 0
        self._started_at = time.time()
        self._node_count = 0
        self.task_title.setText(
            f"队列：{self._total} 个任务" if self._total > 1 else (labels[0] if labels else "—")
        )
        self.region_label.setText(region)
        self.progress_label.setText(f"0/{self._total}")
        self.node_label.setText("加载资源…")
        self.nodes_label.setText("0")
        self.elapsed_label.setText("00:00")
        self.recent.clear()
        self.state.set_state("running", "运行中")
        self.stop_btn.setEnabled(True)
        self.stop_btn.setText("停止全部任务" if self._total > 1 else "停止任务")
        self._safety_kind = ""
        self.safety_banner.setVisible(False)
        self.resume_btn.setVisible(False)
        self.resume_btn.setEnabled(False)
        self.append_log(
            f"开始任务队列（{self._total} 个，区服 {region}）："
            + " → ".join(labels)
        )

    def task_started(self, index: int, total: int, label: str) -> None:
        self._total = total
        self.task_title.setText(f"第 {index}/{total} 个：{label}")
        self.node_label.setText("加载任务…")
        self.append_log(f"—— 第 {index}/{total} 个任务：{label} ——")

    def task_finished(self, index: int, ok: bool, message: str) -> None:
        self._completed = index
        self.progress_label.setText(f"{index}/{self._total}")
        mark = "✓" if ok else "✗"
        self.append_log(f"{mark} 第 {index}/{self._total} 个任务结束：{message}")
        if not ok:
            self.recent.appendPlainText(f"✗ 第 {index} 个任务失败：{message}")

    def show_safety_stop(self, kind: str, reason: str, screenshot: str = "") -> None:
        """展示两档停止。软停给「继续」，硬停不给（ADR-003）。"""
        soft = kind == "soft"
        self._safety_kind = "soft" if soft else "hard"
        lines = [("已软停：" if soft else "已硬停：") + reason]
        if screenshot:
            lines.append(f"截图：{screenshot}")
        if soft:
            lines.append("处理后点「继续」：会重新感知当前画面，并重跑剩余队列。")
        else:
            lines.append("硬停不可继续：请手动处理后重新开始任务。")
        self.safety_banner.setText("\n".join(lines))
        self.safety_banner.setVisible(True)
        self.resume_btn.setVisible(soft)
        self.resume_btn.setEnabled(soft)
        if soft:
            self.stop_btn.setEnabled(False)

    def finish(self, ok: bool, message: str) -> None:
        self._started_at = None
        stopped = "已停止" in message
        if stopped:
            self.state.set_state("idle", "已停止")
        elif self._safety_kind == "soft":
            self.state.set_state("busy", "已暂停")
        elif self._safety_kind == "hard":
            self.state.set_state("error", "已硬停")
        else:
            self.state.set_state("ok" if ok else "error", "完成" if ok else "失败")
        self.stop_btn.setEnabled(False)
        self.stop_btn.setText("停止任务")
        self.progress_label.setText(f"{self._completed}/{self._total}")
        self.node_label.setText("队列结束")
        self.append_log(f"队列结束：{message}")
        if not ok and not stopped:
            self.recent.appendPlainText(f"✗ {message}")

    def stopping(self) -> None:
        self.state.set_state("busy", "停止中…")
        self.stop_btn.setEnabled(False)
        self.append_log("正在停止任务…")

    def set_node(self, line: str) -> None:
        if line.startswith("✓"):
            self._node_count += 1
            self.nodes_label.setText(str(self._node_count))
        if line.startswith(("▶", "✓", "✗")):
            self.node_label.setText(line.lstrip("▶✓✗ ").strip() or line)
        self.recent.appendPlainText(line)
        self.append_log(line)

    def append_log(self, line: str) -> None:
        self.log.appendPlainText(line)

    def clear_log(self) -> None:
        self.log.clear()

    def set_preview_hint(self, text: str) -> None:
        self.preview_hint.setText(text)

    def _tick(self) -> None:
        fps = self.preview.take_fps()
        self.fps_label.setText(f"{fps} FPS" if fps > 0 else "— FPS")
        if self._started_at is None:
            return
        elapsed = int(time.time() - self._started_at)
        self.elapsed_label.setText(f"{elapsed // 60:02d}:{elapsed % 60:02d}")

    def _stop(self) -> None:
        self.stopping()
        self.stop_requested.emit()


# ---------------------------------------------------------------------------
# 设置页（含战斗配置）
# ---------------------------------------------------------------------------


class SettingsPage(QWidget):
    preview_interval_changed = Signal(int)
    region_changed = Signal(str)
    data_updated = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._runtime_store = RuntimeSettingsStore()
        self._update_worker: ResourceUpdateWorker | None = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(28, 24, 28, 20)
        outer.setSpacing(12)

        title = QLabel("设置")
        title.setObjectName("pageTitle")
        outer.addWidget(title)

        tabs = QTabWidget()
        tabs.setObjectName("settingsTabs")
        tabs.addTab(self._scroll_tab(self._general_tab()), "常规")
        # 每日任务设置已移到任务页右侧栏（选「每日任务」任务时显示），设置页不再单独开 Tab
        self._support_page = SupportConfigPage(self)
        tabs.addTab(self._scroll_tab(self._support_page), "助战选择")
        tabs.addTab(self._scroll_tab(SkillConfigPage(self)), "战斗配置")
        outer.addWidget(tabs, 1)

    @staticmethod
    def _scroll_tab(page: QWidget) -> QScrollArea:
        """设置页每个 Tab 独立滚动（与页面级滚动同一套参数，仅 QSS 对象名不同）。"""
        return _make_scroll_area(page, "tabScroll")

    def _general_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(14)

        card = Card()
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(18, 16, 18, 16)
        card_layout.setSpacing(10)
        card_layout.addWidget(QLabel("预览刷新间隔"))
        preset_row = QHBoxLayout()
        preset_row.addWidget(QLabel("快捷档位"))
        for label, ms in (("流畅 60", 16), ("均衡 30", 33), ("省电 5", 200)):
            btn = QPushButton(label)
            btn.setObjectName("flat")
            btn.clicked.connect(lambda _=False, ms=ms: self.interval.setValue(ms))
            preset_row.addWidget(btn)
        preset_row.addStretch(1)
        card_layout.addLayout(preset_row)
        row = QHBoxLayout()
        self.interval = QSlider(Qt.Orientation.Horizontal)
        self.interval.setRange(16, 1000)
        self.interval.setSingleStep(1)
        self.interval.setPageStep(16)
        self.interval.setValue(16)
        self.interval_value = QLabel("16 ms · 60 FPS")
        self.interval_value.setObjectName("muted")
        self.interval.valueChanged.connect(self._on_interval)
        row.addWidget(self.interval, 1)
        row.addWidget(self.interval_value)
        card_layout.addLayout(row)
        hint = QLabel("16 ms ≈ 60 FPS；任务运行时会自动降到 30 FPS，避免预览和识别抢 controller。")
        hint.setObjectName("muted")
        card_layout.addWidget(hint)
        layout.addWidget(card)

        friend_card = Card()
        friend_layout = QVBoxLayout(friend_card)
        friend_layout.setContentsMargins(18, 16, 18, 16)
        friend_layout.setSpacing(8)
        friend_layout.addWidget(QLabel("战后好友申请"))
        self.friend_request = QComboBox()
        for value in FRIEND_REQUEST_CHOICES:
            self.friend_request.addItem(FRIEND_REQUEST_LABELS[value], value)
        current = self._runtime_store.load().friend_request
        index = self.friend_request.findData(current)
        if index >= 0:
            self.friend_request.setCurrentIndex(index)
        self.friend_request.currentIndexChanged.connect(self._on_friend_request)
        friend_layout.addWidget(self.friend_request)
        friend_hint = QLabel(
            "战斗结束出现「是否向提供支援的玩家发送好友申请？」时自动处理。"
            "默认拒绝，不会向陌生人发申请。"
        )
        friend_hint.setWordWrap(True)
        friend_hint.setObjectName("muted")
        friend_layout.addWidget(friend_hint)
        layout.addWidget(friend_card)

        region_card = Card()
        region_layout = QVBoxLayout(region_card)
        region_layout.setContentsMargins(18, 16, 18, 16)
        region_layout.setSpacing(8)
        region_layout.addWidget(QLabel("区服资源"))
        self.region = QComboBox()
        for value in REGION_CHOICES:
            self.region.addItem(REGION_LABELS.get(value, value), value)
        current_region = self._runtime_store.load().region
        region_index = self.region.findData(current_region)
        if region_index >= 0:
            self.region.setCurrentIndex(region_index)
        self.region.currentIndexChanged.connect(self._on_region)
        region_layout.addWidget(self.region)
        region_hint = QLabel(
            "所有任务统一使用的区服资源包（原来挂在任务页右侧栏，现集中在这里管理）。"
            "国服 = base + cn，日服 = base + jp，仅 base 不加载区服覆盖。"
            "切换后新建的任务队列生效。"
        )
        region_hint.setObjectName("muted")
        region_hint.setWordWrap(True)
        region_layout.addWidget(region_hint)
        layout.addWidget(region_card)

        update_card = Card()
        update_layout = QVBoxLayout(update_card)
        update_layout.setContentsMargins(18, 16, 18, 16)
        update_layout.setSpacing(8)
        update_layout.addWidget(QLabel("资源与数据热更"))
        channel_row = QHBoxLayout()
        channel_row.addWidget(QLabel("更新通道"))
        self.update_channel = QComboBox()
        for value in UPDATE_CHANNEL_CHOICES:
            self.update_channel.addItem(UPDATE_CHANNEL_LABELS[value], value)
        current_channel = self._runtime_store.load().update_channel
        channel_index = self.update_channel.findData(current_channel)
        if channel_index >= 0:
            self.update_channel.setCurrentIndex(channel_index)
        self.update_channel.currentIndexChanged.connect(self._on_update_channel)
        channel_row.addWidget(self.update_channel, 1)
        update_layout.addLayout(channel_row)
        self._update_info = QLabel(self._update_state_text())
        self._update_info.setObjectName("muted")
        self._update_info.setWordWrap(True)
        update_layout.addWidget(self._update_info)
        self._update_btn = QPushButton("检查并安装更新")
        self._update_btn.clicked.connect(self._check_updates)
        update_layout.addWidget(self._update_btn)
        update_hint = QLabel(
            "稳定版由发布端按 rollout 比例逐步放量；灰度版优先接收新数据。"
            "更新 resource/ 下的模板与流水线、data/ 下的从者/图鉴索引；"
            "任务运行中不会自动检查。安装后新建任务队列即可生效。"
        )
        update_hint.setObjectName("muted")
        update_hint.setWordWrap(True)
        update_layout.addWidget(update_hint)
        layout.addWidget(update_card)

        path_card = Card()
        path_layout = QVBoxLayout(path_card)
        path_layout.setContentsMargins(18, 16, 18, 16)
        path_layout.setSpacing(8)
        path_layout.addWidget(QLabel("目录"))
        for text, path in (
            ("应用日志", get_paths().logs),
            ("MaaFW 日志", get_paths().logs / "maa"),
            ("用户数据", get_paths().userdata),
        ):
            row = QHBoxLayout()
            label = QLabel(text)
            label.setObjectName("muted")
            row.addWidget(label, 1)
            btn = QPushButton("打开")
            btn.setObjectName("flat")
            btn.clicked.connect(lambda _=False, p=path: _open_path(p))
            row.addWidget(btn)
            path_layout.addLayout(row)
        layout.addWidget(path_card)

        about = Card()
        about_layout = QVBoxLayout(about)
        about_layout.setContentsMargins(18, 16, 18, 16)
        about_layout.setSpacing(6)
        about_layout.addWidget(QLabel(f"Trismegistus  v{APP_VERSION}"))
        about_layout.addWidget(QLabel("Spiritron Calculation Engine: Trismegistus"))
        about_layout.addWidget(QLabel("致敬紫苑与特里斯墨吉斯忒斯Ⅱ"))
        about_layout.addWidget(QLabel("MaaFramework 5.14 · PySide6 桌面客户端"))
        for label in about_layout.findChildren(QLabel):
            label.setObjectName("muted")
        layout.addWidget(about)

        layout.addStretch(1)
        return page

    def _update_state_text(self) -> str:
        try:
            state = ResourceUpdater().read_state()
        except Exception:  # noqa: BLE001
            state = {}
        channel = getattr(self, "update_channel", None)
        channel_value = channel.currentData() if channel is not None else "stable"
        if not state:
            channel_label = UPDATE_CHANNEL_LABELS.get(channel_value, channel_value)
            return f"尚未安装过热更包（{channel_label}）；当前使用安装目录内置资源。"
        installed_channel = str(state.get("channel") or channel_value)
        channel_label = UPDATE_CHANNEL_LABELS.get(installed_channel, installed_channel)
        return (
            f"已安装资源版本 {state.get('resource_version', '未知')}"
            f"（{state.get('applied_at', '')}，{channel_label}）；可随时检查新版本。"
        )

    def _on_update_channel(self, _index: int) -> None:
        value = self.update_channel.currentData()
        if value in UPDATE_CHANNEL_CHOICES:
            self._runtime_store.set_update_channel(value)
        self._update_info.setText(self._update_state_text())

    def _check_updates(self) -> None:
        if self._update_worker is not None and self._update_worker.isRunning():
            return
        channel = self.update_channel.currentData() or "stable"
        self._update_btn.setEnabled(False)
        self._update_info.setText("正在检查更新…（多源依次尝试，失败会自动换源）")
        worker = ResourceUpdateWorker(self, channel=channel)
        self._update_worker = worker
        worker.done.connect(self._on_update_done)
        worker.failed.connect(self._on_update_failed)
        worker.finished.connect(lambda: self._update_btn.setEnabled(True))
        worker.start()

    def _on_update_done(self, payload: object) -> None:
        manifest, plan, result = payload  # type: ignore[misc]
        if not plan.eligible:
            self._update_info.setText(
                f"资源版本 {manifest.resource_version} 正在灰度放量"
                f"（{manifest.rollout}%），本机桶 {plan.rollout_bucket}% 暂未覆盖，"
                "继续使用当前资源。"
            )
            return
        if not plan.has_update:
            self._update_info.setText(
                f"已是最新：资源版本 {manifest.resource_version}，无需下载。"
            )
            return
        self._update_info.setText(
            f"已更新 {result.updated_files} 个文件"
            f"（{result.downloaded_bytes / 1024:.0f} KB），"
            f"资源版本 {result.resource_version}。新建任务队列后生效。"
        )
        self._support_page.reload_index()
        self.data_updated.emit()
        try:
            from agent.custom.context import reload_after_update  # noqa: PLC0415

            reload_after_update()
        except Exception:  # noqa: BLE001
            pass
        QMessageBox.information(
            self,
            "更新完成",
            "资源与数据已更新。\n"
            "正在运行的任务不会热替换；请停止当前队列并重新开始任务。",
        )

    def _on_update_failed(self, message: str) -> None:
        self._update_info.setText(f"更新失败：{message}")
        QMessageBox.warning(self, "更新失败", message)

    def _on_friend_request(self, index: int) -> None:
        value = self.friend_request.itemData(index)
        if value in (FRIEND_REQUEST_REJECT, FRIEND_REQUEST_APPLY):
            self._runtime_store.set_friend_request(value)

    def current_region(self) -> str:
        """当前选择的区服资源包（MainWindow 启动任务队列时读取）。"""
        return str(self.region.currentData() or "cn")

    def _on_region(self, _index: int) -> None:
        value = self.region.currentData()
        if value in REGION_CHOICES:
            self._runtime_store.set_region(str(value))
            self.region_changed.emit(str(value))

    def _on_interval(self, value: int) -> None:
        if value == 16:
            text = "16 ms · 60 FPS"
        elif value == 33:
            text = "33 ms · 30 FPS"
        elif value == 200:
            text = "200 ms · 5 FPS"
        else:
            text = f"{value} ms · 约 {1000 / value:.0f} FPS"
        self.interval_value.setText(text)
        self.preview_interval_changed.emit(value)


# ---------------------------------------------------------------------------
# 助战选择页
# ---------------------------------------------------------------------------


class SupportConfigPage(QWidget):
    """助战选择偏好：职阶筛选 + 指定从者（可搜索）/ 指定礼装 / 好友名 / 来源。"""

    _ROLE_ID = int(Qt.ItemDataRole.UserRole)
    _ROLE_CLASS = int(Qt.ItemDataRole.UserRole) + 1
    _ROLE_NAME = int(Qt.ItemDataRole.UserRole) + 2

    def __init__(
        self,
        parent: QWidget | None = None,
        servant_index: ServantIndex | None = None,
    ) -> None:
        super().__init__(parent)
        self._store = SupportConfigStore()
        self._index = servant_index if servant_index is not None else _build_index()
        self._entries = self._index.all_entries() if self._index is not None else []
        self._by_id = {str(e.servant_id): e for e in self._entries}
        self._ce_entries = _build_ce_entries()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        title = QLabel("助战选择")
        title.setStyleSheet("font-size:15px;font-weight:600;")
        layout.addWidget(title)

        hint = QLabel(
            "先选职阶筛选列表，再输入从者名搜索（支持中文名/别名）。"
            "指定从者优先；找不到时按职阶 → 客将 → 任意一条兜底，不会卡住。"
            "指定礼装为可选条件（例：万华镜）：助战条目上的礼装只有图片、"
            "现有图像索引认不准，认不出时自动退回只按从者/好友名选。"
        )
        hint.setWordWrap(True)
        hint.setObjectName("muted")
        layout.addWidget(hint)

        form = QFormLayout()
        form.setSpacing(10)

        self._class_filter = QComboBox()
        self._class_filter.addItem("全部职阶", "")
        present = set(self._index.classes()) if self._index is not None else set()
        for value, label in CLASS_CHOICES:
            if value in present or not present:
                self._class_filter.addItem(label, value)
        form.addRow("职阶筛选", self._class_filter)

        self._servant = QComboBox()
        self._servant.setEditable(True)
        self._servant.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self._servant.setMaxVisibleItems(18)
        self._servant.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self._servant.setMinimumContentsLength(36)
        self._servant.lineEdit().setPlaceholderText("留空 = 不指定；输入名字搜索，例：阿尔托莉雅·卡斯特")
        completer = QCompleter(self._servant.model(), self)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        self._servant.setCompleter(completer)
        form.addRow("指定从者", self._servant)

        self._ce = QComboBox()
        self._ce.setEditable(True)
        self._ce.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self._ce.setMaxVisibleItems(18)
        self._ce.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self._ce.setMinimumContentsLength(36)
        self._ce.lineEdit().setPlaceholderText("留空 = 不指定；输入礼装名搜索，例：万华镜")
        ce_completer = QCompleter(self._ce.model(), self)
        ce_completer.setFilterMode(Qt.MatchFlag.MatchContains)
        ce_completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        ce_completer.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        self._ce.setCompleter(ce_completer)
        form.addRow("指定礼装", self._ce)

        self._player = QLineEdit()
        self._player.setPlaceholderText("可选；例：伊兰迪斯")
        form.addRow("好友名", self._player)

        self._class = QComboBox()
        for value, label in CLASS_CHOICES:
            self._class.addItem(label, value)
        form.addRow("职阶兜底", self._class)

        self._source = QComboBox()
        for value in SOURCE_CHOICES:
            self._source.addItem(SOURCE_LABELS[value], value)
        form.addRow("来源", self._source)
        layout.addLayout(form)

        self._data_info = QLabel(self._describe_index())
        self._data_info.setObjectName("muted")
        layout.addWidget(self._data_info)

        self._status = QLabel("")
        self._status.setObjectName("muted")
        layout.addWidget(self._status)

        save = QPushButton("保存助战设置")
        save.clicked.connect(self._save)
        layout.addWidget(save)
        layout.addStretch(1)

        self._populate_servants()
        self._populate_ce()
        self._load()
        self._class_filter.currentIndexChanged.connect(self._on_class_filter)
        self._servant.currentIndexChanged.connect(self._on_servant_changed)

    # ---------------------------------------------------------------- 数据
    def _describe_index(self) -> str:
        if self._index is None:
            return "未找到从者索引：可从 data/index/servant_index.json 热更，或手动输入从者名。"
        meta = self._index.meta or {}
        game = meta.get("game") or {}
        version = meta.get("data_version") or game.get("utc") or "未知版本"
        return f"从者数据：{len(self._entries)} 名 · {version}（来自版本化索引）"

    def _filtered_entries(self):
        wanted = str(self._class_filter.currentData() or "")
        if not wanted:
            return self._entries
        return [e for e in self._entries if e.class_name == wanted]

    def _populate_servants(self, preserve_id: str | None = None) -> None:
        current = preserve_id
        if current is None and self._servant.currentData() is not None:
            current = str(self._servant.currentData())
        self._servant.blockSignals(True)
        try:
            self._servant.clear()
            self._servant.addItem("（不指定，按职阶兜底）", None)
            for entry in self._filtered_entries():
                label = f"{entry.display_name} · {entry.class_name} · ★{entry.rarity}"
                self._servant.addItem(label, entry.servant_id)
                row = self._servant.count() - 1
                self._servant.setItemData(row, entry.class_name, self._ROLE_CLASS)
                self._servant.setItemData(row, entry.display_name, self._ROLE_NAME)
            if current is not None:
                found = self._servant.findData(int(current))
                if found >= 0:
                    self._servant.setCurrentIndex(found)
        finally:
            self._servant.blockSignals(False)

    def _populate_ce(self, preserve_id: str | None = None) -> None:
        """填充「指定礼装」下拉：第 0 项「（不指定）」，其余为图鉴里的概念礼装。"""
        current = preserve_id
        if current is None and self._ce.currentData() is not None:
            current = str(self._ce.currentData())
        self._ce.blockSignals(True)
        try:
            self._ce.clear()
            self._ce.addItem("（不指定）", None)
            for ce_id, name, rarity in self._ce_entries:
                label = f"{name} · ★{rarity}" if rarity else name
                self._ce.addItem(label, ce_id)
                row = self._ce.count() - 1
                self._ce.setItemData(row, name, self._ROLE_NAME)
            if current is not None and str(current).isdigit():
                found = self._ce.findData(int(current))
                if found >= 0:
                    self._ce.setCurrentIndex(found)
        finally:
            self._ce.blockSignals(False)

    def reload_index(self) -> None:
        """数据热更安装后重读索引，不必重启客户端。"""
        self._index = _build_index()
        self._entries = self._index.all_entries() if self._index is not None else []
        self._by_id = {str(e.servant_id): e for e in self._entries}
        self._ce_entries = _build_ce_entries()
        self._data_info.setText(self._describe_index())
        self._class_filter.blockSignals(True)
        try:
            current_filter = str(self._class_filter.currentData() or "")
            self._class_filter.clear()
            self._class_filter.addItem("全部职阶", "")
            present = set(self._index.classes()) if self._index is not None else set()
            for value, label in CLASS_CHOICES:
                if value in present or not present:
                    self._class_filter.addItem(label, value)
            found = self._class_filter.findData(current_filter)
            if found >= 0:
                self._class_filter.setCurrentIndex(found)
        finally:
            self._class_filter.blockSignals(False)
        self._populate_servants()
        self._populate_ce()
        self._load()

    # ---------------------------------------------------------------- 事件
    def _on_class_filter(self, _index: int) -> None:
        self._populate_servants()

    def _on_servant_changed(self, index: int) -> None:
        if index < 0:
            return
        class_name = self._servant.itemData(index, self._ROLE_CLASS)
        if class_name:
            found = self._class.findData(str(class_name))
            if found >= 0:
                self._class.setCurrentIndex(found)

    def _load(self) -> None:
        cfg = self._store.load()
        self._player.setText(cfg.player)
        found_class = self._class.findData(cfg.class_name)
        if found_class >= 0:
            self._class.setCurrentIndex(found_class)
        found_source = self._source.findData(cfg.source)
        if found_source >= 0:
            self._source.setCurrentIndex(found_source)

        if cfg.servant_ids:
            found = self._servant.findData(int(cfg.servant_ids[0]))
            if found < 0 and self._class_filter.currentIndex() != 0:
                # 旧筛选条件可能把保存的从者过滤掉了；回到全部职阶再找。
                self._class_filter.setCurrentIndex(0)
                self._populate_servants()
                found = self._servant.findData(int(cfg.servant_ids[0]))
            if found >= 0:
                self._servant.setCurrentIndex(found)
        if self._servant.currentIndex() <= 0 and cfg.servant:
            self._servant.setEditText(cfg.servant)
            # 旧配置没有 ID，但名字唯一时顺手绑定到索引。
            matches = self._index.search(cfg.servant, limit=3) if self._index else []
            exact = [e for e in matches if e.display_name == cfg.servant or e.name == cfg.servant]
            if len(exact) == 1:
                found = self._servant.findData(exact[0].servant_id)
                if found >= 0:
                    self._servant.setCurrentIndex(found)

        # 指定礼装：优先按图鉴 ID 定位；旧/手输配置只带名字时按名字回查。
        self._ce.setCurrentIndex(0)
        if cfg.ce_ids and str(cfg.ce_ids[0]).isdigit():
            found = self._ce.findData(int(cfg.ce_ids[0]))
            if found >= 0:
                self._ce.setCurrentIndex(found)
        if self._ce.currentIndex() <= 0 and cfg.ce:
            self._ce.setEditText(cfg.ce)
            exact_ce = [item for item in self._ce_entries if item[1] == cfg.ce]
            if len(exact_ce) == 1:
                found = self._ce.findData(exact_ce[0][0])
                if found >= 0:
                    self._ce.setCurrentIndex(found)

    def _save(self) -> None:
        index = self._servant.currentIndex()
        servant = self._servant.currentText().strip()
        ids: tuple[str, ...] = ()
        if index == 0:
            servant = ""
        elif index > 0:
            servant = str(self._servant.itemData(index, self._ROLE_NAME) or servant)
            raw_id = self._servant.itemData(index)
            if raw_id is not None:
                ids = (str(raw_id),)
        elif self._servant.currentText().strip() in ("", "（不指定，按职阶兜底）"):
            servant = ""

        ce_index = self._ce.currentIndex()
        ce = self._ce.currentText().strip()
        ce_ids: tuple[str, ...] = ()
        if ce_index == 0:
            ce = ""
        elif ce_index > 0:
            ce = str(self._ce.itemData(ce_index, self._ROLE_NAME) or ce)
            raw_ce_id = self._ce.itemData(ce_index)
            if raw_ce_id is not None:
                ce_ids = (str(raw_ce_id),)
        elif ce in ("", "（不指定）"):
            ce = ""

        cfg = SupportConfig(
            servant=servant,
            player=self._player.text().strip(),
            class_name=str(self._class.currentData() or ""),
            source=str(self._source.currentData() or "any"),
            servant_ids=ids,
            ce=ce,
            ce_ids=ce_ids,
        )
        cfg = self._store.set(cfg)
        target = cfg.servant or f"职阶 {cfg.class_name}"
        if cfg.ce:
            target += f" · 礼装 {cfg.ce}"
        self._status.setText(f"已保存：{target}（来源 {SOURCE_LABELS.get(cfg.source, cfg.source)}）")
        QMessageBox.information(self, "已保存", "助战设置已保存，下次任务生效。")


# ---------------------------------------------------------------------------
# 战斗配置页（保留原有功能）
# ---------------------------------------------------------------------------


class SkillConfigPage(QWidget):
    """战斗配置页：从者技能使用顺序。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._index = _build_index()
        self._store = SkillConfigStore()
        self._current_id: str | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        title = QLabel("从者技能使用顺序")
        title.setStyleSheet("font-size:15px;font-weight:600;")
        layout.addWidget(title)

        hint = QLabel(
            "为单一从者配置技能释放顺序。不配置的从者默认第 1 回合全开（1→2→3），"
            "之后每回合技能冷却完毕就按顺序释放。"
        )
        hint.setWordWrap(True)
        hint.setObjectName("muted")
        layout.addWidget(hint)

        search_row = QHBoxLayout()
        self._search = QLineEdit()
        self._search.setPlaceholderText("搜索从者名字 / 职阶（如：阿尔托莉雅、Saber）")
        self._search.returnPressed.connect(self._do_search)
        search_btn = QPushButton("搜索")
        search_btn.clicked.connect(self._do_search)
        search_row.addWidget(self._search, 1)
        search_row.addWidget(search_btn)
        layout.addLayout(search_row)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self._list = QListWidget()
        self._list.itemSelectionChanged.connect(self._on_select)
        splitter.addWidget(self._list)

        panel = QWidget()
        panel_layout = QVBoxLayout(panel)
        self._panel_title = QLabel("请选择从者")
        self._panel_title.setStyleSheet("font-weight:600;")
        panel_layout.addWidget(self._panel_title)

        self._order_combos: list[QComboBox] = []
        for pos in range(1, 4):
            row = QHBoxLayout()
            row.addWidget(QLabel(f"第 {pos} 个释放："))
            combo = QComboBox()
            combo.addItems(["技能 1", "技能 2", "技能 3"])
            combo.setCurrentIndex(pos - 1)
            self._order_combos.append(combo)
            row.addWidget(combo, 1)
            panel_layout.addLayout(row)

        self._save_btn = QPushButton("保存配置")
        self._save_btn.clicked.connect(self._save)
        self._save_btn.setEnabled(False)
        panel_layout.addWidget(self._save_btn)

        self._remove_btn = QPushButton("清除配置（恢复默认全开）")
        self._remove_btn.clicked.connect(self._remove)
        self._remove_btn.setEnabled(False)
        panel_layout.addWidget(self._remove_btn)

        panel_layout.addStretch(1)
        splitter.addWidget(panel)
        splitter.setSizes([320, 420])
        layout.addWidget(splitter, 1)

        self._reload_list()

    def _reload_list(self) -> None:
        self._list.clear()
        if self._index is None:
            self._list.addItem("（chaldea 数据不可用）")
            return
        # 配置页需要能选到任意从者；旧实现截断到 50 名，列表只到 Saber。
        for entry in self._index.all_entries():
            self._add_item(entry)

    def _add_item(self, entry) -> None:
        text = f"{entry.display_name}　{entry.class_name} {entry.rarity}★"
        item = QListWidgetItem(text)
        item.setData(Qt.ItemDataRole.UserRole, str(entry.servant_id))
        self._list.addItem(item)

    def _do_search(self) -> None:
        query = self._search.text()
        self._list.clear()
        if self._index is None:
            return
        # 空查询/宽泛查询也返回完整结果，不再只给前 100 条。
        for entry in self._index.search(query, limit=0):
            self._add_item(entry)

    def _on_select(self) -> None:
        items = self._list.selectedItems()
        if not items:
            return
        sid = items[0].data(Qt.ItemDataRole.UserRole)
        self._current_id = sid
        entry = self._index.get(int(sid)) if self._index else None
        name = entry.display_name if entry else sid
        self._panel_title.setText(f"{name}（{entry.class_name} {entry.rarity}★）" if entry else name)

        order = self._store.order_for(sid)
        for pos, index in enumerate(order):
            self._order_combos[pos].setCurrentIndex(index - 1)

        self._save_btn.setEnabled(True)
        self._remove_btn.setEnabled(True)

    def _current_order(self) -> tuple[int, ...]:
        return tuple(combo.currentIndex() + 1 for combo in self._order_combos)

    def _save(self) -> None:
        if self._current_id is None:
            return
        order = self._current_order()
        if len(set(order)) != 3:
            QMessageBox.warning(self, "配置无效", "技能释放顺序不能重复，请为每个位置选择不同技能。")
            return
        try:
            self._store.set_order(self._current_id, order)
            self._store.save()
        except ValueError as exc:
            QMessageBox.warning(self, "配置无效", str(exc))
            return
        QMessageBox.information(self, "已保存", f"已保存：技能顺序 {'→'.join(map(str, order))}")

    def _remove(self) -> None:
        if self._current_id is None:
            return
        self._store.remove(self._current_id)
        self._store.save()
        for pos, combo in enumerate(self._order_combos):
            combo.setCurrentIndex(pos)
        QMessageBox.information(self, "已清除", "已恢复默认（第 1 回合全开 1→2→3）")


# ---------------------------------------------------------------------------
# 主窗口
# ---------------------------------------------------------------------------


def _make_scroll_area(page: QWidget, object_name: str) -> QScrollArea:
    """把页面包进一个无边框、可自适应宽度的滚动区（窄窗口/低分辨率下不裁掉控件）。

    ``object_name`` 决定 QSS：``pageScroll``（主页面级）/ ``tabScroll``（设置页 Tab 内），
    两者在样式表里都是透明背景 + 无边框。
    """
    area = QScrollArea()
    area.setObjectName(object_name)
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    area.setWidget(page)
    return area


def _scroll_page(page: QWidget) -> QScrollArea:
    """给页面加滚动兜底：窄窗口/低分辨率下不裁掉控件。"""
    return _make_scroll_area(page, "pageScroll")


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Trismegistus · FGO 自动化控制台")
        self._sidebar: QWidget | None = None
        self._brand: QLabel | None = None
        self._fit_to_screen()

        self._session = DeviceSession()
        self._device_worker: DeviceWorker | None = None
        self._task_worker: TaskWorker | None = None
        self._preview: PreviewWorker | None = None
        self._preview_ms = 16
        self._task_active = False
        #: 软停后点「继续」要重跑的队列（从停止的那个任务算起，含后续任务）。
        self._resume_queue: list[tuple[str, str]] | None = None
        self._resume_region = "cn"

        self._log_bridge = LogBridge()
        self._log_handler = QtLogHandler(self._log_bridge)
        logging.getLogger("maafgo").addHandler(self._log_handler)

        central = QWidget()
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self._sidebar = self._build_sidebar()
        root.addWidget(self._sidebar)
        root.addWidget(self._build_content(), 1)
        self.setCentralWidget(central)
        self._update_sidebar_width()

        self._log_bridge.message.connect(self._run_page.append_log)
        self._run_page.stop_requested.connect(self._stop_task)
        self._run_page.resume_requested.connect(self._resume_after_soft_stop)
        self._task_page.start_requested.connect(self._start_task)
        self._connection_page.connect_requested.connect(self._connect_device)
        self._connection_page.disconnect_requested.connect(self._disconnect_device)
        self._settings_page.preview_interval_changed.connect(self._set_preview_interval)
        self._settings_page.data_updated.connect(self._atlas_page.reload)

        self._load_tasks()
        QTimer.singleShot(300, self._connection_page.refresh)

    def _fit_to_screen(self) -> None:
        """按可用屏幕收缩初始尺寸并居中。

        Qt 6 的 availableGeometry 已经是逻辑像素，150% 缩放的 1080p 屏幕只有
        1280x720 可用；固定 1180x760 会顶出屏幕底部。这里同时下调 min size，
        否则小屏上 resize 会被 minimumSize 顶回去。
        """
        screen = QApplication.primaryScreen()
        if screen is None:
            self.resize(1180, 760)
            self.setMinimumSize(820, 560)
            return
        avail = screen.availableGeometry()
        width = min(1180, max(760, avail.width() - 80))
        height = min(760, max(520, avail.height() - 80))
        self.setMinimumSize(min(820, width), min(560, height))
        self.resize(width, height)
        self.move(
            avail.x() + max(0, (avail.width() - width) // 2),
            avail.y() + max(0, (avail.height() - height) // 2),
        )

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._update_sidebar_width()

    def _update_sidebar_width(self) -> None:
        if self._sidebar is None:
            return
        width = self.width()
        if width >= 1100:
            target = 208
        elif width >= 960:
            target = 190
        elif width >= 840:
            target = 174
        else:
            target = 156
        if self._sidebar.width() != target:
            self._sidebar.setFixedWidth(target)
        if self._brand is not None:
            # Trismegistus 比旧的 FGO AUTO 长，字号整体降一档并取消字距，
            # 保证最窄侧栏（156px，内容宽约 124px）也不会把品牌名裁掉。
            size = 22 if target >= 208 else 20 if target >= 190 else 18 if target >= 174 else 16
            self._brand.setStyleSheet(f"font-size:{size}px; letter-spacing:0px;")

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            self._apply_preview_interval()

    # ---- 构建 ----

    def _build_sidebar(self) -> QWidget:
        bar = QWidget()
        bar.setObjectName("sidebar")
        bar.setMinimumWidth(156)
        bar.setMaximumWidth(208)
        bar.setFixedWidth(208)
        layout = QVBoxLayout(bar)
        layout.setContentsMargins(16, 22, 16, 18)
        layout.setSpacing(6)

        logo = QLabel()
        logo.setObjectName("brandLogo")
        logo_path = get_paths().assets / "icon" / "trismegistus_icon_256.png"
        pix = QPixmap(str(logo_path))
        if not pix.isNull():
            target = 84
            logo.setPixmap(
                pix.scaled(
                    target,
                    target,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
            logo.setFixedSize(target, target)
        logo.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        logo.setToolTip("灵子演算装置·特里斯墨吉斯忒斯")
        layout.addWidget(logo)

        brand = QLabel("Tris<span style='color:#4da3ff'>megistus</span>")
        brand.setObjectName("brand")
        brand.setTextFormat(Qt.TextFormat.RichText)
        brand.setMinimumWidth(0)
        self._brand = brand
        layout.addWidget(brand)
        sub = QLabel("FGO 自动化控制台")
        sub.setObjectName("brandSub")
        layout.addWidget(sub)
        layout.addSpacing(22)

        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)
        self._nav_buttons: list[QPushButton] = []
        for index, text in enumerate(
            ("连接设备", "任务", "运行", "数据资源图鉴", "智能通关", "设置")
        ):
            btn = QPushButton(text)
            btn.setObjectName("nav")
            btn.setCheckable(True)
            btn.setMinimumHeight(40)
            btn.clicked.connect(lambda _=False, i=index: self._switch_page(i))
            self._nav_group.addButton(btn, index)
            layout.addWidget(btn)
            self._nav_buttons.append(btn)
        self._nav_buttons[0].setChecked(True)
        layout.addStretch(1)

        self.side_status = StatusPill("未连接")
        layout.addWidget(self.side_status)
        version = QLabel(f"v{APP_VERSION} · M2")
        version.setObjectName("brandSub")
        layout.addWidget(version)
        return bar

    def _build_content(self) -> QWidget:
        self._stack = QStackedWidget()
        self._connection_page = ConnectionPage()
        self._task_page = TaskPage()
        self._run_page = RunPage()
        self._atlas_page = AtlasPage()
        from app.smart_page import SmartPlanPage

        self._smart_page = SmartPlanPage()
        self._settings_page = SettingsPage()
        for page in (
            self._connection_page,
            self._task_page,
            self._run_page,
            self._atlas_page,
            self._smart_page,
            self._settings_page,
        ):
            # 每页独立滚动：窗口变窄/变矮时显示滚动条，而不是把控件裁到边框外。
            self._stack.addWidget(_scroll_page(page))
        self._connection_page.bind(self._session)
        return self._stack

    def _switch_page(self, index: int) -> None:
        self._stack.setCurrentIndex(index)
        if 0 <= index < len(self._nav_buttons):
            self._nav_buttons[index].setChecked(True)
        if index == 3:
            self._atlas_page.ensure_loaded()
        self._apply_preview_interval()

    def _load_tasks(self) -> None:
        tasks = load_tasks(get_paths().interface)
        self._task_page.load(tasks)

    # ---- 设备 ----

    def _connect_device(self) -> None:
        if self._device_worker is not None and self._device_worker.isRunning():
            return
        self._connection_page.set_busy(True, "连接中…")
        worker = DeviceWorker(self._session, "connect", self)
        self._device_worker = worker
        worker.done.connect(self._on_device_connected)
        worker.failed.connect(self._on_device_failed)
        worker.finished.connect(self._clear_device_worker)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _clear_device_worker(self) -> None:
        self._device_worker = None

    def _on_device_connected(self, data: object) -> None:
        if not isinstance(data, dict):
            return
        self._connection_page.set_connected(data)
        self.side_status.set_state("ok", "设备已连接")
        self._task_page.set_device_connected(True)
        self._run_page.set_preview_hint("实时")
        self._start_preview()
        log.info("设备已连接：%s", data["info"].label)
        self._switch_page(1)

    def _on_device_failed(self, message: str) -> None:
        self._connection_page.show_error(message)
        self.side_status.set_state("error", "连接失败")
        QMessageBox.warning(self, "连接失败", message)

    def _disconnect_device(self) -> None:
        if self._task_worker is not None and self._task_worker.isRunning():
            QMessageBox.information(self, "任务运行中", "请先停止任务，再断开设备。")
            return
        self._stop_preview()
        self._session.disconnect()
        self._connection_page.set_disconnected()
        self._task_page.set_device_connected(False)
        self.side_status.set_state("idle", "未连接")
        self._run_page.set_preview_hint("等待连接")
        self._run_page.preview.clear_frame()

    def _start_preview(self) -> None:
        self._stop_preview()
        if not self._session.connected:
            return
        self._preview = PreviewWorker(
            self._session,
            self._effective_preview_interval(),
            self,
            frame_ack=self._run_page.preview.frame_ack,
        )
        self._preview.frame.connect(self._run_page.preview.set_frame)
        self._preview.error.connect(lambda msg: self._run_page.set_preview_hint(f"预览失败：{msg[:30]}"))
        self._preview.finished.connect(self._preview.deleteLater)
        self._preview.start()

    def _stop_preview(self) -> None:
        if self._preview is not None:
            self._preview.stop()
            self._preview.wait(3000)
            self._preview = None

    def _set_preview_interval(self, value: int) -> None:
        self._preview_ms = max(8, value)
        self._apply_preview_interval()

    def _apply_preview_interval(self) -> None:
        if self._preview is not None:
            self._preview.set_interval(self._effective_preview_interval())

    def _effective_preview_interval(self) -> int:
        # 不在运行页 / 窗口最小化时降到 5 FPS，避免 60 FPS 预览白白占 CPU。
        if getattr(self, "_stack", None) is None:
            return 200
        if not self.isVisible() or self.isMinimized() or self._stack.currentIndex() != 2:
            return 200
        # 任务运行时预览给识别/点击让路，至少 33ms 一帧。
        return max(33, self._preview_ms) if self._task_active else self._preview_ms

    # ---- 任务 ----

    def _start_task(self, tasks: object) -> None:
        if not self._session.connected:
            QMessageBox.warning(self, "设备未连接", "请先在“连接设备”页连接模拟器。")
            self._switch_page(0)
            return
        if self._task_worker is not None and self._task_worker.isRunning():
            return
        if not isinstance(tasks, (list, tuple)):
            return
        selected = [task for task in tasks if isinstance(task, TaskSpec)]
        if not selected:
            return

        queue = [(task.label, task.entry) for task in selected]
        # 每日任务 / 各魔神柱任务按右侧栏设置的「运行次数」（1~99）展开成 N 个
        # 顺序队列项；其它任务不受影响。每个魔神柱入口使用自己的配置。
        has_daily = any(task.entry == DAILY_TASK_ENTRY for task in selected)
        demon_entries = [
            task.entry for task in selected if is_demon_entry(task.entry)
        ]
        if has_daily or demon_entries:
            demon_configs = {
                entry: self._task_page.demon_config(entry)
                for entry in dict.fromkeys(demon_entries)
            }
            queue = expand_task_queue(
                queue,
                daily_runs=self._task_page.daily_runs() if has_daily else 1,
                demon_runs=(
                    self._task_page.demon_runs(DEMON_TASK_ENTRY)
                    if DEMON_TASK_ENTRY in demon_configs
                    else 1
                ),
                demon_infinite=(
                    self._task_page.demon_infinite(DEMON_TASK_ENTRY)
                    if DEMON_TASK_ENTRY in demon_configs
                    else False
                ),
                demon_configs=demon_configs or None,
            )
        # 区服资源统一在「设置 → 常规」里管理（不再挂在任务页右侧栏）
        region = self._settings_page.current_region()
        self._resume_queue = None
        self._start_queue(queue, region)

    def _start_queue(self, queue: list[tuple[str, str]], region: str) -> None:
        """启动一条任务队列。用户点运行和软停后点「继续」都走这里。"""
        if not queue:
            return
        if not self._session.connected:
            QMessageBox.warning(self, "设备未连接", "请先在“连接设备”页连接模拟器。")
            self._switch_page(0)
            return
        if self._task_worker is not None and self._task_worker.isRunning():
            return

        self._switch_page(2)
        self._run_page.begin([label for label, _ in queue], region)
        self._task_page.set_running(True)
        self._task_active = True
        if self._preview is not None:
            self._preview.set_interval(self._effective_preview_interval())

        self._task_worker = TaskWorker(self._session.device, queue, region, self)
        self._task_worker.node.connect(self._run_page.set_node)
        self._task_worker.task_started.connect(self._run_page.task_started)
        self._task_worker.task_finished.connect(self._run_page.task_finished)
        self._task_worker.safety_stop.connect(self._on_safety_stop)
        self._task_worker.finished_ok.connect(self._on_queue_finished)
        self._task_worker.finished.connect(self._task_worker.deleteLater)
        self._task_worker.start()

    def _on_safety_stop(
        self,
        kind: str,
        index: int,
        label: str,
        entry: str,
        reason: str,
        screenshot: str,
    ) -> None:
        """接收两档停止：软停存下剩余队列等「继续」，硬停什么都不留。"""
        self._run_page.show_safety_stop(kind, reason, screenshot)
        if kind == "soft":
            # index 是 1-based；从停下的那个任务开始重跑，它后面的任务也一起带回。
            self._resume_queue = [(label, entry)]
            worker = self._task_worker
            if worker is not None:
                self._resume_queue.extend(worker.remaining_after(index))
            self._resume_region = worker.region if worker is not None else "cn"
            log.warning("软停：%s；剩余 %d 个任务等待继续", reason, len(self._resume_queue))
        else:
            self._resume_queue = None
            log.error("硬停：%s；不提供继续", reason)

    def _resume_after_soft_stop(self) -> None:
        if self._resume_queue is None:
            return
        if self._task_worker is not None and self._task_worker.isRunning():
            return
        queue = self._resume_queue
        self._resume_queue = None
        log.info("软停后继续：重跑 %d 个任务", len(queue))
        self._start_queue(queue, self._resume_region)

    def _stop_task(self) -> None:
        if self._task_worker is not None:
            self._task_worker.stop()

    def _on_queue_finished(self, ok: bool, message: str) -> None:
        self._run_page.finish(ok, message)
        self._task_page.set_running(False)
        self._task_worker = None
        self._task_active = False
        if self._preview is not None:
            self._preview.set_interval(self._effective_preview_interval())
        if not ok:
            if "已停止" in message:
                log.info("任务队列已停止：%s", message)
            else:
                log.warning("任务队列结束：%s", message)

    # ---- 关闭 ----

    def _shutdown(self) -> None:
        if getattr(self, "_cleaned", False):
            return
        self._cleaned = True

        self._connection_page.shutdown()
        worker = self._device_worker
        if worker is not None and worker.isRunning():
            worker.wait(15000)
        self._device_worker = None

        task = self._task_worker
        if task is not None and task.isRunning():
            task.stop()
            task.wait(8000)
        self._task_worker = None
        self._task_active = False

        update = getattr(getattr(self, "_settings_page", None), "_update_worker", None)
        if update is not None and update.isRunning():
            update.wait(15000)
        if getattr(self, "_settings_page", None) is not None:
            self._settings_page._update_worker = None

        self._stop_preview()
        self._session.disconnect()
        logging.getLogger("maafgo").removeHandler(self._log_handler)

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._task_worker is not None and self._task_worker.isRunning():
            reply = QMessageBox.question(
                self,
                "任务运行中",
                "任务还在运行，确定退出并停止任务吗？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
        self._shutdown()
        super().closeEvent(event)


# ---------------------------------------------------------------------------
# 样式
# ---------------------------------------------------------------------------

_QSS = """
* { font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif; font-size: 13px; }
QMainWindow, QWidget { background: #0f1419; color: #e6edf3; }
QLabel { background: transparent; }
#sidebar { background: #121820; border-right: 1px solid #222d38; }
#brandLogo { background: transparent; }
#brand { font-size: 24px; font-weight: 700; color: #ffffff; letter-spacing: 1px; }
#brandSub { color: #6f7f90; font-size: 11px; }
#pageTitle { font-size: 24px; font-weight: 700; color: #ffffff; }
#deviceName { font-size: 18px; font-weight: 600; color: #ffffff; }
#muted { color: #8b98a5; }
#cardTitle { font-weight: 600; color: #cdd9e5; }
#card { background: #171d24; border: 1px solid #26313c; border-radius: 12px; }
#statusPill { border-radius: 10px; padding: 2px 9px; font-size: 11px; font-weight: 600; }
#statusPill[state="idle"] { background: #26313c; color: #9aa8b6; }
#statusPill[state="busy"] { background: #3a2d12; color: #f0b429; }
#statusPill[state="ok"] { background: #123326; color: #3ddc84; }
#statusPill[state="warn"] { background: #3a2d12; color: #f0b429; }
#statusPill[state="error"] { background: #3a1717; color: #ff6b6b; }
QPushButton { background: #222d38; color: #dbe6f0; border: 1px solid #2f3d4a;
              border-radius: 8px; padding: 7px 14px; }
QPushButton:hover { background: #2a3743; border-color: #3d5060; }
QPushButton:pressed { background: #1b242d; }
QPushButton:disabled { color: #5f6b78; background: #1b222a; border-color: #242e38; }
QPushButton#primary { background: #1f6feb; border-color: #1f6feb; color: #ffffff; font-weight: 600; }
QPushButton#primary:hover { background: #2f7ff5; }
QPushButton#primary:disabled { background: #24384f; border-color: #24384f; color: #7387a0; }
QPushButton#danger { background: #3a1717; border-color: #5c2424; color: #ff8e8e; }
QPushButton#danger:hover { background: #4a1d1d; }
QPushButton#danger:disabled { background: #1b222a; border-color: #242e38; color: #5f6b78; }
QPushButton#flat { background: transparent; border: 1px solid #2b3742; padding: 4px 10px; }
QPushButton#flat:hover { background: #222d38; }
QPushButton#nav { text-align: left; padding: 9px 14px; background: transparent;
                  border: 1px solid transparent; color: #9aa8b6; font-size: 14px; }
QPushButton#nav:hover { background: #1a232c; color: #dbe6f0; }
QPushButton#nav:checked { background: #1c2a38; border-color: #2b4257; color: #ffffff; font-weight: 600; }
QListWidget { background: transparent; border: none; outline: none; }
QListWidget#taskList::item { background: #131a21; border: 1px solid #222d38;
                             border-radius: 9px; padding: 10px 12px; color: #c6d2de; }
QListWidget#taskList::item:hover { background: #1a232c; border-color: #2e4050; }
QListWidget#taskList::item:selected { background: #17293b; border-color: #2f6da8; color: #ffffff; }
QListWidget#atlasList::item { background: #131a21; border: 1px solid #222d38;
                              border-radius: 8px; padding: 8px 10px; color: #c6d2de; margin: 2px 0; }
QListWidget#atlasList::item:hover { background: #1a232c; border-color: #2e4050; }
QListWidget#atlasList::item:selected { background: #17293b; border-color: #2f6da8; color: #ffffff; }
QListWidget::item { padding: 6px 8px; border-radius: 6px; }
QListWidget::item:selected { background: #1c2a38; color: #ffffff; }
QComboBox { background: #131a21; border: 1px solid #2a3642; border-radius: 7px; padding: 6px 10px; }
QComboBox:hover { border-color: #3d5060; }
QComboBox QAbstractItemView { background: #171d24; border: 1px solid #2a3642;
                             selection-background-color: #1c2a38; }
QLineEdit { background: #131a21; border: 1px solid #2a3642; border-radius: 7px; padding: 7px 10px; }
QLineEdit:focus { border-color: #1f6feb; }
QPlainTextEdit { background: #0c1116; border: 1px solid #222d38; border-radius: 8px;
                 color: #b9c7d4; selection-background-color: #1f6feb; padding: 6px; }
QPlainTextEdit#log { font-family: "Cascadia Mono", "Consolas", monospace; font-size: 12px; }
QPlainTextEdit#recent { font-size: 12px; }
#preview { background: #080b0e; border: 1px solid #222d38; border-radius: 8px; color: #5f6b78; }
#atlasImage { background: #0c1116; border: 1px solid #26313c; border-radius: 10px; color: #5f6b78; }
#atlasTitle { font-size: 22px; font-weight: 700; color: #ffffff; }
#atlasTags { color: #7cc4ff; font-size: 12px; }
#atlasDesc { color: #b9c7d4; background: #11171d; border: 1px solid #222d38;
             border-radius: 8px; padding: 10px; }
#featureTitle { font-size: 14px; font-weight: 600; color: #7cc4ff; }
#featureBullet { color: #4da3ff; font-weight: 700; }
#featurePoint { color: #dbe6f0; }
QTabBar { background: transparent; }
QTabBar::tab { background: transparent; color: #8b98a5; padding: 8px 14px; }
QTabBar::tab:selected { color: #ffffff; border-bottom: 2px solid #1f6feb; }
QTabBar::tab:hover { color: #dbe6f0; }
#nodeName { font-size: 17px; font-weight: 600; color: #7cc4ff; }
QSplitter::handle { background: #0f1419; width: 8px; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: #2b3742; border-radius: 5px; min-height: 24px; }
QScrollBar::handle:vertical:hover { background: #3d5060; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }
QScrollBar::handle:horizontal { background: #2b3742; border-radius: 5px; min-width: 24px; }
QScrollBar::handle:horizontal:hover { background: #3d5060; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }
QScrollArea#pageScroll, QScrollArea#tabScroll { background: transparent; border: none; }
QScrollArea#pageScroll > QWidget > QWidget, QScrollArea#tabScroll > QWidget > QWidget {
    background: transparent;
}
QTabWidget::pane { border: 1px solid #26313c; border-radius: 10px; background: #171d24; }
QTabBar::tab { background: transparent; color: #8b98a5; padding: 8px 18px; }
QTabBar::tab:selected { color: #ffffff; border-bottom: 2px solid #1f6feb; }
QSlider::groove:horizontal { height: 4px; background: #26313c; border-radius: 2px; }
QSlider::handle:horizontal { width: 14px; height: 14px; margin: -5px 0;
                             background: #4da3ff; border-radius: 7px; }
"""


def _apply_window_icon(app: QApplication) -> None:
    """给应用和所有窗口设置项目图标（特里斯墨吉斯忒斯机设图标）。"""
    icon_path = get_paths().assets / "icon" / "trismegistus.ico"
    if icon_path.is_file():
        app.setWindowIcon(QIcon(str(icon_path)))


def run_window() -> int:
    """GUI 入口（app/gui.py 调用）。"""
    app = QApplication(sys.argv)
    app.setApplicationName("Trismegistus")
    _apply_window_icon(app)
    app.setFont(QFont("Microsoft YaHei UI", 10))
    app.setStyleSheet(_QSS)
    window = MainWindow()
    app.aboutToQuit.connect(window._shutdown)
    window.show()
    return app.exec()
