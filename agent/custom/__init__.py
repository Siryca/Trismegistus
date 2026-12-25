"""MaaFW Custom Action 层：战斗引擎与 pipeline 的桥接。

识别出战从者（identify_formation）与自动战斗（auto_battle）通过进程级单例
（context.py）共享出战从者映射。

注意：register_all 里的 register_custom_action 调用会被
tools/validate_pipeline.py 的 AST 扫描识别为「已注册的 custom_action 名」，
pipeline 里的 custom_action 节点必须与这里的名字一致。
"""

from agent.custom.auto_battle import AutoBattleAction
from agent.custom.demon_run_entry import DemonRunEntryAction
from agent.custom.ensure_home import EnsureHomeAction
from agent.custom.goto_daily import GotoDailyAction
from agent.custom.goto_demon_pillar import GotoDemonPillarAction
from agent.custom.identify_formation import IdentifyFormationAction
from agent.custom.launch_game import LaunchGameAction
from agent.custom.page_recover import PageRecoverAction
from agent.custom.select_daily import SelectDailyQuestAction
from agent.custom.select_demon_quest import SelectDemonQuestAction
from agent.custom.select_fixed_quest import SelectFixedQuestAction
from agent.custom.select_support import SelectSupportAction

__all__ = [
    "AutoBattleAction",
    "DemonRunEntryAction",
    "EnsureHomeAction",
    "GotoDailyAction",
    "GotoDemonPillarAction",
    "IdentifyFormationAction",
    "LaunchGameAction",
    "PageRecoverAction",
    "SelectDailyQuestAction",
    "SelectDemonQuestAction",
    "SelectFixedQuestAction",
    "SelectSupportAction",
    "register_all",
]


def register_all(resource) -> None:
    """把所有 Custom Action 注册到 Resource。headless 加载资源后调用。"""
    resource.register_custom_action("auto_battle", AutoBattleAction())
    resource.register_custom_action("demon_run_entry", DemonRunEntryAction())
    resource.register_custom_action("ensure_home", EnsureHomeAction())
    resource.register_custom_action("goto_daily", GotoDailyAction())
    resource.register_custom_action("goto_demon_pillar", GotoDemonPillarAction())
    resource.register_custom_action("identify_formation", IdentifyFormationAction())
    resource.register_custom_action("launch_game", LaunchGameAction())
    resource.register_custom_action("page_recover", PageRecoverAction())
    resource.register_custom_action("select_daily_quest", SelectDailyQuestAction())
    resource.register_custom_action("select_demon_quest", SelectDemonQuestAction())
    resource.register_custom_action("select_fixed_quest", SelectFixedQuestAction())
    resource.register_custom_action("select_support", SelectSupportAction())
