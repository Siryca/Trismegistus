"""终章 2.0 新结算画面的 OCR 识别辅助。

背景
----
旧版结算前两段用 ``battle/scene_result.png``（「战斗结果」艺术字）识别；2026-12-24
实机录制终章 2.0「魔神柱战」时发现结算 UI 改版了：

1. 第一段标题变成横贯画面中央的「战斗结束」四个白/青发光艺术字（没有可复用的
   固定模板——背后是从者立绘，逐场变化），PP-OCR 能分别抓到「战」「束」两个
   高置信度文字块（0.98 / 0.88），但整段 ``only_rec`` 读不出来。
2. 第二段是「与从者的牵绊」面板，PP-OCR 整段识别 1.0。
3. 第三段是「获得经验值」面板（御主经验 / 魔术礼装经验），PP-OCR 整段识别 1.0。
4. 第四段「获得的战利品」仍由原有 ``battle/btn_next_zh.png`` 定位「下一步」。
5. 战后触发从者牵绊升级时会插入「牵绊等级提升」全屏页（大标题「牵绊等级提升」+
   底部「请点击游戏界面」，背景是战斗场 HUD），不处理会卡在 unknown/other。

这些画面若不识别，:class:`agent.battle.runtime.BattleRuntime` 会把结算页当成
``other`` 直到卡死保护超时；收尾器也会停在牵绊/经验面板不动。因此这里用 OCR
（小 ROI + 位置约束）做识别，供战斗感知和收尾状态机共用。

所有函数对 ``ocr is None`` 或 OCR 异常都安全返回 False / 空列表（fail-closed）。
"""

from __future__ import annotations

from typing import Any

#: 新结算第一段「战斗结束」标题所在横向区域（1280×720）。
#: 实测 OCR 文字块：「战」约 (143,292,124,132)、「束」约 (982,290,124,140)。
RESULT_TITLE_ROI = (100, 260, 1080, 220)
#: 「与从者的牵绊」面板标题 ROI（实测 OCR 框 [73,164,229,44]，置信度 1.0）。
BOND_ROI = (60, 150, 320, 80)
#: 「获得经验值」面板标题 ROI（实测 OCR 框 [648,184,183,39]，置信度 1.0）。
EXP_ROI = (620, 170, 300, 80)
#: 「牵绊等级提升」全屏页（战后从者牵绊升级时出现，需点击游戏界面跳过）。
#: 2026-12-26 实机截图（1280×720）实测 OCR：标题「牵绊等级提升」框
#: [488,76,754,159]；底部提示「请点击游戏界面」被 OCR 读成「清点击游戏界面」
#: [500,624,274,45]。标题横贯右上、正文「与从者的牵绊加深了」在中右，
#: 与旧结算的「与从者的牵绊」左侧面板（BOND_ROI）位置不同，必须单独识别。
BOND_LEVELUP_TITLE_ROI = (400, 60, 850, 220)
BOND_LEVELUP_PROMPT_ROI = (420, 580, 440, 120)


def _items(ocr: Any, frame: Any, roi: tuple[int, int, int, int]) -> list[tuple[str, tuple[int, int, int, int]]]:
    """把 ``MaaFWOcr`` / ``StaticOcr`` / 绑定帧的 OCR 统一成 ``items(roi)`` 调用。

    任何异常（未绑帧、OCR 模型异常、测试假对象没有 items）都视为「没读到」，
    不向上抛出——识别失败只影响对应画面是否命中，不该中断战斗或收尾循环。
    """
    if ocr is None:
        return []
    try:
        binder = getattr(ocr, "with_frame", None)
        bound = binder(frame) if callable(binder) else ocr
        fn = getattr(bound, "items", None)
        if callable(fn):
            items = fn(roi) or []
        elif callable(bound):
            # 也支持离线测试常用的 ``ocr(frame, roi) -> items`` 绑定闭包。
            items = bound(frame, roi) or []
        else:
            return []
    except Exception:  # noqa: BLE001 - 识别失败按未命中处理
        return []
    out: list[tuple[str, tuple[int, int, int, int]]] = []
    for item in items:
        try:
            text, box = item
        except (TypeError, ValueError):
            continue
        if not text:
            continue
        out.append((str(text), tuple(int(v) for v in box)))  # type: ignore[arg-type]
    return out


def _norm(text: str) -> str:
    """去掉空白，便于做包含判断。"""
    return "".join(str(text).split())


