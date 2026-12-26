"""Custom Action：导航到终章 2.0 指定魔神柱的目标关卡面板。

从任意界面出发：主界面 / Ordeal Call 地图点「终章」入口 → Lostbelt 地图 OCR 找
目标 Lostbelt 晶簇（不硬记坐标，当前屏没有就按实测序列平移并每次重新 OCR）→
右侧出现目标魔神柱关卡面板即成功。逻辑在 ``agent/flow/demon_pillar.py``，关卡
规格（Lostbelt 编号与标题关键词）来自 ``agent/flow/demon_tasks.py``。

pipeline 用法::

    "action": {
      "type": "Custom",
      "param": {
        "custom_action": "goto_demon_pillar",
        "custom_action_param": {"quest": "gamma"}
      }
    }

``quest`` 缺省时沿用旧任务（马亚尔·永恒 追忆战 δ）。
"""

from __future__ import annotations

from maa.context import Context
from maa.custom_action import CustomAction

from agent.custom import context
from agent.infra.logging import get_logger

log = get_logger("goto_demon_pillar")


class GotoDemonPillarAction(CustomAction):
    """MaaFW 胶水：把 Context 适配为 GotoDemonPillar 所需的 screencap/click/library/ocr/swipe。"""

    def run(self, context_: Context, argv: CustomAction.RunArg):
        """执行一次导航；返回是否已到达目标魔神柱关卡面板（失败由 on_error 页面回退接手）。"""
        import time  # noqa: PLC0415

        try:
            from agent.flow.demon_pillar import build_goto_demon_pillar  # noqa: PLC0415
            from agent.flow.demon_tasks import resolve_demon_spec  # noqa: PLC0415
            from agent.vision.ocr import MaaFWOcr  # noqa: PLC0415

            spec = resolve_demon_spec(getattr(argv, "custom_action_param", None))
            screencap, click = context.controller_adapters(context_)
            library = context.get_templates()
            swipe = context.swipe_adapter(context_)
            ocr = MaaFWOcr(context_)

            def read_ocr(frame, roi):
                """把 OCR 绑定到当前帧再读 ROI（不绑帧会静默返回空列表）。"""
                return ocr.with_frame(frame).items(roi)

            nav = build_goto_demon_pillar(
                screencap,
                click,
                library,
                read_ocr,
                swipe=swipe,
                sleep=time.sleep,
                spec=spec,
            )
            result = nav.run()
            for line in result.trace:
                log.info("魔神柱导航(%s) %s", spec.quest_label, line)
            if result.ok:
                log.info("已到魔神柱关卡面板「%s」（%d 步）", spec.quest_label, result.steps)
                return True
            log.warning("魔神柱导航失败（%s）：%s", spec.quest_label, result.reason)
            return False
        except Exception:  # noqa: BLE001 - CustomAction 只认 True/False，异常不能穿透
            log.exception("魔神柱导航异常")
            return False