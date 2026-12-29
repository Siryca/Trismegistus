"""Custom Action：自动战斗（进入战斗画面后触发）。

读取 identify_formation 节点写入的出战从者映射，结合从者技能顺序配置，
驱动 BattleRuntime 跑完整场。识别不到从者的位回退默认（第 1 回合全开）。

pipeline 用法（节点 recognition 识别战斗画面，action 触发本动作）：
    "action": {
      "type": "Custom",
      "param": {
        "custom_action": "auto_battle",
        "custom_action_param": {"max_turns": 40}
      }
    }
"""

from __future__ import annotations

from maa.context import Context
from maa.custom_action import CustomAction

from agent.custom import context
from agent.infra.logging import get_logger

log = get_logger("auto_battle")

_DEFAULT_MAX_TURNS = 40

#: 这些事件每帧都发，写日志只会把有用的内容淹掉。
_NOISY_EVENTS = frozenset({"perception_ms", "phase"})


def _log_event(ev) -> None:
    """把战斗事件写进日志（回合推进 / 具体动作 / 选择对象）。

    没有这条，跑完之后日志里只有一句「自动战斗结束」——
    想复盘「第 2 回合到底点了什么」时完全无从查起（2026-11-14 实机踩到）。
    """
    kind = getattr(ev, "type", "")
    if not kind or kind in _NOISY_EVENTS:
        return
    log.info("战斗 t%s %s=%s", getattr(ev, "turn", ""), kind, getattr(ev, "value", ""))


def smart_team_matches(
    scenario: object,
    servant_map: dict[int, str] | None,
) -> tuple[bool, str]:
    """智能通关方案编队与实机编队识别结果是否一致（不一致时回退通用战斗）。

    智能方案里的技能/宝具槽位是按场景编队写的；若实机出战从者与场景不一致，
    盲按方案点技能可能点错人。要求实机编队识别结果非空，且场景 1~3 号位
    ``servant.id`` 与 ``servant_map`` 对应槽位一致；任一缺失/不一致即返回 False。
    """
    if not servant_map:
        return False, "缺少实机编队识别结果"
    party = getattr(scenario, "party", ()) or ()
    for member in party:
        slot = int(getattr(member, "slot", 0) or 0)
        if slot <= 0 or slot > 3:
            continue
        servant = getattr(member, "servant", None)
        expected = str(getattr(servant, "id", "") or "").strip()
        actual = str(servant_map.get(slot, "") or "").strip()
        if not expected or actual != expected:
            return False, f"{slot} 号位方案={expected or '?'} 实机={actual or '?'}"
    return True, ""