def has_battle_end_title(ocr: Any, frame: Any) -> bool:
    """是否是 2.0 新结算第一段「战斗结束」标题画面。

    兼容两种 OCR 结果：
    - 某一块直接读出「战斗结束」；
    - 分块读出左边的「战」和右边的「束」（实机就是这种），用 x 位置约束
      防止战斗中普通文本（如技能名里的「战」）误命中。
    """
    items = _items(ocr, frame, RESULT_TITLE_ROI)
    if not items:
        return False
    left = False
    right = False
    for text, box in items:
        t = _norm(text)
        if "战斗结束" in t:
            return True
        if len(box) != 4:
            continue
        x, y, w, h = box
        cx = x + w / 2
        cy = y + h / 2
        if not (260 <= cy <= 500):
            continue
        if "战" in t and cx < 450:
            left = True
        if ("束" in t or "结束" in t) and cx > 800:
            right = True
    return left and right


def has_bond_panel(ocr: Any, frame: Any) -> bool:
    """是否是「与从者的牵绊」结算面板。"""
    for text, _box in _items(ocr, frame, BOND_ROI):
        if "牵绊" in _norm(text):
            return True
    return False


def has_exp_panel(ocr: Any, frame: Any) -> bool:
    """是否是「获得经验值」结算面板（御主经验 / 魔术礼装经验）。"""
    for text, _box in _items(ocr, frame, EXP_ROI):
        t = _norm(text)
        if "获得经验值" in t or ("经验值" in t and ("获得" in t or "御主" in t or "礼装" in t)):
            return True
    return False


#: 牵绊等级提升页的默认安全点击点（底部中央「请点击游戏界面」一带）。
#: 不要点画面中央 (640,400)：当本次升级恰好奖励牵绊礼装时，页面中央是礼装
#: 卡面，点中央会打开「概念礼装详情页」并卡死（2026-12-26 07:30 实机）。
BOND_LEVELUP_SAFE_TAP = (640, 648)


def _is_bond_levelup_title_text(text: str) -> bool:
    """标题 OCR 容错：实测会把「绊」读成「继/絆」（如「牵继等级提升」）。"""
    t = _norm(text)
    if "牵绊等级提升" in t or "絆等級提升" in t:
        return True
    if "等级提升" in t and ("牵" in t or "绊" in t or "絆" in t or "继" in t):
        return True
    return False


def _is_bond_levelup_prompt_text(text: str) -> bool:
    """底部提示 OCR 容错：请→清、界面→思面 都出现过，只认「点击游戏」核心词。"""
    t = _norm(text)
    if "点击游戏" in t:
        return True
    return "点击" in t and ("界面" in t or "思面" in t or "画面" in t)


def bond_levelup_tap_point(ocr: Any, frame: Any) -> tuple[int, int] | None:
    """若是「牵绊等级提升」全屏页，返回安全的点击坐标；否则返回 None。

    优先点底部提示文字「请点击游戏界面」的 OCR 框中心；只认出标题、没读出
    提示时退到底部固定点 `BOND_LEVELUP_SAFE_TAP`。绝不返回画面中央，避免
    点到奖励牵绊礼装的卡面打开详情页。
    """
    for text, box in _items(ocr, frame, BOND_LEVELUP_PROMPT_ROI):
        if _is_bond_levelup_prompt_text(text) and len(box) == 4:
            x, y, w, h = box
            return (int(x + w / 2), int(y + h / 2))
    for text, _box in _items(ocr, frame, BOND_LEVELUP_TITLE_ROI):
        if _is_bond_levelup_title_text(text):
            return BOND_LEVELUP_SAFE_TAP
    return None


def has_bond_levelup(ocr: Any, frame: Any) -> bool:
    """是否是战后「牵绊等级提升」全屏页（点击底部提示一带跳过）。"""
    return bond_levelup_tap_point(ocr, frame) is not None


#: 「概念礼装详情页」识别 ROI（1280×720）。
#: 满羁绊解锁专属概念礼装后，结算流程可能插入这个可选页面；页面特征为
#: 顶部横排页签「能力 / 详细信息」+ 下半区「持有技能」+ 左上角「关闭」按钮。
#: 2026-12-26 20:41 实机截图（应用预览缩放到 1280×720）实测 OCR：
#: 「能力」(561,105,73,36)、「详细信息」(734,104,108,37)、「持有技能」(525,444,83,24)，
#: 左上角按钮文字被读成「美间」(52,19,44,23)（低清预览误读，仍可定位点击）。
CE_DETAIL_TAB_ROI = (480, 70, 460, 110)
CE_DETAIL_SKILL_ROI = (480, 400, 760, 180)
CE_DETAIL_CLOSE_ROI = (0, 0, 180, 85)
#: 页面已确认但左上角「关闭」文字完全没读出来时的安全兜底点击点
#: （左上角菱形关闭按钮中心，不是页面中央，不会点开礼装卡面）。
CE_DETAIL_CLOSE_SAFE_POINT = (70, 30)


