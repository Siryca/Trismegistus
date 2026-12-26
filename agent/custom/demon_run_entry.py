"""Custom Action：魔神柱战每轮入口的连续作战路由。

运行次数 > 1 时，非最终轮战斗胜利后 ``ReturnHome`` 会在
「是否连续进行同一关卡？」弹窗里点「连续出击」并停在下一轮助战选择页，
同时把进程级 ``continuous_ready`` 置位。下一轮 pipeline 的第一节点调用本动作：

- ``continuous_ready`` 未置位 → 返回 True，按默认 next 走 ``魔神柱-归位``（完整流程）；
- ``continuous_ready`` 已置位且当前确实在助战选择页 → 按节点参数
  ``{"quest": "delta" | "gamma"}`` 重新登记对应任务的指定助战与固定打法脚本，
  用 ``override_next`` 跳过归位 / 进本 / 选关，直接进入 ``助战-选择``；同时标记
  本轮为连续作战助战（选完可能直接加载进战斗，连续战斗没有队伍确认页）。

若标记存在但画面不在助战选择页（例如被手动点走 / 加载异常），则不强行继续，
消费掉标记后回退到正常归位流程，保证任务不会卡在未知页面。
"""

from __future__ import annotations

from maa.context import Context
from maa.custom_action import CustomAction

from agent.custom import context
from agent.infra.logging import get_logger

log = get_logger("demon_run_entry")


class DemonRunEntryAction(CustomAction):
    """魔神柱轮次入口：连续作战直接进助战选择，否则走正常归位流程。"""

    def run(self, context_: Context, argv: CustomAction.RunArg):
        """消费连续作战标记并决定本轮从助战选择继续还是从归位重新开始。"""
        import time  # noqa: PLC0415

        try:
            from agent.flow.demon_tasks import resolve_demon_spec  # noqa: PLC0415

            spec = resolve_demon_spec(getattr(argv, "custom_action_param", None))
            if context.stop_requested(context_):
                log.info("检测到停止请求，跳过魔神柱轮次入口")
                return False

            if not context.take_continuous_ready():
                log.info("魔神柱(%s)本轮从正常流程开始（归位 → 进本 → 选关）", spec.quest_label)
                return True

            from agent.custom.select_demon_quest import apply_demon_task_support  # noqa: PLC0415

            screencap, _click = context.controller_adapters(context_)
            library = context.get_templates()
            marker_ok = False
            for _ in range(10):
                if context.stop_requested(context_):
                    log.info("检测到停止请求，取消连续作战入口")
                    return False
                frame = screencap()
                if frame is not None:
                    try:
                        hit = library.match(
                            frame,
                            "助战选择界面标记.png",
                            roi=(980, 0, 320, 75),
                        )
                        if getattr(hit, "matched", False):
                            marker_ok = True
                            break
                    except Exception:  # noqa: BLE001 - 模板异常按未匹配处理
                        pass
                time.sleep(0.4)

            if not marker_ok:
                log.warning(
                    "连续作战标记存在但当前不在助战选择页；回退正常归位流程"
                )
                return True

            # 上一轮 select_support 已消费掉旧的任务级候选，这里按配置重新写入；
            # 若任务级指定助战留空则保持空列表走全局设置。
            context.clear_task_support_candidates()
            context.clear_battle_script()
            apply_demon_task_support(spec.entry)
            context.set_battle_script(spec.battle_script)
            context.set_continuous_support(True)

            node = str(getattr(argv, "node_name", "") or "")
            if node:
                try:
                    ok = bool(context_.override_next(node, ["助战-选择"]))
                except Exception:  # noqa: BLE001 - override 失败回退正常流程
                    log.exception("连续作战 override_next 异常")
                    ok = False
                if ok:
                    log.info(
                        "连续作战：跳过归位/进本/选关，直接进入助战选择"
                        "（已重新登记任务级助战与固定打法脚本）"
                    )
                    return True
                log.warning("连续作战 override_next 失败，回退正常归位流程")
            return True
        except Exception:  # noqa: BLE001 - CustomAction 只认 True/False
            log.exception("魔神柱轮次入口异常")
            return False


__all__ = ["DemonRunEntryAction"]