class AutoBattleAction(CustomAction):
    """Custom Action：驱动 BattleRuntime 打完一整场（技能 / 宝具 / 出卡 / 目标选择），并收尾回主界面。"""

    def run(self, context_: Context, argv: CustomAction.RunArg):
        """组装 BattleRuntime（HUD 波次 / 宝具 OCR / 战败探针 / 事件日志 / 收尾），跑完按结果返回成败。"""
        import time  # noqa: PLC0415

        max_turns = _parse_max_turns(argv.custom_action_param)

        try:
            screencap, click = context.controller_adapters(context_)
            library = context.get_templates()
            skill_config = context.get_skill_config()
            servant_map = context.get_servant_map()

            # 任务专用战斗脚本（如魔神柱战固定打法）：选关动作在进战斗前写入，
            # 这里消费一次即清空，避免串用到其它任务。为空则走通用启发式/方案。
            battle_script = context.get_battle_script()
            context.clear_battle_script()
            plan = None
            # 手牌从者归属库：只有需要区分同色指令卡归属的固定打法（魔神柱
            # γ/β 第三回合）才加载并注入 BattleRuntime，其它战斗零开销。
            card_owner_library = None
            # 连续作战 AP 不足时补体力用的果实：按当前专用的魔神柱任务配置取，
            # 没配置/普通任务回落默认黄金果实（build_return_home 内部归一）。
            continue_fruit = None
            if battle_script:
                from agent.battle.demon_pillar_gamma_script import (  # noqa: PLC0415
                    BATTLE_SCRIPT_DEMON_PILLAR_BETA,
                    BATTLE_SCRIPT_DEMON_PILLAR_GAMMA,
                    DemonPillarGammaBattle,
                )
                from agent.battle.demon_pillar_script import (  # noqa: PLC0415
                    BATTLE_SCRIPT_DEMON_PILLAR,
                    DemonPillarBattle,
                )
                from agent.flow.demon_tasks import spec_for_battle_script  # noqa: PLC0415

                spec = spec_for_battle_script(battle_script)
                if spec is not None:
                    try:
                        from agent.flow.demon_pillar_config import (  # noqa: PLC0415
                            DemonPillarConfigStore,
                        )

                        continue_fruit = DemonPillarConfigStore(
                            entry=spec.entry
                        ).load().fruit
                    except Exception:  # noqa: BLE001 - 读取失败回落默认黄金果实
                        continue_fruit = None

                if battle_script == BATTLE_SCRIPT_DEMON_PILLAR:
                    plan = DemonPillarBattle()
                    log.info("本场启用魔神柱战固定打法脚本（马亚尔δ · 两回合流程）")
                elif battle_script == BATTLE_SCRIPT_DEMON_PILLAR_GAMMA:
                    plan = DemonPillarGammaBattle()
                    card_owner_library = context.get_command_card_library()
                    log.info("本场启用魔神柱战固定打法脚本（旋涡γ · 三回合流程）")
                elif battle_script == BATTLE_SCRIPT_DEMON_PILLAR_BETA:
                    # 阔边帽β 沿用旋涡 γ 的整套三回合打法（队伍/技能链/配卡相同），
                    # 仅任务入口、选关目标与配置文件独立。
                    plan = DemonPillarGammaBattle()
                    card_owner_library = context.get_command_card_library()
                    log.info("本场启用魔神柱战固定打法脚本（阔边帽β · 沿用旋涡γ三回合流程）")
                elif battle_script == "smart_plan":
                    from agent.smart.config import SmartBattleSelectionStore  # noqa: PLC0415
                    from agent.smart.live import SmartAdaptiveBattle  # noqa: PLC0415

                    selection = SmartBattleSelectionStore().load()
                    if selection is None:
                        log.warning(
                            "smart_plan 战斗脚本未找到已保存的智能方案"
                            "（config/smart_plan_selected.json），回退通用自动战斗"
                        )
                    else:
                        scenario, strategy, title = selection
                        team_ok, team_reason = smart_team_matches(scenario, servant_map)
                        if not team_ok:
                            log.warning(
                                "智能通关方案编队与实机出战从者不一致（%s），回退通用自动战斗",
                                team_reason,
                            )
                        else:
                            plan = SmartAdaptiveBattle(scenario, strategy)
                            # 实机手牌映射需要 owner_sid：仅按本场景编队从者构建 SIFT 归属库。
                            try:
                                from agent.infra.paths import paths as get_paths  # noqa: PLC0415
                                from agent.vision.command_card import CommandCardLibrary  # noqa: PLC0415

                                ids = sorted({str(m.servant.id) for m in scenario.party})
                                card_owner_library = CommandCardLibrary(
                                    get_paths().resource / "base" / "image",
                                    candidate_ids=ids,
                                )
                            except Exception:  # noqa: BLE001 - 归属库失败时走通用启发式兜底
                                card_owner_library = None
                            log.info(
                                "本场启用智能通关实机脚本（策略=%s，方案=%s）",
                                strategy.value,
                                title or "未命名",
                            )
                else:
                    log.warning("未知的专用战斗脚本 %r，回退通用自动战斗", battle_script)

            from agent.battle.defeat import looks_like_defeat  # noqa: PLC0415
            from agent.battle.hud import read_hud  # noqa: PLC0415
            from agent.battle.runtime import BattleResult, BattleRuntime  # noqa: PLC0415
            from agent.flow.return_home import build_return_home  # noqa: PLC0415
            from agent.vision.ocr import MaaFWOcr  # noqa: PLC0415

            # 波次感知：每帧读右上角 HUD（战斗场次 / 敌方单位还剩 N 名）。
            # 读不到返回 None → 波次停在当前值（fail-closed，不猜）。
            ocr = MaaFWOcr(context_)

            runtime = BattleRuntime(
                screencap,
                click,
                library,
                max_turns=max_turns,
                plan=plan,
                stop_probe=lambda: context.stop_requested(context_),
                sleep=time.sleep,
                servant_map=servant_map,
                skill_config=skill_config,
                # 必须把帧传进去：MaaFWOcr 不接受 image=None（否则 HUD 恒空）
                wave_probe=lambda frame: read_hud(ocr, frame),
                # 宝具槽百分比用 OCR 读（模板只认「正好 100%」，
                # 过充的 105%/130% 会被判成没满，宝具就白跳过了）
                np_ocr=ocr,
                # 战败兜底：模板未标定，读中央「战斗不能」标题。
                # 命中即返回 LOSE，不再等 120 步卡死保护。
                defeat_probe=lambda frame: looks_like_defeat(ocr, frame),
                # 把回合推进 / 每步动作 / 选择对象写进日志，方便复盘
                event_sink=_log_event,
                # 收尾：战斗结束后把界面送回主界面，让这次运行的起点和终点一致
                # （见 agent/flow/return_home.py 与 ADR-014）。
                # 运行次数 > 1 的魔神柱战非最终轮：continue_battles=True 时在
                # 连续出击弹窗点「连续出击」并停在下一轮助战选择页，同时回调
                # 置位进程级 continuous_ready；AP 不足时点连续出击进入行动力
                # 回复页，按本任务配置的果实补体力后直接进入助战选择页。
                return_home=build_return_home(
                    screencap,
                    click,
                    library,
                    sleep=time.sleep,
                    ocr=ocr,
                    continue_battles=context.continuous_next_available(),
                    continue_ap_cost=40,
                    on_continue=lambda: context.set_continuous_ready(True),
                    stop_probe=lambda: context.stop_requested(context_),
                    continue_fruit=continue_fruit,
                    swipe=context.swipe_adapter(context_),
                ),
                # 第三回合出卡区分 1 号位奥尔加玛丽 / 所罗门指令卡归属。
                card_owner_library=card_owner_library,
                # 注意：这里**不要**注入画面静止等待（2026-11-10 实测否决）。
                # 战斗画面背景一直在动，整帧相似度只有 0.9957~0.9972，永远达不到
                # 「静止」阈值 → 每次点击都会等满 3s 超时，反而更慢。
                # 连点吞的正解是「一次只做一个动作 + 下一帧验证」，见 decider。
            )
            outcome = runtime.run()
            log.info("自动战斗结束: %s（出战 %s）", outcome.describe(), servant_map or "未识别")
            if outcome.result is BattleResult.ABORTED:
                log.warning("自动战斗被用户停止，按失败返回（不继续执行收尾节点）")
            return is_success_result(outcome.result)
        except Exception:  # noqa: BLE001
            log.exception("自动战斗异常")
            return False


def is_success_result(result) -> bool:
    """只有「打赢」或「进入结算」算成功。

    2026-12-12 审查修正：之前把 `ABORTED` 也算成功，用户点「停止」后
    任务结果会显示成功，并且 pipeline 继续跑收尾，语义完全反了。
    战败 / 超时 / 用户停止都必须返回失败，让上层任务停在原地。
    """
    from agent.battle.runtime import BattleResult  # noqa: PLC0415

    return result in (BattleResult.WIN, BattleResult.RESULT)


def _parse_max_turns(param) -> int:
    """从 custom_action_param 解析 max_turns，解析失败用默认值。

    ⚠ 参数在 pipeline 里必须写成 **JSON 对象**；写成字符串会被框架双重编码，
    这里靠 `parse_param` 兼容（见 agent/custom/params.py）。
    """
    from agent.custom.params import parse_param  # noqa: PLC0415

    try:
        return int(parse_param(param).get("max_turns", _DEFAULT_MAX_TURNS))
    except (ValueError, TypeError):
        return _DEFAULT_MAX_TURNS
