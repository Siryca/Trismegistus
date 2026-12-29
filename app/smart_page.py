"""「智能通关」规划预览页（不依赖设备）。

功能：选择 SmartScenario JSON（固定编队）或 SmartRoster JSON（从者池自动编队），
选择策略筛选，离线生成多策略候选方案，在左侧列表查看候选摘要，在右侧查看
逐回合动作、指标、假设说明（自动编队额外显示编队与粗筛理由），可把选中方案
保存为「当前战斗方案」供实机智能脚本使用。

本页不操作设备、不启动战斗，也不修改游戏状态；它把阶段一离线规划核心
以可视化方式暴露给用户，便于检查候选方案后再进入下一阶段的实机接入。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from agent.infra.paths import paths as get_paths
from agent.smart import (
    STRATEGY_LABELS,
    SmartScenario,
    Strategy,
    format_candidate,
    plan_candidates,
)
from agent.smart.config import (
    STRATEGY_ALL,
    SmartBattleSelectionStore,
    SmartPlanConfigStore,
    strategy_choices,
)
from agent.smart.roster import (
    RosterOption,
    SmartRoster,
    format_roster_option,
    looks_like_roster,
    plan_roster,
)


def _default_scenario_path() -> str:
    """默认场景：优先用户配置，其次打包内置示例场景。"""
    candidate = get_paths().assets / "smart" / "sample_scenario.json"
    return str(candidate) if candidate.is_file() else ""


class SmartPlanPage(QWidget):
    """智能通关离线规划预览页。"""

    def __init__(
        self,
        store: SmartPlanConfigStore | None = None,
        parent: QWidget | None = None,
        selection_store: SmartBattleSelectionStore | None = None,
    ) -> None:
        super().__init__(parent)
        self._store = store or SmartPlanConfigStore()
        self._selection_store = selection_store or SmartBattleSelectionStore()
        self._report: Any = None
        self._scenario: SmartScenario | None = None
        self._roster_mode = False
        self._build_ui()
        self._load_saved()

    # ---- UI -------------------------------------------------------------
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(28, 24, 28, 24)
        outer.setSpacing(16)

        title = QLabel("智能通关")
        title.setObjectName("pageTitle")
        outer.addWidget(title)

        subtitle = QLabel(
            "读取场景 JSON（固定编队 SmartScenario）或从者池 JSON（自动编队 SmartRoster），"
            "离线生成最速 / 最稳定 / 最少回合 / 低操作 / 均衡候选方案。"
            "本页只做规划预览，不连接设备、不操作游戏。"
        )
        subtitle.setObjectName("muted")
        subtitle.setWordWrap(True)
        outer.addWidget(subtitle)

        # 场景与策略控制条
        control = QFrame()
        control.setObjectName("card")
        control_layout = QVBoxLayout(control)
        control_layout.setContentsMargins(16, 14, 16, 14)
        control_layout.setSpacing(10)

        path_row = QHBoxLayout()
        path_row.setSpacing(8)
        path_row.addWidget(QLabel("场景 JSON"))
        self._scenario_edit = QLineEdit()
        self._scenario_edit.setPlaceholderText("选择 SmartScenario JSON 文件")
        self._scenario_edit.setMinimumHeight(32)
        path_row.addWidget(self._scenario_edit, 1)
        self._browse_btn = QPushButton("选择文件…")
        self._browse_btn.setObjectName("flat")
        self._browse_btn.clicked.connect(self._browse)
        path_row.addWidget(self._browse_btn)
        control_layout.addLayout(path_row)

        strategy_row = QHBoxLayout()
        strategy_row.setSpacing(8)
        strategy_row.addWidget(QLabel("方案策略"))
        self._strategy_combo = QComboBox()
        for value in strategy_choices():
            if value == STRATEGY_ALL:
                self._strategy_combo.addItem("全部候选方案", STRATEGY_ALL)
            else:
                strategy = Strategy(value)
                self._strategy_combo.addItem(STRATEGY_LABELS.get(strategy, value), value)
        self._strategy_combo.currentIndexChanged.connect(self._on_strategy_changed)
        strategy_row.addWidget(self._strategy_combo)
        strategy_row.addStretch(1)
        self._select_btn = QPushButton("设为当前战斗方案")
        self._select_btn.setObjectName("flat")
        self._select_btn.setMinimumHeight(36)
        self._select_btn.setToolTip(
            "保存当前选中的候选方案到 config/smart_plan_selected.json，供实机战斗脚本使用。"
        )
        self._select_btn.clicked.connect(self._apply_selected)
        strategy_row.addWidget(self._select_btn)
        self._generate_btn = QPushButton("生成方案")
        self._generate_btn.setObjectName("primary")
        self._generate_btn.setMinimumHeight(36)
        self._generate_btn.clicked.connect(self._generate)
        strategy_row.addWidget(self._generate_btn)
        control_layout.addLayout(strategy_row)

        self._status = QLabel("")
        self._status.setObjectName("muted")
        self._status.setWordWrap(True)
        control_layout.addWidget(self._status)
        outer.addWidget(control)

        # 候选列表 + 详情
        body = QHBoxLayout()
        body.setSpacing(16)
        left = QFrame()
        left.setObjectName("card")
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(14, 14, 14, 14)
        left_layout.setSpacing(8)
        left_title = QLabel("候选方案")
        left_title.setStyleSheet("font-size:13px;font-weight:600;")
        left_layout.addWidget(left_title)
        self._candidate_list = QListWidget()
        self._candidate_list.setObjectName("atlasList")
        self._candidate_list.setWordWrap(True)
        self._candidate_list.currentRowChanged.connect(self._show_candidate)
        left_layout.addWidget(self._candidate_list, 1)
        body.addWidget(left, 2)

        right = QFrame()
        right.setObjectName("card")
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(16, 14, 16, 14)
        right_layout.setSpacing(8)
        right_title = QLabel("方案详情")
        right_title.setStyleSheet("font-size:13px;font-weight:600;")
        right_layout.addWidget(right_title)
        self._detail = QPlainTextEdit()
        self._detail.setReadOnly(True)
        self._detail.setPlaceholderText(
            "点击「生成方案」后，在左侧选择候选方案查看逐回合动作与说明。"
        )
        right_layout.addWidget(self._detail, 1)
        body.addWidget(right, 3)
        outer.addLayout(body, 1)

    # ---- 配置回填 -------------------------------------------------------
    def _load_saved(self) -> None:
        saved_path = self._store.scenario_path
        path = (
            saved_path
            if saved_path and Path(saved_path).is_file()
            else _default_scenario_path()
        )
        self._scenario_edit.setText(path)
        strategy = self._store.strategy
        index = self._strategy_combo.findData(strategy)
        if index < 0:
            index = 0
        self._strategy_combo.blockSignals(True)
        self._strategy_combo.setCurrentIndex(index)
        self._strategy_combo.blockSignals(False)

    def _on_strategy_changed(self, *_args: Any) -> None:
        try:
            self._store.update(
                strategy=str(self._strategy_combo.currentData() or STRATEGY_ALL)
            )
        except OSError:
            pass
        self._status.setText("策略已切换，点击「生成方案」刷新候选。")

    def _browse(self) -> None:
        path, _filter = QFileDialog.getOpenFileName(
            self,
            "选择智能通关场景 JSON",
            self._scenario_edit.text() or str(get_paths().assets),
            "JSON 文件 (*.json);;所有文件 (*)",
        )
        if path:
            self._scenario_edit.setText(path)

    # ---- 规划 -----------------------------------------------------------
    def _current_strategies(self) -> tuple[Strategy, ...] | None:
        value = str(self._strategy_combo.currentData() or STRATEGY_ALL)
        if value == STRATEGY_ALL or not value:
            return None
        try:
            return (Strategy(value),)
        except ValueError:
            return None

    def _generate(self) -> None:
        """读取场景并生成候选方案；失败只在页面状态栏提示，不弹阻塞窗口。"""
        path_text = self._scenario_edit.text().strip()
        if not path_text:
            self._set_error("请先选择场景 JSON 文件。")
            return
        path = Path(path_text)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if looks_like_roster(raw):
                roster = SmartRoster.from_dict(raw)
            else:
                scenario = SmartScenario.from_dict(raw)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            self._set_error(f"读取场景失败：{exc}")
            return

        if looks_like_roster(raw):
            try:
                roster_report = plan_roster(
                    roster, strategies=self._current_strategies()
                )
            except Exception as exc:  # noqa: BLE001 - 规划异常反馈到界面，不让窗口崩
                self._set_error(f"规划失败：{exc}")
                return
            self._report = roster_report
            self._scenario = None
            self._roster_mode = True
            self._save_scenario_path(path)
            self._candidate_list.blockSignals(True)
            self._candidate_list.clear()
            for option in roster_report.options:
                item = QListWidgetItem()
                item.setData(Qt.ItemDataRole.UserRole, option)
                metrics = option.candidate.metrics
                stable = "最差伤害稳定" if metrics.guaranteed_win else "最低伤害需补刀"
                item.setText(
                    f"{option.title} · {metrics.estimated_seconds:.1f}s · "
                    f"{metrics.operations} 次操作 · {stable}"
                )
                self._candidate_list.addItem(item)
            self._candidate_list.blockSignals(False)
            self._show_roster_result(roster_report)
            return
        try:
            report = plan_candidates(scenario, strategies=self._current_strategies())
        except Exception as exc:  # noqa: BLE001 - 规划异常反馈到界面，不让窗口崩
            self._set_error(f"规划失败：{exc}")
            return

        self._report = report
        self._scenario = scenario
        self._roster_mode = False
        self._save_scenario_path(path)

        self._candidate_list.blockSignals(True)
        self._candidate_list.clear()
        for candidate in report.candidates:
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, candidate)
            stable = (
                "最差伤害稳定"
                if candidate.metrics.guaranteed_win
                else "最低伤害需补刀"
            )
            item.setText(
                f"{candidate.title} · {candidate.metrics.estimated_seconds:.1f}s · "
                f"{candidate.metrics.operations} 次操作 · {stable}"
            )
            self._candidate_list.addItem(item)
        self._candidate_list.blockSignals(False)

        warning_text = "；".join(report.warnings)
        if report.candidates:
            status = (
                f"场景「{report.scenario_name}」已生成 {len(report.candidates)} 个候选方案。"
            )
            if warning_text:
                status += f" 提示：{warning_text}"
            self._status.setText(status)
            self._candidate_list.setCurrentRow(0)
            self._show_candidate(0)
        else:
            self._detail.setPlainText("未找到可行方案。\n" + warning_text)
            self._status.setText(
                f"场景「{report.scenario_name}」未找到可行方案。"
                f"{(' ' + warning_text) if warning_text else ''}"
            )

    def _save_scenario_path(self, path: Path) -> None:
        try:
            self._store.update(
                scenario_path=str(path),
                strategy=str(self._strategy_combo.currentData() or STRATEGY_ALL),
            )
        except OSError:
            pass

    def _show_roster_result(self, report: Any) -> None:
        """展示自动编队结果（候选为空时写明原因与告警）。"""
        warning_text = "；".join(report.warnings)
        if report.options:
            status = (
                f"从者池「{report.roster_name}」已生成 {len(report.options)} 个编队方案。"
            )
            if warning_text:
                status += f" 提示：{warning_text}"
            self._status.setText(status)
            self._candidate_list.setCurrentRow(0)
            self._show_candidate(0)
        else:
            self._detail.setPlainText("未找到可行编队方案。\n" + warning_text)
            self._status.setText(
                f"从者池「{report.roster_name}」未找到可行编队方案。"
                f"{(' ' + warning_text) if warning_text else ''}"
            )

    def _set_error(self, message: str) -> None:
        self._report = None
        self._scenario = None
        self._roster_mode = False
        self._candidate_list.clear()
        self._detail.clear()
        self._status.setText(message)

    def _show_candidate(self, row: int) -> None:
        if row < 0 or row >= self._candidate_list.count():
            self._detail.clear()
            return
        item = self._candidate_list.item(row)
        data = item.data(Qt.ItemDataRole.UserRole) if item else None
        if data is None:
            self._detail.clear()
            return
        if isinstance(data, RosterOption):
            self._detail.setPlainText(format_roster_option(data))
        else:
            self._detail.setPlainText(format_candidate(data))

    def _apply_selected(self) -> None:
        """把当前候选方案/编队方案写入选中方案文件；失败只在状态栏提示。"""
        if self._report is None:
            self._status.setText("请先生成方案，再选择要用于实机战斗的候选方案。")
            return
        item = self._candidate_list.currentItem()
        data = item.data(Qt.ItemDataRole.UserRole) if item else None
        if isinstance(data, RosterOption):
            scenario = data.scenario
            strategy = data.candidate.strategy
            title = data.title
        elif data is not None and self._scenario is not None:
            scenario = self._scenario
            strategy = data.strategy
            title = data.title
        else:
            self._status.setText("请先在左侧选择一个候选方案。")
            return
        try:
            self._selection_store.save(scenario, strategy, title=title)
        except OSError as exc:
            self._status.setText(f"保存当前战斗方案失败：{exc}")
            return
        self._status.setText(
            f"已将「{title}」设为当前战斗方案（{self._selection_store.path}）。"
        )


__all__ = ["SmartPlanPage"]