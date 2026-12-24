"""Custom Action：在魔神柱关卡面板里选择目标关卡（最上方的「马亚尔·永恒 追忆战 δ」）。

δ / γ / β 三行 OCR 文本几乎一致（δ 常漏读后缀、β 偶读成 8），视觉模板互相 >0.95
无法区分；列表顺序固定 δ→γ→β，因此按 OCR 行 y 坐标取最上方的一行点击。
逻辑在 ``agent/flow/demon_pillar.py::SelectDemonQuest``。

pipeline 用法::

    "action": {
      "type": "Custom",
      "param": {"custom_action": "select_demon_quest"}
    }
"""

from __future__ import annotations

from maa.context import Context
from maa.custom_action import CustomAction

from agent.custom import context
from agent.infra.logging import get_logger

log = get_logger("select_demon_quest")


class SelectDemonQuestAction(CustomAction):
    """MaaFW 胶水：OCR 右侧面板 → 取最上方目标行 → 点击进入助战选择。"""

    def run(self, context_: Context, argv: CustomAction.RunArg):
        """选关并点击；成功返回 True，由 pipeline 接到助战/编队/战斗流程。"""
        import time  # noqa: PLC0415

        try:
            from agent.flow.demon_pillar import build_select_demon_quest  # noqa: PLC0415
            from agent.vision.ocr import MaaFWOcr  # noqa: PLC0415

            # 本任务不做任务级指定助战（沿用全局助战），清掉上一次任务残留的任务级提示。
            context.clear_task_support_candidates()

            screencap, click = context.controller_adapters(context_)
            ocr = MaaFWOcr(context_)

            def read_ocr(frame, roi):
                return ocr.with_frame(frame).items(roi)

            selector = build_select_demon_quest(screencap, click, read_ocr, sleep=time.sleep)
            result = selector.run()
            for line in result.trace:
                log.info("魔神柱选关 %s", line)
            if result.ok:
                log.info("已选择魔神柱目标关卡 δ @ %s", result.click_point)
                return True
            log.warning("魔神柱选关失败：%s", result.reason)
            return False
        except Exception:  # noqa: BLE001
            log.exception("魔神柱选关异常")
            return False