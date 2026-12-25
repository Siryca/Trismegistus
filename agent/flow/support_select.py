"""助战选择：按「从者 + 宝具」等条件，从助战列表里挑一条并确认。

**术语先说清（用户纠正过一次）**

FGO 里有两个容易混的东西：

| | 英文/数据名 | 说明 | 助战条目上显示吗 |
| --- | --- | --- | --- |
| **宝具** | Treasure Device / TD | 每个从者自带的宝具，通关掉落物，决定助战从者的输出 | ✅ **文字**（「宝具 ★ XXX 等级5」那一行） |
| **礼装** | Craft Essence / CE | 御主装备，装备在从者身上 | ⚠️ **只有图片**（左侧卡片底部的横条缩略图，没有文字） |

所以助战页能**按文字**识别的「装备」**只有宝具**。「永世隔绝的理想乡 等级5」
是**梅林的宝具名**，不是礼装。按普通礼装筛选曾被认为在助战页做不到；2026-12-17
用户提供的截图证实：条目左侧卡片（从者头像下方）确实有一条礼装缩略图（例：
04_support_1280.png 条目1 在 y≈322..371、条目2 在 y≈522..571，宽约 155、高约 49，
相对「从者」标签行恒为 +25px）。但它**不是**编队页用的 `EquipFaces`(150×68) 素材：
用 `CraftEssenceLibrary`（EquipFace 向量库）实测，条目1/2 在多种裁剪下最高只有
0.65~0.69 分且互相矛盾（同一条目不同裁剪给出「那日的天空 / 瓦尔基里的婚礼 /
友人的信函」等不同结果，目视核对都是误判）。因此：

- `identify_support_ce()` 仍接在这个几何上，但门槛提到 `SUPPORT_CE_MIN_SCORE`
  （0.80）——宁可认不出（fail-closed）也不返回错误图鉴号；
- 认不出时条目的 `ce_ids` 为空：带 `ce` 条件的候选**不命中**它，
  `SupportConfig.candidate_dicts` 会自动降级到「去掉礼装条件」的同一条候选
  （指定从者 + 好友名），所以任务不会卡死；
- 将来换成正确的素材索引（或通过详情弹窗 OCR 读礼装名），只要把门槛调回
  编队页那套即可，接口不用改。

词表因此拆成两份：`treasure_names_cn.json`（宝具 694 条，助战页用）与
`ce_names_cn.json`（普通礼装 2709 条，编队页与助战设置用）。

**为什么不做「识别好友名」（用户方案 A）**

实测后选了「只识别从者和礼装」（用户方案 B），理由：

| | 方案 A（好友名 → 职阶 → 滚动查找） | 方案 B（从者 + 礼装） |
| --- | --- | --- |
| 好友名 | **开放词表**（玩家任意输入，还带 ✦ 花体装饰） | 不需要 |
| 识别方式 | 只能 OCR，装饰字误读率高 | 封闭词表（从者 367 / CE 3403），可模糊匹配纠正 |
| 好友不刷新 | **直接失效**（列表里根本没这个人） | **不受影响** |
| 滚动查找 | 要逐屏 OCR 对比好友名 | 顶部有职阶筛选按钮，可先筛再找 |

实测佐证（2026-11-10）：
- 从者名定点 OCR：「伊什塔尔」→ `伊什塔尔`，**100% 准确**，7ms；
- 礼装名定点 OCR：「山脉震撼明星之薪 等级5」→ `山脉震撼明星之薪等级5▲`
  —— 尾部多一个噪声字符，**封闭词表能纠正**。

> 顺带一个反转：那一帧里我目测把官方名「山脉**震撼**明星之薪」读成了「震怒」，
> 而 OCR 读对了。**目测不可靠，OCR 才准**。

**行定位：「从者」标签模板**

FGO 的 OCR 对大 ROI 无效（整块 900×540 → 21 段 `巨`，score 0.157），
所以必须定点 OCR，而定点就要知道每行在哪。解法是匹配每条都有的**「从者」标签**：

| 模板 | 判别力 |
| --- | --- |
| `support/label_servant.png`（白字「从者」） | **1.000**（助战页）vs ≤0.438（其它页） |

命中点直接给出该条目的从者行 y，实测两帧都精确：

```
nav_end.png  → 标签行 y = [285, 496]   （客将梅林 / 好友伊什塔尔）
sup_now.png  → 标签行 y = [285, 483]   （客将梅林 / 好友阿尔托莉雅）
```

**候选链（用户明确要求的兜底）**

关卡限制只能用客将从者时用客将从者，不能因为找不到指定好友的指定从者就卡住。
所以候选是**有序链**，逐级放宽，每级都可独立验收：

```
L1  从者 + 礼装 都匹配       （最严）
L2  从者匹配，礼装不限
L3  职阶 + 最低等级           （职阶相性够用就行）
L4  客将从者（同样按 L1~L3 规则）
L5  任意第一条                （绝不卡死）
```

**fail-closed**

- 认不出的画面不点；
- OCR 读不出名字的条目**不参与名字匹配**（宁可少选，不能选错）；
- 模糊匹配有歧义（多个词条编辑距离相同）时**判为不匹配**，不猜。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Callable, Iterable, Sequence

from agent.vision.matcher import TemplateLibrary

# ---- 布局常量（全部实测，2026-11-10）----

#: 「从者」标签模板（白字蓝底，每条助战都有；旧布局用）
TPL_LABEL_SERVANT = "support/label_servant.png"
#: 旧布局在列表区里找「从者」标签的 ROI（x, y, w, h）
ROI_LABEL_SERVANT = (230, 175, 140, 545)
#: 新布局（2026-12-25 实机）的「从者」标签从 x≈250 右移到 x≈397，且字体/底板
#: 变了，旧模板只有 0.315 分、匹配不到。模板找不到时退回用 OCR 在列表区域里
#: 找文本「从者」的 y 作为行定位；ROI 同时覆盖旧/新布局的标签与名字区域。
ROI_LABEL_OCR = (180, 150, 560, 566)
#: 标签命中阈值（实测 1.000 vs ≤0.438）
_LABEL_MIN_SCORE = 0.80

#: 从者行 OCR ROI：(x, dy, w, h)，x 绝对、dy 相对「从者」标签顶边。
#:
#: **为什么读整行（含标签）而不是只读名字**：实测只取名字区（x=332 起）会引入
#: 噪声——「永世隔绝的理想乡等级5**福**」；而整行读（x=200 起，含「宝具」标签）
#: 得到的是干净的「宝具永世隔绝的理想乡等级5」。
#:
#: 好处是**不依赖精确的 x 坐标**，只依赖行 y（由「从者」标签模板给出）。
OFFSET_SERVANT_NAME = (200, -3, 560, 26)
#: 好友（玩家）名的**搜索带**（相对「从者」标签行）：只用来限定范围，不是精确位置。
#:
#: ⚠ **不能用固定偏移**（2026-11-14 实机教训）：两条好友条目的
#: 「玩家名 → 从者标签」距离实测分别是 **-141 与 -73**，差 68px；
#: 固定 dy=-90 会读到上一条的「宝具」行，把好友名认成 `c` / `ca_`。
#: 正确做法是让 OCR 自己做文本检测（`ocr.items`），取**离标签最近**的那段。
PLAYER_BAND = (195, -160, 500, 135)
#: 「等级 N / 最后登录」所在的右上角带（相对「从者」标签行）。
#: **有这两样的是好友条目，客将条目没有**——这是区分客将的可靠判据。
LEVEL_BAND = (600, -170, 280, 140)
#: 好友名与「从者」标签的允许距离（像素）。太近是标签自身，太远是上一条的内容。
PLAYER_DIST_MIN, PLAYER_DIST_MAX = 30, 130
#: 页面上这些是固定标签，不是玩家名。
_PLAYER_STOPWORDS = (
    "从者", "宝具", "等级", "最后登录", "最后", "登录", "持有技能", "友情点",
    "分值", "职阶", "推荐", "概念礼装",
)
# ⚠ 曾经用固定偏移 `OFFSET_PLAYER_LEVEL = (600, -90, 180, 30)` 读「等级 N」，
# 但条目高度会浮动，偏移不准。现在改用 `has_friend_marks()` 在 LEVEL_BAND 里
# 做文本检测，不再依赖固定偏移。
#: 宝具行 OCR ROI：比从者行低 37px（实测标签顶 483 → 宝具行 520）
OFFSET_TREASURE_NAME = (200, 37, 560, 26)

#: 行首的固定标签（OCR 读到后剥掉）
LABEL_SERVANT = "从者"
LABEL_TREASURE = "宝具"

#: 从者名文字的亮度阈值（灰白字带深色描边，纯白会漏笔画）
_NAME_TEXT_LUMA = 180

#: 「助战确认人」按钮：相对条目标签行的偏移 (x, y, w, h)
OFFSET_CONFIRM_BTN = (1115, -192, 100, 64)

#: 左侧卡片底部的礼装缩略条，相对「从者」标签行：(x, dy, w, h)。
#: 2026-12-17 实测 04_support_1280.png：条目1 label_y=297 → 条 y≈322..371，
#: 条目2 label_y=497 → 条 y≈522..571，x≈52..207，两条都是 dy=+25。
OFFSET_SERVANT_CE = (52, 25, 155, 49)
#: 助战页礼装条采信门槛。现有 EquipFace 向量库在助战页是不同素材（实测最高
#: 0.69 且目视都是误判），所以门槛卡在 0.80：认不出就走降级候选，不认错。
SUPPORT_CE_MIN_SCORE = 0.80
SUPPORT_CE_MIN_MARGIN = 0.06

# ---- 助战页顶部「职阶筛选」按钮（2026-12-19 实测 1280×720，三张真实夹具帧）
#
# 顶部筛选栏从左到右依次是：全部(旋转徽记) 剑 弓 枪 骑 术 杀 狂 额外职阶(四格)
# 混合(「合」)；每个按钮是约 60×60 的菱形，中心 y=128、首枚中心 x=92、
# 相邻间距约 67.5px（01/03_list 选中狂阶=第 7 枚、02_list 选中弓阶=第 2 枚，
# 蓝框位置与下列坐标逐一对上；表里的键是英文职阶名，与 ServantIndex 对齐）。
CLASS_FILTER_Y = 128
CLASS_FILTER_CENTERS: dict[str, tuple[int, int]] = {
    "Saber": (160, CLASS_FILTER_Y),
    "Archer": (228, CLASS_FILTER_Y),
    "Lancer": (295, CLASS_FILTER_Y),
    "Rider": (362, CLASS_FILTER_Y),
    "Caster": (430, CLASS_FILTER_Y),
    "Assassin": (498, CLASS_FILTER_Y),
    "Berserker": (565, CLASS_FILTER_Y),
}
#: 额外职阶（盾 / 裁 / 仇 / 丑 / 月 / 降 / 伪 / 兽）统一用顶部「EXTRA」四格按钮筛选。
CLASS_FILTER_EXTRA_POINT = (633, CLASS_FILTER_Y)
CLASS_FILTER_EXTRA_CLASSES: frozenset[str] = frozenset(
    {
        "Shielder",
        "Ruler",
        "Avenger",
        "AlterEgo",
        "MoonCancer",
        "Foreigner",
        "Pretender",
        "Beast",
    }
)
#: 助战页顶栏「列表更新」按钮中心（1280×720；与职阶筛选同一排右侧的蓝色按钮，
#: 01/02/03_list 三张真实帧实测按钮框 (891, 101, 78, 58)，中心 (930, 130)）。
#: 整列找不到指定助战时点它刷新助战列表（好友刚换助战/列表缓存未刷新时重找）。
SUPPORT_REFRESH_POINT = (930, 130)
#: 点「列表更新」后弹出的确认框里的「是」按钮中心（2026-12-19 实机帧
#: `06_refresh_confirm.png`：弹窗「将更新「助战选择」界面的成员列表。是否确认执行？」
#: 下方右侧白色按钮，按钮框约 (710, 531, 254, 64)，中心取 (838, 565)）。
SUPPORT_REFRESH_CONFIRM_POINT = (838, 565)
#: 刷新确认弹窗标题「列表更新」的 OCR ROI（只用来确认弹窗确实出现，避免盲点「是」）。
SUPPORT_REFRESH_DIALOG_ROI = (540, 105, 220, 65)


# ---------------------------------------------------------------- 文本处理

#: 归一化时去掉的标点/连接符。**连字符也要去掉**：从者词表里 U-奥尔加玛丽
#: 的全角写法 `Ｕ－奥尔加玛丽` 经 NFKC 后是 `U-奥尔加玛丽`，而实机 OCR 把
#: `-` 读成汉字 `一`（`U一奥尔加玛丽`）；双方都去掉连字符后只差一个字，
#: 再走编辑距离（≤1）就能纠正回词表条目，ID 才拿得到（2026-12-25 实机踩到：
#: ID 为空导致任务级指定从者 `servant_ids=['4000100']` 匹配不上）。
_PUNCT = re.compile(r"[\s·、，,。:：;；!！?？()（）\[\]【】\"'`*+_~\-－‐‑‒–—―]+")
_LEVEL_TAIL = re.compile(r"等级\s*\d+\s*$")
#: OCR 常把结尾的 ▲ / 装饰符读成这些字
_TRAILING_NOISE = re.compile(r"[人八入儿力口日田中rR]+$")
#: 前缀匹配要求的最小词表名长度（两字名会误吃掉别的名字）
_MIN_PREFIX_LEN = 4


def normalize_name(text: str) -> str:
    """把 OCR 文本规范成可比较的形式。

    做三件事：
    1. 去标点与空白（「阿尔托莉雅·卡斯特」→「阿尔托莉雅卡斯特」）；
    2. 去尾部的「等级N」（礼装名后面跟着等级）；
    3. 去常见的尾部噪声字符（OCR 常把 ▲ 读成「人」）。

    ⚠ **只对 OCR 文本用**，不要对词表名用——礼装名本身可能真的以「人」「日」结尾，
    剥掉就永远匹配不上。词表侧只去标点空白。
    """
    s = _clean_key(text)
    # 顺序要紧：先剥尾部噪声，再剥「等级N」。反过来做的话，
    # 「山脉震撼明星之薪等级5▲」会停在「等级5」。
    for _ in range(2):
        s = _TRAILING_NOISE.sub("", s)
        s = _LEVEL_TAIL.sub("", s)
    return s.strip()


def _clean_key(text: str) -> str:
    """做 NFKC + 去标点/空白，得到用于对齐的紧凑字符串。

    NFKC 统一全角/半角（`Ｕ－` → `U-`），再剥掉连字符等标点；词表键、
    OCR 文本都必须先过这一步，否则全角符号会让精确/编辑距离匹配都失配。
    """
    return _PUNCT.sub("", unicodedata.normalize("NFKC", text or "")).strip()


def edit_distance(a: str, b: str, *, cap: int = 3) -> int:
    """编辑距离，超过 cap 就返回 cap+1（表示「太远，不考虑」）。

    自己实现是为了**提前剪枝**：CE 词表 3403 条，全量 DP 太慢，
    而超阈值的一律不要，提前返回即可。
    """
    if a == b:
        return 0
    if abs(len(a) - len(b)) > cap:
        return cap + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        best = i
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            val = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            cur.append(val)
            best = min(best, val)
        if best > cap:
            return cap + 1
        prev = cur
    return prev[-1]


_PLAYER_NOISE = re.compile(r"[^\w]+", re.UNICODE)


def clean_player_name(text: str) -> str:
    """去掉好友名上的装饰符号与空白。

    OCR 读出来常带 emoji 和花括号，实测形如 `🌙炒肉师傅看见了光明✨`。
    玩家名允许自由输入，所以只保留文字/数字，其余一律剥掉——
    但**不做同音/错字纠正**：好友名是开放词表，纠错反而会认错人。
    """
    return _PLAYER_NOISE.sub("", unicodedata.normalize("NFKC", text or ""))


def player_match(entry_name: str, wanted: str) -> bool:
    """好友名匹配：忽略符号空白的**子串**判断。

    为什么不用 `name_match`（编辑距离）：好友名是用户自由输入的开放词表，
    差一个字就是另一个人，编辑距离会把「伊兰迪斯」和「伊兰迪丝」混为一谈。
    子串足够精确，又能容忍 OCR 带上装饰符号与少量前后缀。
    """
    a = clean_player_name(entry_name)
    b = clean_player_name(wanted)
    if not a or not b:
        return False
    return b in a


def name_match(ocr_text: str, want: str, *, max_distance: int = 1) -> bool:
    """两段文本是否指同一个东西。

    精确相等 → 是；否则编辑距离 ≤ max_distance → 是；再否则 → 否。
    """
    a = normalize_name(ocr_text)
    b = normalize_name(want)
    if not a or not b:
        return False
    if a == b:
        return True
    return edit_distance(a, b, cap=max_distance) <= max_distance


class NameVocabulary:
    """封闭词表：中文名 → 规范 ID 集合。

    **同名多 ID 是常态，不是错误**

    「伊什塔尔」同时对应 202000（英灵）和 402600（泳装）。FGO 的助战条目**只显示名字**，
    UI 上无法区分版本。所以：

    - 词表按 ``{id: 中文名}`` 原样登记，**不做 {名: id} 的反转**——
      反转会让重名互相覆盖（实测 439 条塌成 367 条，歧义信息全丢）；
    - 一个名字解析出**一组候选 ID**，配置里指定其中任一个都算命中；
    - 真要区分版本需要辅助判据（立绘），那是可选的加强项。

    **噪声只在 OCR 文本上去，词表名保持原样**（见 `normalize_name` 的警告）。
    """

    def __init__(self, mapping: dict[str, str]) -> None:
        """``mapping`` 是 ``{id: 中文名}``。"""
        self._by_name: dict[str, tuple[str, ...]] = {}
        for ident, name in mapping.items():
            key = _clean_key(name)
            if not key:
                continue
            self._by_name[key] = self._by_name.get(key, ()) + (str(ident),)
        self._names = list(self._by_name)

    def __len__(self) -> int:
        return len(self._names)

    @property
    def names(self) -> list[str]:
        return list(self._names)

    def resolve(self, text: str, *, max_distance: int = 1) -> tuple[str, ...]:
        """把一段 OCR 文本解析成候选 ID 集合。解析不出来返回空元组。"""
        name = self.resolve_name(text, max_distance=max_distance)
        if name is None:
            return ()
        return self._by_name.get(name, ())

    def resolve_name(self, text: str, *, max_distance: int = 1) -> str | None:
        """把一段 OCR 文本解析成**词表里的规范名字**（用于纠 OCR 的错）。

        三级判定，从严到宽：

        1. **精确匹配**：只去标点后与词表名完全相等；
        2. **前缀匹配**：OCR 文本 = 真名 + 尾巴噪声时，取**最长**的词表名前缀
           （实测噪声是「等级5福」「等级5101」这类，只靠剥固定字符集不够）；
        3. **编辑距离**：整体差一个字（且唯一解）。

        前缀匹配要求词表名 **≥ 4 字**，否则两字名会误吃掉别的名字
        （「梅林」会吃掉「梅林塔尔」）。
        """
        bare = _clean_key(text)
        if not bare:
            return None
        if bare in self._by_name:
            return bare

        # 2) 前缀匹配：取最长的词表名前缀
        longest: str | None = None
        for name in self._names:
            if len(name) < _MIN_PREFIX_LEN:
                continue
            if not bare.startswith(name):
                continue
            if longest is None or len(name) > len(longest):
                longest = name
        if longest is not None:
            return longest

        # 2b) 子串匹配：OCR 把名字左侧的图标/羁绊标记读成汉字（实测「電蘭阿
        # 尔托莉雅·卡斯特」）时，真名在中间。取最长且唯一的词表名，避免
        # 「阿尔托莉雅」和「阿尔托莉雅·卡斯特」同时命中时选短名。
        contained = [n for n in self._names if len(n) >= _MIN_PREFIX_LEN and n in bare]
        if contained:
            longest_len = max(len(n) for n in contained)
            top = [n for n in contained if len(n) == longest_len]
            if len(top) == 1:
                return top[0]

        # 3) 编辑距离
        norm = normalize_name(text)
        if not norm:
            return None
        best = max_distance + 1
        winners: list[str] = []
        for name in self._names:
            d = edit_distance(norm, name, cap=max_distance)
            if d < best:
                best = d
                winners = [name]
            elif d == best:
                winners.append(name)
        # 最小距离相同的多条 → 歧义，判为解析不出（宁可漏选不能选错）
        if best > max_distance or len(winners) != 1:
            return None
        return winners[0]


# ---------------------------------------------------------------- 候选与条目


@dataclass(frozen=True)
class SupportCandidate:
    """一条候选条件。

    **名字是主判据，ID 是可选的精确约束。**

    之所以不强制用 ID：FGO 助战条目**只显示名字**，通关宝具（山脉震撼明星之薪这种）
    在游戏数据里甚至没有稳定的 CE ID。用名字才能覆盖这一类。
    """

    servant: str = ""
    #: 宝具名（不是礼装！见模块 docstring 的术语表）
    treasure: str = ""
    #: 指定礼装（概念礼装）。助战条目上礼装只有图片、没有文字，所以这条
    #: 只能靠 identify_support_ce 的图像识别命中；认不出时条目 ce_ids 为空，
    #: 带礼装条件的候选不命中它（fail-closed）。
    ce: str = ""
    servant_ids: tuple[str, ...] = ()
    treasure_ids: tuple[str, ...] = ()
    ce_ids: tuple[str, ...] = ()
    class_name: str | None = None
    min_level: int | None = None
    #: 好友（玩家）名，用来锁定「某个好友挂的那只从者」。
    #: 用**子串**匹配且忽略标点空白（OCR 会带装饰符号，如 `🌙炒肉师傅✨`）。
    player: str = ""
    #: "friend" 只找好友条目；"guest" 只找客将从者；"any" 都行
    source: str = "any"
    label: str = ""
    #: 同一组候选（例如「指定从者+礼装」与它的去礼装降级版）一起当主目标扫描
    #: 整个列表：带礼装那条认不出来时，扫到降级条件命中的条目就选它，而不是
    #: 扫完整列后只在最后一屏碰运气找兜底。空串 = 不属于任何组。
    group: str = ""

    def describe(self) -> str:
        parts = []
        if self.servant:
            parts.append(f"从者={self.servant}")
        if self.treasure:
            parts.append(f"宝具={self.treasure}")
        if self.servant_ids:
            parts.append(f"从者ID={'/'.join(self.servant_ids)}")
        if self.treasure_ids:
            parts.append(f"宝具ID={'/'.join(self.treasure_ids)}")
        if self.ce:
            parts.append(f"礼装={self.ce}")
        if self.ce_ids:
            parts.append(f"礼装ID={'/'.join(self.ce_ids)}")
        if self.player:
            parts.append(f"好友={self.player}")
        if self.class_name:
            parts.append(f"职阶={self.class_name}")
        if self.min_level is not None:
            parts.append(f"等级≥{self.min_level}")
        if self.source != "any":
            parts.append(self.source)
        return self.label or ("+".join(parts) or "任意")


@dataclass(frozen=True)
class SupportEntry:
    """助战列表里的一条。"""

    row_y: int
    #: 从者名文本的中心偏左点击点（由 OCR 文本检测给出，避免点歪到礼装图标）。
    name_point: tuple[int, int] | None = None
    #: 是否已用 OCR 查过名字框。查过但没找到时不再走旧的亮度扫描——新布局
    #: 左侧「概念礼装」亮字/缩略图会被旧启发式当成从者名（2026-12-25 实机）。
    name_point_checked: bool = False
    servant_text: str = ""
    treasure_text: str = ""
    #: 名字对应的候选 ID 集合（同名多版本时不止一个）
    servant_ids: tuple[str, ...] = ()
    treasure_ids: tuple[str, ...] = ()
    #: 归一化后的规范名（由词表纠正 OCR 误差后得到）
    servant_name: str = ""
    treasure_name: str = ""
    class_name: str | None = None
    level: int | None = None
    is_guest: bool = False
    #: 好友（玩家）名。客将条目没有这个字段（那里显示「客将从者」）。
    player_name: str = ""
    #: 礼装缩略条识别结果（只有图片、没有文字；认不出时留空）。
    ce_text: str = ""
    ce_name: str = ""
    ce_ids: tuple[str, ...] = ()

    def describe(self) -> str:
        who = self.servant_name or self.servant_text or "?"
        td = self.treasure_name or self.treasure_text or "?"
        tag = "客将" if self.is_guest else "好友"
        player = f" 主人={self.player_name}" if self.player_name else ""
        ce = f" 礼装={self.ce_name or '/'.join(self.ce_ids)}" if (self.ce_name or self.ce_ids) else ""
        return f"{tag} 从者={who} 宝具={td}{ce}{player} (y={self.row_y})"


# ---------------------------------------------------------------- 列表读取


def _merge_label_rows(ys: Iterable[int]) -> list[int]:
    """把同一条目里相邻几像素的 y 命中合并成一行（升序、去重）。"""
    rows: list[int] = []
    for y in sorted(int(v) for v in ys):
        # 同一行的多个命中点相差几像素，合并成一个
        if rows and y - rows[-1] <= 12:
            rows[-1] = (rows[-1] + y) // 2
        else:
            rows.append(y)
    return sorted(set(rows))


def _label_text_matches(text: str, width: int) -> bool:
    """OCR 文本是不是列表里的「从者」固定标签（容忍少量标点/尾噪）。"""
    clean = _clean_key(text)
    if clean == LABEL_SERVANT:
        return True
    # OCR 偶尔把标签和旁边名字并成一段，或粘一两个噪字；限制宽度防止把
    # 「从者名正文」大框误当标签行。
    return (
        clean.startswith(LABEL_SERVANT)
        and len(clean) <= 6
        and 0 < width <= 95
    )


def find_label_rows(frame, library: TemplateLibrary, ocr=None) -> list[int]:
    """找出列表里每个条目的「从者」标签行 y（升序、去重）。

    先用旧模板（旧布局实测 1.000）；模板没有命中时（2026-12-25 新布局字体/
    位置变了，模板仅 0.315）退回用 OCR 文本检测找独立的「从者」标签。
    OCR 需要已绑定当前帧（`read_entries` 里做 `bind_ocr_frame` 后再传进来）。
    只返回完整可见的行（宝具行也在画面内），避免底部半截条目触发越界 ROI。
    """
    hits = []
    if library is not None:
        hits = library.match_all(
            frame,
            TPL_LABEL_SERVANT,
            roi=ROI_LABEL_SERVANT,
            threshold=_LABEL_MIN_SCORE,
            nms_ratio=0.35,
        )
    if hits:
        return _merge_label_rows(int(hit.box[1]) for hit in hits)

    items_fn = getattr(ocr, "items", None)
    if not callable(items_fn):
        return []
    try:
        items = items_fn(ROI_LABEL_OCR)
    except Exception:  # noqa: BLE001 - OCR 失败按找不到行处理（fail-closed）
        return []
    frame_h = int(frame.shape[0]) if (frame is not None and hasattr(frame, "shape")) else 720
    max_label_y = frame_h - (OFFSET_TREASURE_NAME[1] + OFFSET_TREASURE_NAME[3] + 2)
    ys: list[int] = []
    for text, box in items or ():
        try:
            _x, y, w, _h = (int(v) for v in box)
        except (TypeError, ValueError):
            continue
        if not _label_text_matches(str(text), w):
            continue
        if y < 150 or y > max_label_y:
            continue
        ys.append(y)
    return _merge_label_rows(ys)


def _ocr_field(
    ocr: Callable[[tuple[int, int, int, int]], str],
    label_y: int,
    offset: tuple[int, int, int, int],
    label: str = "",
) -> str:
    """对某个条目的一行做定点 OCR，并剥掉行首的固定标签。

    实测整行读会带上「从者」「宝具」这两个字（它们是固定文案），
    剥掉后剩下的才是名字。
    """
    dx, dy, w, h = offset
    roi = (dx, max(0, label_y + dy), w, h)
    try:
        text = (ocr(roi) or "").strip()
    except Exception:  # noqa: BLE001 - OCR 失败按读不到处理
        return ""
    if label and text.startswith(label):
        text = text[len(label):]
    return text.strip()


def identify_support_ce(
    frame,
    label_y: int,
    ce_library,
    *,
    min_score: float = SUPPORT_CE_MIN_SCORE,
    min_margin: float = SUPPORT_CE_MIN_MARGIN,
):
    """识别某条助战左侧卡片底部的礼装缩略条；认不出返回 None。

    几何用 `OFFSET_SERVANT_CE`（x 绝对，y 相对「从者」标签行）。
    门槛比编队页（0.45 / 0.02）高得多：助战页的礼装条与 EquipFace 向量库
    不是同一套素材，实测「最高分」只是误判（见模块 docstring）。所以这里
    宁可认不出（fail-closed），也不给条目安一个错误礼装——带礼装条件的
    候选由 `SupportConfig.candidate_dicts` 的去礼装降级级兜住。
    """
    if ce_library is None:
        return None
    x, dy, w, h = OFFSET_SERVANT_CE
    y = int(label_y) + dy
    if frame is None or y < 0 or y + h > frame.shape[0] or x + w > frame.shape[1]:
        return None
    try:
        hit = ce_library.identify_card(frame, (x, y, w, h))
    except Exception:  # noqa: BLE001 - 识别失败按认不出处理
        return None
    if hit is None or not getattr(hit, "accepted", False):
        return None
    if hit.score < min_score or hit.margin < min_margin:
        return None
    return hit


def _servant_name_from_ocr(
    ocr, label_y: int
) -> tuple[tuple[int, int], str] | None:
    """用 OCR 文本检测定位该条从者名的点击点与干净文本。

    为什么不能再用旧的「行内最左亮像素簇」：2026-12-25 实机新布局把左侧
    「概念礼装」亮字/缩略图也放进同一扫描带（x=305..700），旧启发式点到了
    礼装图标上（x=313），根本点不到从者名；而从者名已右移到 x≈476。
    这里直接取 OCR 检出的从者名文本框，点其中心偏左，天然不依赖布局 x。
    顺带用该文本框里的干净文本当从者名——整行 `only_rec=True` OCR 在新布局
    会把标签/图标粘进来（实测 `🙌从者U一奥尔加玛丽`），导致词表解析失败。
    """
    items_fn = getattr(ocr, "items", None)
    if not callable(items_fn):
        return None
    band = (200, max(0, int(label_y) - 12), 560, 40)
    try:
        items = items_fn(band)
    except Exception:  # noqa: BLE001 - OCR 失败按定位不到处理（fail-closed）
        return None
    if not items:
        return None

    parsed: list[tuple[str, tuple[int, int, int, int]]] = []
    for text, box in items:
        try:
            x, y, w, h = (int(v) for v in box)
        except (TypeError, ValueError):
            continue
        if w > 0 and h > 0:
            parsed.append((str(text), (x, y, w, h)))

    # 先找「从者」标签的右边界：名字一定在它右侧，避免把左侧礼装文字当名字。
    label_right = 0
    for text, (x, _y, w, _h) in parsed:
        if _label_text_matches(text, w):
            label_right = max(label_right, x + w)

    candidates: list[tuple[str, tuple[int, int, int, int]]] = []
    for text, box in parsed:
        x, y, w, h = box
        if _label_text_matches(text, w):
            continue
        clean = _clean_key(text)
        if len(clean) < 2:
            continue
        if any(word in text for word in _PLAYER_STOPWORDS):
            continue
        center_y = y + h // 2
        if not (int(label_y) - 15 <= center_y <= int(label_y) + 35):
            continue
        if label_right and x < label_right - 2:
            continue
        candidates.append((text, box))
    if not candidates:
        return None

    # 同一行里取最靠左的候选（从者名在宝具/右侧信息之前）。
    text, (x, y, w, h) = min(candidates, key=lambda item: item[1][0])
    point = (x + min(12, max(4, w // 4)), y + h // 2)
    return point, text.strip()


def read_entries(
    frame,
    ocr: Callable[[tuple[int, int, int, int]], str],
    library: TemplateLibrary,
    *,
    servant_vocab: NameVocabulary | None = None,
    treasure_vocab: NameVocabulary | None = None,
    servant_index: object | None = None,
    ce_library: object | None = None,
) -> list[SupportEntry]:
    """读一屏助战列表。

    每条读三个字段：从者名、宝具名、好友名（客将条目没有好友名）。
    词表用于把 OCR 文本纠正成规范名
    （「山脉震撼明星之薪等级5▲」→「山脉震撼明星之薪」）。
    读不出名字的条目**名字字段留空**，匹配时会被跳过。

    `servant_index` 传 `ServantIndex` 时，会用从者 ID 查表补上**职阶**——
    职阶不必从 UI 读（左边那个职阶图标很小且叠在立绘上），
    而查表是 100% 准确的。等级（左侧框里的「等级 120/129」）是描边艺术字，
    OCR 不可靠，暂不读——职阶相性够用才是硬需求。
    """
    ocr = bind_ocr_frame(ocr, frame)
    ocr_has_items = callable(getattr(ocr, "items", None))
    entries: list[SupportEntry] = []
    for label_y in find_label_rows(frame, library, ocr=ocr):
        servant_text_raw = _ocr_field(ocr, label_y, OFFSET_SERVANT_NAME, LABEL_SERVANT)
        treasure_text = _ocr_field(ocr, label_y, OFFSET_TREASURE_NAME, LABEL_TREASURE)
        located = (
            _servant_name_from_ocr(ocr, label_y) if ocr_has_items else None
        )
        name_point = located[0] if located else None
        servant_text = (located[1] if located and located[1] else servant_text_raw)
        servant_name = (
            servant_vocab.resolve_name(servant_text) if servant_vocab else None
        ) or normalize_name(servant_text)
        treasure_name = (
            treasure_vocab.resolve_name(treasure_text) if treasure_vocab else None
        ) or normalize_name(treasure_text)
        servant_ids = servant_vocab.resolve(servant_text) if servant_vocab else ()

        # 客将/好友判定：**客将条目右上角没有「等级 N / 最后登录」**。
        # 位置判据（y<320）单独用不住——列表一滚动，好友条目也会跑到顶部。
        # 所以先看「有没有好友标记」，位置只作为最后兜底。
        has_friend = has_friend_marks(ocr, label_y)
        is_guest = (not has_friend) and (label_y < 320)
        player_name = "" if is_guest else read_player_name(ocr, label_y)
        ce_hit = identify_support_ce(frame, label_y, ce_library)

        entries.append(
            SupportEntry(
                row_y=label_y,
                name_point=name_point,
                name_point_checked=ocr_has_items,
                servant_text=servant_text,
                treasure_text=treasure_text,
                servant_ids=servant_ids,
                treasure_ids=treasure_vocab.resolve(treasure_text) if treasure_vocab else (),
                servant_name=servant_name,
                treasure_name=treasure_name,
                class_name=_class_of(servant_ids, servant_index),
                is_guest=is_guest,
                player_name=player_name,
                ce_ids=(str(ce_hit.ce_id),) if ce_hit is not None else (),
            )
        )
    return entries


def _looks_like_player(text: str) -> bool:
    """这段文本像不像好友名（排除页面固定标签与单字符噪声）。"""
    cleaned = clean_player_name(text)
    if len(cleaned) < 2:
        return False
    return not any(word in text for word in _PLAYER_STOPWORDS)


def has_friend_marks(ocr, label_y: int) -> bool:
    """条目右上角有没有「等级 N」或「最后登录」——有就是好友条目。

    客将条目这两样都没有（实机那一行读出来是 `。..` 之类的噪声）。
    用文本检测（`ocr.items`）而不是固定偏移，因为偏移量会随条目高度浮动。
    """
    items_fn = getattr(ocr, "items", None)
    if not callable(items_fn):
        return False
    x, dy, w, h = LEVEL_BAND
    try:
        found = items_fn((x, max(0, label_y + dy), w, h))
    except Exception:  # noqa: BLE001
        return False
    return any(
        ("等级" in text) or ("登录" in text) or ("等" in text and "级" in text)
        for text, _box in found
    )


def read_player_name(ocr, label_y: int) -> str:
    """读某一条目的**御主名**（好友名）。

    做法：在「从者」标签上方的搜索带里让 OCR 做**文本检测**，取最上方一行
    且不像固定标签的那一段。

    ⚠ 不能取「离从者标签最近」的一段：好友条目在御主名下方还有一行**御主留言**
    （例：御主名「炒肉师傅看见了光明」的留言是「我绿方块呢」），留言紧贴
    「从者」标签上方，比御主名更近。旧逻辑按最近距离取，把留言误当成了
    好友名（2026-12-19 实机：指定好友明明在第 2 条，却识别成「我绿方块呢」，
    扫描全列也找不到）。御主名在留言上方（离标签更远），所以改取搜索带里
    最上方的一行；距离上限仍防住上一条目宝具行串进来。

    OCR 实现不支持 `items()`（离线替身）时返回空串（fail-closed，不影响按从者选）。
    """
    items_fn = getattr(ocr, "items", None)
    if not callable(items_fn):
        return ""
    x, dy, w, h = PLAYER_BAND
    band = (x, max(0, label_y + dy), w, h)
    try:
        found = items_fn(band)
    except Exception:  # noqa: BLE001 - 读不到就当没有
        return ""

    candidates: list[tuple[int, int, str]] = []  # (离标签距离, 文本长度, 原文)
    for text, box in found:
        if not _looks_like_player(text):
            continue
        distance = label_y - int(box[1])
        if not (PLAYER_DIST_MIN <= distance <= PLAYER_DIST_MAX):
            continue
        candidates.append((distance, len(clean_player_name(text)), text))
    if not candidates:
        return ""
    # 最上方（离标签最远）的一行是御主名；若同一行被 OCR 拆成多段（距离差
    # ≤12px 视为同一行），取最长的一段。
    top_distance = max(dist for dist, _n, _t in candidates)
    same_row = [item for item in candidates if top_distance - item[0] <= 12]
    best = max(same_row, key=lambda item: (item[1], item[0]))
    return clean_player_name(best[2])


def bind_ocr_frame(ocr, frame):
    """把一帧绑定到 OCR 上（若它支持绑定）。

    `MaaFWOcr` 必须绑帧才能工作——MaaFW 的识别接口不接受 `image=None`，
    不绑帧会抛异常、被上层吞掉、表现为「所有 OCR 返回空串」。
    离线替身（StaticOcr / 闭包）没有 `with_frame`，原样返回。
    """
    binder = getattr(ocr, "with_frame", None)
    return binder(frame) if callable(binder) else ocr


def _class_of(ids: tuple[str, ...], servant_index: object | None) -> str | None:
    """从从者 ID 查职阶（比读 UI 上的职阶图标准得多）。

    ⚠ 同名多版本从者的 OCR 名称会解析出多个不同职阶的 ID
    （如「阿尔托莉雅·卡斯特」同时有 Caster 504500 和 Berserker 704700）。
    这种情况下不能取第一个 ID 的职阶——否则会把助战位职阶覆盖错；
    只有所有可解析 ID 的职阶唯一时才返回，否则返回 None 交给 UI/候选约束。
    """
    if servant_index is None or not ids:
        return None
    classes: set[str] = set()
    for ident in ids:
        try:
            entry = servant_index.get(int(ident))  # type: ignore[attr-defined]
        except (TypeError, ValueError):
            continue
        if entry is None:
            continue
        class_name = getattr(entry, "class_name", None)
        if class_name:
            classes.add(str(class_name))
    if len(classes) == 1:
        return next(iter(classes))
    return None


def class_filter_point(class_name: str | None) -> tuple[int, int] | None:
    """职阶 → 助战页顶部「职阶筛选」按钮的点击中心（1280×720 坐标）。

    普通七职阶各有自己的菱形按钮；额外职阶统一点「EXTRA」；未知职阶返回 None
    （调用方不点击、保持当前筛选列表）。
    """
    from agent.data.servant_index import normalize_class_name  # noqa: PLC0415

    name = normalize_class_name(class_name)
    if not name:
        return None
    if name in CLASS_FILTER_CENTERS:
        return CLASS_FILTER_CENTERS[name]
    if name in CLASS_FILTER_EXTRA_CLASSES:
        return CLASS_FILTER_EXTRA_POINT
    return None


def candidate_class(cand: SupportCandidate, servant_index: object | None) -> str | None:
    """推导候选想指定的职阶——用来先把助战页的职阶筛选切到对应列表。

    优先级：
    1. 候选显式带的 ``class_name``（全局助战设置里的「职阶筛选」兜底候选）；
    2. ``servant_ids`` 查 ServantIndex（精确，能区分同名不同职阶：
       阿尔托莉雅·卡斯特 Caster=504500 / Berserker=704700）；
    3. 只有从者名时按名字查索引：**只有唯一职阶才采信**；同名多职阶
       （上面那对）返回 None，不猜、不切错列表。
    """
    if cand.class_name:
        from agent.data.servant_index import normalize_class_name  # noqa: PLC0415

        return normalize_class_name(cand.class_name) or cand.class_name
    if servant_index is None:
        return None
    if cand.servant_ids:
        cls = _class_of(cand.servant_ids, servant_index)
        if cls:
            return cls
    if cand.servant:
        wanted = normalize_name(cand.servant)
        classes: set[str] = set()
        try:
            entries = servant_index.search(cand.servant, limit=50)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 - 索引不可用就不切职阶
            entries = []
        for entry in entries or []:
            names = {
                normalize_name(getattr(entry, "display_name", "") or ""),
                normalize_name(getattr(entry, "name", "") or ""),
            }
            names.update(
                normalize_name(alias)
                for alias in (getattr(entry, "aliases", ()) or ())
            )
            if wanted in names:
                cls = getattr(entry, "class_name", None)
                if cls:
                    classes.add(str(cls))
        if len(classes) == 1:
            return next(iter(classes))
    return None


# ---------------------------------------------------------------- 匹配


def entry_matches(entry: SupportEntry, cand: SupportCandidate) -> bool:
    """一条助战是否满足候选条件。"""
    if cand.source == "friend" and entry.is_guest:
        return False
    if cand.source == "guest" and not entry.is_guest:
        return False

    if cand.servant_ids:
        # ID 是精确约束：读不出名字的条目一律不匹配（fail-closed）
        if not set(cand.servant_ids) & set(entry.servant_ids):
            return False
    elif cand.servant:
        if not name_match(entry.servant_name or entry.servant_text, cand.servant):
            return False

    if cand.treasure_ids:
        if not set(cand.treasure_ids) & set(entry.treasure_ids):
            return False
    elif cand.treasure:
        if not name_match(entry.treasure_name or entry.treasure_text, cand.treasure):
            return False

    if cand.ce_ids:
        # 礼装只有图片没有文字：ID 是唯一判据，认不出的条目（ce_ids 为空）
        # 一律不匹配（fail-closed）。
        if not set(cand.ce_ids) & set(entry.ce_ids):
            return False
    elif cand.ce:
        if not name_match(entry.ce_name or entry.ce_text, cand.ce):
            return False

    if cand.player:
        # 好友名用子串：OCR 会把装饰符号（🌙✨）和等级一起带进来，
        # 精确相等几乎不可能命中。真子串仍然足够精确（玩家名很少互为子串）。
        if not player_match(entry.player_name, cand.player):
            return False
    if cand.class_name is not None and not cand.servant_ids:
        # 只有「未指定精确从者 ID」时职阶才是主判据；已指定从者 ID 时
        # entry.class_name 可能因同名多职阶为 None，不能再拿它否决 ID 命中。
        if entry.class_name != cand.class_name:
            return False
    if cand.min_level is not None:
        if entry.level is None or entry.level < cand.min_level:
            return False
    return True


def pick_support(
    entries: Sequence[SupportEntry],
    candidates: Iterable[SupportCandidate],
) -> tuple[SupportEntry, SupportCandidate] | None:
    """按候选链顺序挑一条助战。

    候选链**按顺序**处理：先满足严格条件的，不被宽松条件抢先。
    返回 ``(条目, 命中的候选)``；全都匹配不上返回 None。
    """
    for cand in candidates:
        for entry in entries:
            if entry_matches(entry, cand):
                return entry, cand
    return None


def servant_name_point(frame, entry: SupportEntry) -> tuple[int, int] | None:
    """该条目「从者名」的点击点。

    **确认助战就是点从者名**（用户实测确认：点一下即填入助战位并返回编队页）。
    右侧那个「助战确认人」是**查看该好友各职阶助战位都放了谁**的信息按钮，
    不是确认键——别点错。

    名字的**起点不固定**（实测客将「梅林」在 x≈368、好友「阿尔托莉雅·卡斯特」
    在 x≈335），因为客将区块与好友区块的布局不同。所以不能写死 x，
    改成在行内找**最靠左的白色文字簇**——那必然是名字的第一个字。

    名字是灰白字带深色描边，阈值取 180（纯白会漏掉描边内的笔画）。
    """
    import cv2  # noqa: PLC0415
    import numpy as np  # noqa: PLC0415

    if getattr(entry, "name_point", None) is not None:
        return entry.name_point
    # OCR 已查过名字框但没定位到：fail-closed 不点，避免旧亮度启发式点到新布局
    # 左侧的「概念礼装」图标/文字（2026-12-25 实机踩到）。
    if getattr(entry, "name_point_checked", False):
        return None
    if frame is None:
        return None
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    y0 = max(0, entry.row_y - 12)
    y1 = entry.row_y + 18
    band = gray[y0:y1, 305:700]
    if band.size == 0:
        return None
    col_max = band.max(axis=0)
    cols = np.where(col_max > _NAME_TEXT_LUMA)[0] + 305
    if len(cols) == 0:
        return None
    # 最左的簇（间隙 ≤ 12px 视为同一个字/相邻字）
    start = prev = int(cols[0])
    for c in cols[1:]:
        if int(c) - prev > 12:
            break
        prev = int(c)
    return (start + 8, entry.row_y + 4)


# ---------------------------------------------------------------- 词表加载


def _resource_file(relative: str):
    """资源文件：热更覆盖优先，安装目录兜底。"""
    from agent.infra.paths import paths  # noqa: PLC0415

    return paths().resource_file(relative)


def _load_name_vocabulary(filename: str, path: "str | None") -> NameVocabulary:
    """读「中文名 → 标识集合」JSON 词表（三个 load_*_vocabulary 共用的实现）。

    词表 JSON 形如 ``{"名字": "id", ...}``（同名词条以列表/逗号拼接过，原样转成
    ``NameVocabulary``）；热更目录有同名文件时 ``_resource_file`` 优先取热更版本。
    """
    import json  # noqa: PLC0415
    from pathlib import Path  # noqa: PLC0415

    target = Path(path) if path else _resource_file(f"base/{filename}")
    data = json.loads(target.read_text(encoding="utf-8"))
    return NameVocabulary({str(k): str(v) for k, v in data.items()})


def load_servant_vocabulary(path: "str | None" = None) -> NameVocabulary:
    """从者词表（中文名 → servantId 集合）。

    默认读 ``base/servant_names_cn.json``（由数据管线从 chaldea 生成）；
    热更目录有同名文件时优先用热更版本。
    """
    return _load_name_vocabulary("servant_names_cn.json", path)


def load_treasure_vocabulary(path: "str | None" = None) -> NameVocabulary:
    """宝具名表（中文名 → 宝具标识集合）。默认读 ``base/treasure_names_cn.json``（694 条）。"""
    return _load_name_vocabulary("treasure_names_cn.json", path)


def load_ce_vocabulary(path: "str | None" = None) -> NameVocabulary:
    """普通礼装 CE 词表（2709 条）。

    ⚠ **助战条目上的礼装只有图片、没有文字**（见模块 docstring 的术语表），
    这张表用于编队页与助站设置（GUI 选礼装名 / 查礼装 ID）；
    助战条目的礼装靠 `identify_support_ce` 的图像识别，不走这张词表。
    """
    return _load_name_vocabulary("ce_names_cn.json", path)


__all__ = [
    "CLASS_FILTER_CENTERS",
    "CLASS_FILTER_EXTRA_POINT",
    "SUPPORT_REFRESH_CONFIRM_POINT",
    "SUPPORT_REFRESH_POINT",
    "NameVocabulary",
    "OFFSET_SERVANT_CE",
    "SUPPORT_CE_MIN_MARGIN",
    "SUPPORT_CE_MIN_SCORE",
    "SupportCandidate",
    "SupportEntry",
    "candidate_class",
    "class_filter_point",
    "servant_name_point",
    "edit_distance",
    "entry_matches",
    "find_label_rows",
    "identify_support_ce",
    "load_ce_vocabulary",
    "load_servant_vocabulary",
    "load_treasure_vocabulary",
    "name_match",
    "normalize_name",
    "pick_support",
    "read_entries",
]