def _is_concept_essence_close_text(text: str) -> bool:
    """左上角关闭按钮文字 OCR 容错（正常读出「关闭」，也认繁体和常见误读）。"""
    t = _norm(text)
    if not t:
        return False
    return any(k in t for k in ("关闭", "关团", "关闸", "关", "閉"))


def concept_essence_close_point(ocr: Any, frame: Any) -> tuple[int, int] | None:
    """若是「概念礼装详情页」，返回左上角「关闭」按钮的点击坐标；否则 None。

    该页是满羁绊解锁专属概念礼装时可能出现的**可选页面**（不是每次结算都有）：
    识别不到直接返回 None，让收尾状态机按正常流程继续（不等待、不阻塞）。
    识别依据用页面固定结构（「能力」+「详细信息」页签 + 「持有技能」标签），
    不依赖礼装名称/技能描述这些会随从者变化的文字。

    点击位置优先取左上角 OCR 框中心；OCR 把「关闭」读歪（例如低清预览的
    「美间」）时取左上角 ROI 里最靠左上的文字框中心；完全读不到文字时退回
    静态安全点 `CE_DETAIL_CLOSE_SAFE_POINT`。不点画面中央，避免点开礼装卡面。
    """
    if ocr is None:
        return None
    tab_texts = [_norm(text) for text, _box in _items(ocr, frame, CE_DETAIL_TAB_ROI)]
    has_ability_tab = any("能力" in t or "能カ" in t for t in tab_texts)
    has_detail_tab = any("详细" in t for t in tab_texts)
    if not (has_ability_tab and has_detail_tab):
        return None
    skill_texts = [_norm(text) for text, _box in _items(ocr, frame, CE_DETAIL_SKILL_ROI)]
    has_skill_label = any(
        "持有技能" in t or ("持有" in t and "技能" in t) or "有技能" in t
        for t in skill_texts
    )
    if not has_skill_label:
        return None

    close_items = _items(ocr, frame, CE_DETAIL_CLOSE_ROI)
    for text, box in close_items:
        if len(box) == 4 and _is_concept_essence_close_text(text):
            x, y, w, h = box
            return (int(x + w / 2), int(y + h / 2))
    candidates: list[tuple[int, int]] = []
    for _text, box in close_items:
        if len(box) != 4:
            continue
        x, y, w, h = box
        cx, cy = x + w / 2, y + h / 2
        if 15 <= cx <= 140 and 5 <= cy <= 75 and 8 <= w <= 130 and 8 <= h <= 65:
            candidates.append((int(cx), int(cy)))
    if candidates:
        # 左上角按钮区可能同时读进小图标噪声；取最靠左上的文字框。
        return min(candidates, key=lambda p: (p[1], p[0]))
    return CE_DETAIL_CLOSE_SAFE_POINT


def is_new_result_stage(ocr: Any, frame: Any) -> bool:
    """是否处于 2.0 新结算推进画面（战斗结束 / 牵绊 / 经验值 / 牵绊等级提升）。

    战斗感知用它判 RESULT；收尾器会先用 `bond_levelup_tap_point` 单独处理
    牵绊等级提升页（点底部安全区），其余前 3 段仍点画面中央推进。
    """
    return (
        has_battle_end_title(ocr, frame)
        or has_bond_panel(ocr, frame)
        or has_exp_panel(ocr, frame)
        or has_bond_levelup(ocr, frame)
    )


__all__ = [
    "BOND_LEVELUP_PROMPT_ROI",
    "BOND_LEVELUP_SAFE_TAP",
    "BOND_LEVELUP_TITLE_ROI",
    "BOND_ROI",
    "CE_DETAIL_CLOSE_ROI",
    "CE_DETAIL_CLOSE_SAFE_POINT",
    "CE_DETAIL_SKILL_ROI",
    "CE_DETAIL_TAB_ROI",
    "EXP_ROI",
    "RESULT_TITLE_ROI",
    "bond_levelup_tap_point",
    "concept_essence_close_point",
    "has_battle_end_title",
    "has_bond_levelup",
    "has_bond_panel",
    "has_exp_panel",
    "is_new_result_stage",
]