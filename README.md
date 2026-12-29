<p align="center">
  <img src="assets/icon/trismegistus_icon_256.png" width="180" alt="Trismegistus 项目图标：灵子演算装置·特里斯墨吉斯忒斯">
</p>

<h1 align="center">Trismegistus</h1>

<p align="center">
  <strong>Spiritron Calculation Engine: Trismegistus</strong><br>
  命名致敬紫苑（Sion Eltnam Sokaris）与她的「特里斯墨吉斯忒斯Ⅱ」
</p>

<p align="center">基于 <a href="https://github.com/MaaXYZ/MaaFramework">MaaFramework</a> 的 <strong>Fate/Grand Order（FGO）自动化助手</strong>（实验性）· 简称 <strong>Tris</strong></p>

- **当前版本**：`0.24.0`
- **代码仓库**：`https://github.com/Siryca/Trismegistus`
- **项目图标**：`assets/icon/trismegistus_icon_256.png`（特里斯墨吉斯忒斯方形图标，1024 PNG + 16~256 多尺寸 ICO）
- **运行环境**：Windows · 横屏 16:9（推荐 1280×720）· 已实机验证 MuMu 12
- **质量状态**：全量单元测试 **882 条运行通过（1 条跳过）**；`tools/validate_pipeline.py --strict` 0 error / 0 warning；打包产物冻结态自检通过
- **分发产物**：`dist/Trismegistus/Trismegistus.exe`（PyInstaller onedir，约 642.7 MB）

项目通过**截图识别 + 模拟点击**操作游戏，不修改游戏文件、不注入进程、不读写内存；不自动消耗圣晶石、令咒等付费资源。

---

## 一、项目架构

### 1. 分层总览

```text
┌──────────────────────────────────────────────────────────────┐
│ 入口层  app/ + run.py                                        │
│ 桌面客户端（PySide6） / headless CLI / 冻结态自检              │
└───────────────────────────┬──────────────────────────────────┘
                            │ 任务队列 · 事件回调 · 停止控制
┌───────────────────────────▼──────────────────────────────────┐
│ 任务编排层  interface.json + assets/resource/base/pipeline/   │
│ Pipeline JSON（页面跳转） + Custom Action 胶水（agent/custom） │
│ 页面校验门 page_gate / 回退 page_recover                       │
└───────────────────────────┬──────────────────────────────────┘
                            │ 纯业务逻辑（可离线单测）
┌───────────────────────────▼──────────────────────────────────┐
│ 业务层  agent/flow/                                           │
│ 进本导航 · 选关 · 助战选择 · 体力回复 · 补体力 · 归位 · 启动游戏 │
└───────────────┬───────────────────────────┬──────────────────┘
                │                           │
┌───────────────▼──────────────┐ ┌──────────▼──────────────────┐
│ 感知 / 决策 / 执行层          │ │ 知识与更新层                 │
│ agent/vision/  模板 · OCR ·  │ │ agent/data/   从者索引 · 图鉴 │
│                页面识别 · 编队 │ │ agent/update/ 资源热更        │
│ agent/battle/  战斗感知/决策/ │ │ data/index/ · update/        │
│                方案执行       │ └─────────────────────────────┘
│ agent/state/   战斗状态/字形  │
└───────────────┬──────────────┘
                │ 截图 / 点击 / 滑动
┌───────────────▼──────────────────────────────────────────────┐
│ 基础设施与设备层  agent/infra/ · agent/device/                │
│ 路径 · 日志 · 原子写 · 帧差 · 停止令牌 · 模拟器探测/控制        │
└───────────────┬──────────────────────────────────────────────┘
                │
┌───────────────▼──────────────────────────────────────────────┐
│ 控制与识别底座  MaaFramework（AdbController + OCR + Template） │
└──────────────────────────────────────────────────────────────┘
```

### 2. 核心设计

| 设计 | 说明 |
|---|---|
| **控制层直接复用 MaaFramework** | 使用 MaaFW 的 AdbController + OCR + TemplateMatch；MuMu 12 已启用 `EmulatorExtras` 截图加速（约 10 ms/帧）。 |
| **两套编排引擎分工** | 页面级跳转用 Pipeline JSON（可读、可热更、可单步调试）；战斗内循环、选关/助战状态机等复杂逻辑用 Python Custom Action，两者通过 `assets/resource/base/pipeline/*.json` 的 `custom_action` 交界。 |
| **统一页面识别 + 自动回退** | `agent/vision/pages.py` 每帧判定「当前是哪一页」；选关、助战等入口先过 `page_gate`，页面不符合预期（被手动点走/弹窗/卡顿）就经 `page_recover` 回主界面从任务起点重来（每任务最多 2 次），认不出页面时 fail-closed 不乱点。 |
| **不写死关卡/助战点位** | 选关和找助战都通过模板 + 定点 OCR 遍历列表内容识别：关卡按名称/难度关键词匹配；助战先按从者 ID 推导职阶并点顶部职阶筛选，再整列扫描，必要时刷新列表重试。终章 2.0 魔神柱战同样不记晶簇点位：OCR 识别目标 `Lostbelt-No.3` / `Lostbelt-No.4` 标签后点击标签上方晶簇（No.4 标签初始贴左边缘被裁切时自动追加向右平移），当前屏看不到就按实测序列平移地图并每次重新识别。 |
| **数据与代码分离** | 模板清单、从者/礼装/宝具词表、chaldea 索引、图鉴与礼装卡面向量独立存放，可随资源热更更新，不重打 exe。 |
| **安全停止两档** | 危险画面模板 → 硬停；白名单页面 → 软停（未知画面超时落截图并停止）；归位状态机与任务开跑前都经过安全门。 |

### 3. 数据流

```text
用户选择任务（GUI / CLI）
  → app/client.py::AutomationRunner 加载资源包（base → 区服 → 热更 base → 热更区服）
  → 注册 agent/custom 自定义动作 → Tasker.post_task(entry)
  → Pipeline 节点执行：页面前置校验 → Custom Action（flow 层状态机）
      → screencap → 页面识别 / OCR / 模板匹配 → click / swipe
      → 战斗：agent/battle 感知 → 决策 → 执行，直到结算
  → MaaFW 节点/任务事件经 EventSink 转成 Qt 信号 → 运行页日志与状态
```

---

## 二、代码结构

```text
Trismegistus/
├── interface.json           任务清单（ProjectInterface V2：8 个任务、描述与功能要点）
├── run.py                   CLI / GUI 统一入口
├── sion.py                  内部 CLI 别名（等价 run.py，致敬紫苑；不参与打包）
├── agent/                   核心业务代码
│   ├── version.py           程序版本与语义化比较
│   ├── infra/               基础设施（零框架、可单测）
│   │   ├── paths.py         资源 / 用户数据 / 热更路径
│   │   ├── logging.py       日志初始化
│   │   ├── fileio.py        原子写 JSON
│   │   ├── imaging.py       帧差比较
│   │   ├── runtime_settings.py  用户设置模型
│   │   ├── stop_token.py    停止令牌
│   │   ├── frame_source.py  帧来源抽象
│   │   └── errors.py        异常类型
│   ├── device/              设备层
│   │   ├── probe.py         MuMu / 雷电实例探测
│   │   ├── controller.py    MaaDevice（ADB / EmulatorExtras 封装）
│   │   └── frame_source.py  设备截图适配
│   ├── vision/              识别层
│   │   ├── matcher.py       模板匹配库（templates.json / 图片）
│   │   ├── ocr.py           MaaFW OCR 窄接口 + 静态 OCR 替身
│   │   ├── pages.py         统一页面识别库（一帧 → 当前页面）
│   │   ├── support_slot.py  编队页助战位定位
│   │   ├── class_icon.py    职阶图标识别
│   │   ├── formation.py     编队 6 槽位识别
│   │   ├── servant.py       从者头像/名称识别
│   │   ├── ce_face.py       概念礼装卡面识别
│   │   ├── command_card.py  指令卡从者归属识别（CommandCards 透明立绘 SIFT；区分 1 号位奥尔加玛丽 / 所罗门）
│   │   ├── rarity.py        星级识别
│   │   ├── scan.py          扫描辅助
│   │   ├── classify.py      分类工具
│   │   └── watcher.py       画面监听辅助
│   ├── flow/                纯业务逻辑（无 MaaFW 依赖，可离线单测）
│   │   ├── ensure_home.py   任意画面 → 主界面归位状态机
│   │   ├── goto_daily.py    主界面 → 迦勒底之门 → 每日任务（按页面识别路由）
│   │   ├── demon_tasks.py   魔神柱任务规格注册表（δ / γ / β 的入口、Lostbelt 编号、标题关键词、难度与战斗脚本）
│   │   ├── demon_pillar.py  终章 2.0 魔神柱战：终章入口 → Lostbelt 晶簇 OCR/平移 → 读取面板行（先合并同行拆框）并按尾部 OCR / 相邻行序定位目标难度行（支持 δ / γ / β、α 换相邻与双向滚动）
│   │   ├── demon_pillar_config.py 魔神柱任务配置模型（运行次数 1~99 或无限、果实；按 entry 分文件存 config/demon_pillar.json 与 config/demon_pillar_gamma.json）
│   │   ├── select_fixed_quest.py  「刷量子本」固定选关
│   │   ├── support_select.py 候选链、OCR 条目读取、助战匹配、职阶筛选坐标、刷新按钮坐标
│   │   ├── daily_config.py  每日任务配置模型（副本类别/副本名/难度/次数/果实/指定助战）
│   │   ├── daily_roi.py     每日任务列表 ROI 与 AP 解析
│   │   ├── refill_ap.py     行动力回复页按果名 OCR 补体力
│   │   ├── task_support.py  任务级指定助战候选构造
│   │   ├── page_gate.py     页面校验门定义
│   │   ├── formation_popup.py 队伍确认页「编制限制」弹窗 OCR 识别与关闭
│   │   ├── formation_ocr.py 编队 OCR 辅助
│   │   ├── launch_game.py   冷启动流程逻辑
│   │   └── return_home.py   回主界面
│   ├── custom/              MaaFW Custom Action 胶水（Context → flow 适配）
│   │   ├── __init__.py      注册全部 custom action
│   │   ├── context.py       跨动作上下文（索引缓存、任务级助战、提示等）
│   │   ├── ensure_home.py / goto_daily.py / goto_demon_pillar.py / select_demon_quest.py / select_daily.py
│   │   ├── select_fixed_quest.py / select_support.py / identify_formation.py
│   │   ├── auto_battle.py / launch_game.py
│   │   ├── page_gate.py / page_recover.py / params.py
│   ├── battle/              战斗系统
│   │   ├── perception.py / hud.py   战斗阶段、血量、NP、技能 CD 感知
│   │   ├── end_screens.py          终章 2.0 新结算与战后提示画面 OCR 识别（战斗结束 / 牵绊 / 获得经验值 / 牵绊等级提升）
│   │   ├── demon_pillar_script.py  马亚尔δ魔神柱战固定两回合打法脚本（技能链 + 助战卡配卡）
│   │   ├── demon_pillar_gamma_script.py 旋涡γ/阔边帽β固定三回合打法脚本（12 步技能链 + 支援宝具/指令卡；第 3 回合固定所罗门宝具 + 三级配卡 + 三红收尾）
│   │   ├── np.py / np_types.py      NP 判定与宝具范围表
│   │   ├── hand.py / coords.py      手牌识别（卡色 /「+ 助战」标签 / CommandCard 归属 owner_sid / 选中标签，含宝具卡 10+slot token）与坐标
│   │   ├── plan.py / decider.py     战斗方案与启发式决策
│   │   ├── executor.py / runtime.py 动作执行与战斗循环
│   │   ├── skills.py / skill_config.py 技能优先级配置
│   │   ├── formation_identify.py    编队从者/礼装识别
│   │   ├── support_config.py        全局助战配置
│   │   └── defeat.py                战败 OCR 早停
│   ├── smart/               智能通关规划核心与实机执行适配（规划/仿真不依赖 Qt/ADB）
│   │   ├── models.py        账号/编队/从者/礼装/关卡/手牌/方案/策略数据模型
│   │   ├── simulator.py     离线战斗仿真（伤害/NP/技能冷却/Buff/波次/反击）
│   │   ├── search.py        技能 Beam + 手牌排列搜索 + 多策略候选排序 + 实机手牌选卡
│   │   ├── bridge.py        候选方案 → decider.Action / 中文报告
│   │   ├── roster.py        自动编队搜索（从者池粗筛 top-K 编队 + 逐队精算方案）
│   │   ├── live.py          实机执行适配器（固定技能计划 + 实机手牌自适应出卡 + 通用启发式兜底）
│   │   └── config.py        GUI 设置持久化（config/smart_plan.json）+ 选中战斗方案（config/smart_plan_selected.json）
│   ├── data/                数据访问
│   │   ├── servant_index.py 从者索引（ID/名称/职阶/卡色/宝具）
│   │   ├── atlas_index.py   数据资源图鉴（从者/礼装/纹章/道具/魔术礼装/关卡）
│   │   └── ce_face_index.py 礼装卡面向量索引
│   ├── update/              资源/数据热更客户端（manifest、sha256、staging、回滚）
│   └── state/               战斗状态与描边数字字形识别
├── app/                     入口层
│   ├── gui.py / window.py   PySide6 桌面客户端（连接设备/任务/运行/图鉴/设置）
│   ├── client.py            AutomationRunner、任务队列、资源包加载、事件桥接
│   ├── headless.py          无界面运行与设备诊断
│   ├── selftest.py          无设备自检
│   ├── preview.py           简单预览/回退
│   ├── smart_page.py        「智能通关」规划预览页（选场景/策略/候选方案与详情、设为当前战斗方案）
│   └── main.py              入口辅助
├── assets/                  静态资源
│   ├── icon/                项目图标（特里斯墨吉斯忒斯 1024/256 PNG + 多尺寸 ICO）
│   ├── resource/base/       Pipeline JSON、模板图、词表 JSON、OCR 模型
│   ├── resource/cn|jp/      区服覆盖包
│   ├── safety/              forbidden / whitelist 安全画面清单
│   ├── schema/              battle_plan.schema.json
│   ├── smart/               sample_scenario.json（智能通关示例场景）
│   └── qa/corpus.json       语料回放清单
├── data/index/              chaldea 索引、图鉴索引、礼装卡面索引
├── update/                  热更清单与文件副本（manifest.json）
├── docs/                    设计文档、ADR、QA、UI 草图
├── tools/                   数据构建 / 校验 / 打包 / 探针工具（smart_plan.py：智能通关离线规划 CLI）
├── tests/                   无设备单元测试 + fixtures 夹具帧
├── Trismegistus.spec        PyInstaller 配置
├── requirements.txt
└── LICENSE / THIRD_PARTY.md
```

> 运行时用户数据不在仓库内，位于 `%LOCALAPPDATA%\MAA_AUTO_FGO\`：`config/`（用户配置）、`logs/`（应用与 MaaFW 日志）、`hot/`（热更资源）、`data/`、`cache/`。这是改名前的**兼容目录名**，为保留已有配置/缓存而保持不变。

---

## 三、功能清单

### 1. 内置任务（`interface.json`，共 8 个）

| 任务名 | Pipeline 入口 | 功能说明 | 状态 |
|---|---|---|---|
| **启动游戏** | `启动游戏` | 先 force-stop 再拉起游戏，依次处理白加载、从者信息页、FGO 标题页、公告/推荐弹窗，直到终端主界面；标题页只认固定文案「点击屏幕」（终章 2.0 白底小字号版用 OCR + `login/点击屏幕_2.0.png` 模板，旧版模板保留），不依赖随主线章节变化的背景；公告页只识别固定标题「游戏公告」+ 右上角「×」，看到主界面后间隔 1.5s 连续复核 2 次，防止登录后延迟公告卡住流程 | ✅ 实机验证 |
| **回主界面** | `回主界面` | 从任意页面退回主界面（M0 连通性自检任务） | ✅ 可用 |
| **每日任务** | `主线调度` | 从主界面进每日任务列表；按任务页右侧栏设置选择副本类别（经验本 / 材料本 / 量子本）、副本名（按类别联动）、难度（初级 / 中级 / 上级 / 超级 / 极级）、运行次数 1~99、AP 不足自动吃指定果实（黄金 / 白银 / 青铜 / 赤铜）；遍历整个每日任务列表逐屏 OCR 识别关卡名（不记固定点位）；选助战、识别编队、3T 战斗、结算回主界面 | ✅ 量子本·极级实机跑通 |
| **刷量子本** | `量子本-调度` | 固定流程：进入每日任务 → 读行动力（不足 40 先吃黄金果实）→ 遍历列表 OCR 找到「打开宝物库之门 极级」→ 按「刷量子本 · 指定助战」或全局助战选择 → 编队识别 → 自动战斗 → 回主界面 | ✅ 可用 |
| **魔神柱战** | `魔神柱-调度` | 终章 2.0 专属：主界面 / Ordeal Call 地图点「终章」入口 → Lostbelt 地图 OCR 找 `Lostbelt-No.3` 晶簇（不硬记坐标，当前屏看不到就按实测序列平移并每次重新 OCR）→ 右侧「马亚尔·永恒 追忆战」面板按行 OCR 后再对每行标题尾部做难度 OCR 定位 δ 行（列表顶部已新增「追忆战 5 / ε」等其它难度，不再取最上方；δ 直接命中，或按 5→ε→δ / γ 的上一行推断，可见行无法确定时向上滚动列表继续找，仍无法确定则 fail-closed 不点）→ 按「魔神柱战 · 指定助战」或全局助战选择 → 编队识别（选完助战回队伍确认页时若弹出未通关关卡的「编制限制」提示，OCR 识别标题与关闭按钮并点击关闭；连续作战落地时也会周期检查）→ 自动战斗（固定两回合打法：第 1 回合光之高扬斯卡娅 1 技能给 3 号位补 NP、助战蓝>绿>红配卡攒 NP；第 2 回合 3 号位 NP≥100% 后按固定 12 步技能链含御主换人 2⇄4，其中光之高扬斯卡娅 2、3 技能目标选择后各等待 3 秒动画再下发下一步，且等待对象选择遮罩期间不会抢点下一步，出卡优先助战红>绿>蓝、红红绿→三红配卡）；运行次数 > 1 时连续作战选完助战直接加载进战斗的画面也能被战斗模板正确识别（不再误判 45s 超时触发页面回退）→ 适配 2.0 新结算画面（OCR 识别「战斗结束 / 与从者的牵绊 / 获得经验值」，战利品点下一步）→ 关卡列表与 Lostbelt 地图逐层返回，Ordeal Call 地球地图点左上角「管理室」回终端首页；任务页右侧栏可设运行次数 1~99 或勾选「无限次数」持续循环（手动停止或失败时结束；无限次数时每轮胜利后自动选择「连续出击」）、AP 不足自动吃的指定果实（默认黄金果实）与任务级指定助战；AP < 40 时先吃果实补体力再选关（RefillAp 等确认弹窗消失并验证行动力回复页已关闭后才返回，SelectDemonQuest 再轮询等待关卡面板恢复；修复连续作战后补体力卡在行动力回复页导致找不到关卡行）；运行次数 > 1 时胜利后自动选择「连续出击」连续作战（连续出击 AP 不足时不再关闭弹窗，而是点连续出击进入行动力回复页，用任务设置里的指定果实补体力后直接进入助战选择页；连续战斗没有队伍确认页） | 🟡 逻辑与固定打法完成，待实机跑通一轮 |
| **魔神柱战·旋涡γ** | `魔神柱γ-调度` | 终章 2.0 Lostbelt-No.4「旋涡·剃刀 追忆战 γ」（第四个难度，AP40）：主界面 / Ordeal Call 地图点「终章」入口 → Lostbelt 地图 OCR 找 `Lostbelt-No.4` 标签并点击上方晶簇（旧 4 段平移后标签贴左边缘被裁切，自动追加 2 段向右拖动，每次滑动后重新 OCR，看到完整标签才点击）→ 右侧面板按「旋涡/剃刀 + 追忆战」筛行，标题尾部 OCR 识别 γ（兼容 OCR 把 γ 读成 `Y`，或按固定顺序 5→ε→δ→γ→β 换算；不可见时先向下滚再向上滚，仍无法确定 fail-closed 不点）→ 本任务独立的任务级指定助战或全局助战 → 编队识别 → 固定三回合打法：第 1 回合孔明 2 技能后出卡攒支援位奥尔加玛丽 NP（助战蓝>绿>红）；第 2 回合固定 12 步：孔明 3 技能 → 对 3 号位支援奥尔加玛丽释放孔明 1 技能（点完目标等 3 秒）→ 御主换人 2⇄4 → 支援奥尔加玛丽 3/2 技能 → 所罗门 1/2 技能 → 1 号位奥尔加玛丽 2/3/1 技能 → 支援奥尔加玛丽 1 技能 → 御主技能 1 → 出卡优先支援宝具 + 两张支援红卡（红>蓝>绿）；第 3 回合所罗门 3 技能 → 固定使用所罗门宝具 + 两张指令卡（优先级：支援位奥尔加玛丽三色卡红>蓝>绿 > 一号位奥尔加玛丽三色卡红>蓝>绿 > 其他指令卡红>蓝>绿；用 `CommandCardLibrary` 对 `CommandCards` 透明立绘做 SIFT 归属识别，归属不确定按「其他」处理，不再选支援位宝具）；第 4 回合起直接出卡，三红卡 > 其他（回退旧魔神柱配卡）→ 2.0 结算并返回。右侧栏独立保存本任务运行次数 1~99 / 无限次数、AP 不足果实（默认黄金果实）、指定助战；无限次数或多次运行时默认连续出击，连续出击 AP 不足自动吃果实后直接进入助战选择页、选完助战直接进战斗（连续战斗没有队伍确认页） | 🟡 逻辑 / 固定打法与单测完成，待实机跑通一轮 |
| **魔神柱战·阔边帽β** | `魔神柱β-调度` | 终章 2.0 Lostbelt-No.2「阔边帽·默示录 追忆战 β」（该魔神柱第五个难度，AP40，沿用旋涡γ固定三回合战斗流程）：主界面 / Ordeal Call 地图点「终章」入口 → Lostbelt 地图 OCR 找 `Lostbelt-No.2` 标签并点击上方晶簇（不硬记坐标；按实测序列平移，标签贴左边缘被裁切时追加向右拖动，每次滑动后重新 OCR）→ 右侧面板先合并同一行被 OCR 拆开的文字框（实机 β 行会被拆成「阔边帽」+「·默示录追忆战β」），再按「阔边帽/默示录 + 追忆战」筛行并用标题尾部 OCR 识别 β（兼容 `B`；新增 α 行在 β 下方，可按固定顺序 5→ε→δ→γ→β→α 换算；不可见时先向下滚再向上滚，仍无法确定 fail-closed 不点）→ 本任务独立的任务级指定助战或全局助战 → 编队识别 → `auto_battle` 按 `demon_pillar_beta` 沿用 `DemonPillarGammaBattle` 三回合打法（第 3 回合同样固定所罗门宝具 + 支援位奥尔加玛丽 > 一号位奥尔加玛丽 > 其他指令卡分级）→ 2.0 结算并返回。右侧栏独立保存本任务运行次数 1~99 / 无限次数、AP 不足果实（默认黄金果实）、指定助战；无限次数或多次运行时默认连续出击，连续出击 AP 不足自动吃本任务果实后直接进入助战选择页 | 🟡 逻辑 / 选关 / 单测完成，待实机跑通一轮 |
| **体力合成** | `体力合成` | 主界面点行动力「+」→ 行动力回复页 → 兑换青铜树苗 → 数量滑条拖到最大 → 交换 → 关闭弹窗回主界面；AP < 40 或树苗不足时明确失败 | ✅ 实机跑通 |

### 2. 每日任务与魔神柱战设置（任务页右侧栏）

- **副本类别**：经验本 / 材料本 / 量子本；**副本选择**按类别联动（经验本分篇种火、材料本各职阶修炼场与自动项、量子本「打开宝物库之门」）。
- **难度**：初级 / 中级 / 上级 / 超级 / 极级。
- **运行次数**：1~99；`expand_task_queue()` 展开为顺序队列项，每项执行一轮完整流程，同一 entry 某轮失败后跳过后续重复项。
- **AP 不足吃果实**：黄金果实 / 白银果实 / 青铜果实 / 赤铜果实；回复页按果实名称 OCR 定位并滚动查找，一次没补满会继续吃到 AP 足够（最多 10 次）。
- **每日任务 · 指定助战**：从者 / 礼装 / 好友三项均可留空；任务级指定优先，留空时使用「设置 → 助战选择」的全局助战。
- **材料本轮换表**：每日轮换职阶的「周几 → 职阶」对照暂未标定（留空），自动项按「修炼场 + 难度」匹配当天开放项。
- **魔神柱战 · 目标关卡 δ（0.19.1）**：终章 2.0 关卡列表顶部新增了「追忆战 5 / 追忆战 ε」等难度，δ 不再固定是第一行；旧逻辑「取最上方目标行」会错进第一个难度。现由 `agent/flow/demon_pillar.py::choose_delta_row` 对每个可见行标题尾部做难度 OCR：优先直接识别 δ（`δ/Δ`），识别不到时按固定顺序用 ε 的下一行 / γ 的上一行 / 5 的下两行推断；可见行只有 γ/β 等推不出 δ 时向上滚动面板继续找（最多 3 次），仍无法确定则 **fail-closed 不点击** 并交给页面回退，宁可重试也不进错难度。已用 2026-12-26 实机截图验证：三条可见行（5/ε/δ）识别为 `? / ε / δ` 并命中第三行 δ 框 `(779,514,190,19)`。
- **魔神柱战 · 战后「牵绊等级提升」页（0.19.1）**：战斗结算前后若从者牵绊升级，会弹出全屏「牵绊等级提升」页（右上金色大标题 + 底部「请点击游戏界面」，背景是战斗场 HUD）。新增 `agent/battle/end_screens.py::has_bond_levelup`：OCR 标题区 `(400,60,850,220)` 匹配「牵绊等级提升」，或底部提示区 `(420,580,440,120)` 匹配「点击游戏界面」（OCR 会把「请」误读成「清」，所以只匹配后半句）；两端信号任一命中即纳入 `is_new_result_stage`，战斗感知判为 RESULT、`ReturnHome` 点击画面中央 `(640,400)` 跳过，连续多页也会逐帧点过。已用 2026-12-26 实机截图验证 OCR 标题「牵绊等级提升」框 `(488,76,754,159)`、提示「清点击游戏界面」框 `(500,624,274,45)` 稳定命中。
- **魔神柱战 · 补体力收尾（0.19.1）**：`RefillAp` 在点「决定」后不再固定等 1.5s 就点关闭，而是轮询等待「是否执行？」确认弹窗消失，再点「关闭」并验证 `stamina/recover_title_zh.png` 行动力回复页确实退出（未退出最多重试 3 次，仍失败则报错），之后才读 AP；`SelectDemonQuest` 在补体力返回后最多轮询 8 次（约 3.2s）等待关卡行重新出现，修复连续作战 AP 不足回首页补体力时「吃果实成功但回复页没关掉 → 找不到关卡行 → 页面回退」的问题。
- **魔神柱战设置（0.19.5：按任务独立保存）**：`魔神柱战`（δ，`魔神柱-调度`）、`魔神柱战·旋涡γ`（γ，`魔神柱γ-调度`）与 `魔神柱战·阔边帽β`（β，`魔神柱β-调度`）在右侧栏各自保存运行次数 1~99、**无限次数** 与「AP 不足吃」果实（黄金 / 白银 / 青铜 / 赤铜，默认黄金果实），分别存 `config/demon_pillar.json`、`config/demon_pillar_gamma.json` 与 `config/demon_pillar_beta.json`；任务级指定助战同样按 entry 分键存 `config/task_support.json`。勾选「无限次数（手动停止或失败时结束）」后禁用次数输入并保留原有限次数值，开始任务时该任务队列只保留一条「（无限次）」项：GUI `TaskWorker` 循环调用 `runner.run(entry, continuous_next=True)`，每轮更新「第 N 次」标题/日志，直到用户点击停止、触发安全停止或某轮失败；headless CLI 同样循环到 Ctrl+C 或失败。AP < 40 时选关前自动吃指定果实补体力并重读面板确认，补体力失败才报错不点关；运行次数 > 1 / 无限次数时由队列/CLI 为魔神柱任务传 `continuous_next=True`：胜利后在「是否连续进行同一关卡？」弹窗点「连续出击」→ 停在助战选择页 → 下一轮入口 `demon_run_entry`（带 `quest` 参数）直接跳到「助战-选择」并重新登记对应任务的指定助战与固定打法脚本；**连续出击后的补体力改为可选页面（0.19.5，0.19.6 修复识别）**：不再在弹窗阶段根据 AP OCR 预判，而是点「连续出击」后轮询等待——若出现「行动力回复」页（模板 `stamina/recover_title_zh.png` 优先，未命中时用 OCR 读标题「行动力回复」/副标题「消耗道具回复行动力」或多行果实列表兜底；旧模板对新版回复页实测仅 0.43~0.49），就用任务设置的指定果实（默认黄金果实）并确认「决定」，不点回复页底部关闭，继续等待游戏自动进入下一轮助战选择页；若体力足够未出现回复页、直接进入助战选择页，则跳过补体力继续任务；有限次数的最后一轮关闭弹窗回终端首页（支持 Ordeal Call 地图「管理室」按钮）。若同时排了多个任务，建议把魔神柱战放在队列最后。
- **魔神柱战 · 指定助战**：从者 / 礼装 / 好友三项均可留空，任务页右侧栏单独配置并存 `config/task_support.json`（δ / γ / β 按各自 entry 分键，互不影响）；填了任务级优先，留空使用「设置 → 助战选择」全局助战。选择流程与刷量子本一致（先切指定从者职阶列表，再找指定好友的指定从者）。
- **魔神柱战 · 固定打法（δ，`demon_pillar`）**：选关成功后写入 `demon_pillar` 战斗脚本提示，`auto_battle` 消费后走 `agent/battle/demon_pillar_script.py`：① 第 1 回合光之高扬斯卡娅 1 技能 → 3 号位（补 40NP），出卡优先助战奥尔加玛丽蓝>绿>红、其它随意，主要攒到 100NP；② 第 2 回合 3 号位 NP<100% 继续攒 NP，≥100% 时按 12 步固定链执行：3 号位 3 技能 → 光之高扬斯卡娅 2、3 技能给 3 号位 → 御主技能 3 换人（2 号位⇄4 号位）→ 1 号位奥尔加玛丽 2→3→1 技能（对自己）→ 2 号位所罗门 1→2 技能（对自己）→ 3 号位奥尔加玛丽 2→1 技能（对自己）→ 御主技能 1；③ 爆发出卡优先助战奥尔加玛丽红>绿>蓝，组合优先红红绿，其次三红，不主动选宝具卡。手牌归属用 `battle/support_card_tag_zh.png` 识别「+ 助战」标签区分同名双奥尔加玛丽。
- **魔神柱战 · 固定打法（阔边帽β，`demon_pillar_beta`）**：选关成功后写入独立脚本 id `demon_pillar_beta`（便于按 β 任务读取自己的果实/运行配置），`auto_battle` 把它映射到同一个 `DemonPillarGammaBattle`，沿用旋涡 γ 的整套三回合技能链、换人与配卡规则，不另写一套战斗逻辑。
- **魔神柱战 · 固定打法（旋涡γ，`demon_pillar_gamma`）**：选关成功后写入 `demon_pillar_gamma`，`auto_battle` 构造 `agent/battle/demon_pillar_gamma_script.py::DemonPillarGammaBattle`：① 第 1 回合孔明 2 技能 → 出卡攒 3 号位支援奥尔加玛丽 NP（助战蓝>绿>红，不足补齐）；② 第 2 回合固定 12 步：孔明 3 技能 → 孔明 1 技能目标 3 号位（目标动画等待 3 秒）→ 御主换人 2⇄4 → 支援奥尔加玛丽 3 技能 → 2 技能 → 所罗门 1 技能 → 2 技能 → 1 号位奥尔加玛丽 2/3/1 技能 → 支援奥尔加玛丽 1 技能 → 御主技能 1 → 出卡优先支援宝具 + 两张支援红卡（红>蓝>绿，`state.np_charged` 未读到 3 号位满槽时不盲点宝具）；③ 第 3 回合所罗门 3 技能 → 出卡固定使用所罗门宝具卡 + 两张指令卡，优先级「支援位奥尔加玛丽三色卡（红>蓝>绿）> 一号位奥尔加玛丽三色卡（红>蓝>绿）> 其他指令卡（红>蓝>绿）」（`build_turn3_actions` / `_turn3_card_rank`）；不再选支援位奥尔加玛丽宝具卡；非助战手牌归属由 `agent/vision/command_card.py::CommandCardLibrary` 用 `assets/resource/base/image/CommandCards/<从者ID>/card_servant_*.png` 透明立绘做 SIFT 匹配写入 `Card.owner_sid`（仅第 3 回合注入，魔神柱 γ/β 候选为 `4000100` 奥尔加玛丽与 `2801200` 所罗门；阈值 `MIN_SCORE=0.04`、`MIN_MARGIN=0.015`、`MIN_GOOD=8`，不确定时 fail-closed 留空并按其他处理；助战卡凭标签跳过头像匹配）；④ 第 4 回合起直接出卡，能凑三红时三红优先（`select_cleanup_slots`），否则回退旧 `select_burst_slots`；⑤ `hand.selected_card_slots` 扩展识别上方宝具卡选中标签并返回 `10+slot` token，runtime 取消选中时调用 `select_np`，避免选了支援宝具却被 OCR 判不足 3 张反复取消重选。
  - **技能动画等待（0.18.1 / 0.18.2）**：`Action` 新增 `delay_s`，光之高扬斯卡娅 2 技能标记 `3.0s`；runtime 在 `TARGET_SELECT` 点完 3 号位目标后再等待该时长，避免紧接着的 3 技能点击被慢动画吞掉。另在等待「请选择对象」遮罩期间（画面仍被误判成技能阶段）禁止抢点下一步技能（最多额外等 4 轮，约 2.8s），防止 3 技能被提前吞掉后 `done_skills` 却已步进。0.18.2 补上 3 技能的 `3.0s` 动画等待（否则换人菜单/御主技能 3 的点击落在 3 技能动画里被吞，导致 2⇄4 没有互换），并把御主技能面板等待 `MENU_SETTLE_S` 从 0.45s 放宽到 0.8s、换人界面等待 `ORDER_CHANGE_OPEN_S` 从 1.2s 放宽到 1.5s。
  - **连续作战直接进战斗（0.18.2）**：`select_support._is_battle_screen` 之前多传了 `TemplateLibrary.match(..., threshold=0.98)`（`match()` 不支持该关键字，阈值已由模板自带），抛出的 `TypeError` 被 `except Exception` 吞掉导致永远判不中战斗画面；选完助战后实际已进入战斗，却被判 45s 未落地并触发页面回退，表现为卡死在关卡首轮。现已去掉多余 `threshold` 参数，并用真实 `TemplateLibrary` + 战斗夹具加回归测试。
  - **编制限制弹窗（0.18.1）**：进入未通关关卡时，队伍确认页会弹「编制限制（在本关卡中，可最多选择6骑冠位从者进行编队）」；`agent/flow/formation_popup.py` 对弹窗区域做 OCR，同时命中标题关键词与「关闭」按钮文本才点击按钮中心（不硬写点位，认不出不点），`select_support` 在选完助战返回队伍确认页后先处理该弹窗，再做编队页/助战位校验；连续作战落地等待循环每 2 秒也检查一次。

### 3. 助战选择

- **全局助战**（设置页）：职阶筛选、可搜索从者下拉、指定礼装、好友名、职阶兜底、来源（好友/客将/任意）。
- **任务级助战**（每日任务 / 刷量子本 / 魔神柱战右侧栏）：可单独指定从者、礼装、好友，仅对对应任务生效。
- **选择流程**：
  1. 由指定从者 ID 查 `ServantIndex` 推导职阶（如 `704700 → Berserker`、`504500 → Caster`，能区分同名不同职阶）；
  2. 先点助战页「返回」下方那排**可选择的职阶筛选**按钮（不是左上角「敌人的职阶倾向」）切到对应职阶列表；
  3. 从第一屏向下 OCR 扫描整列（滚动上限 80 屏，条目重复/空屏自动判到底），优先匹配「指定好友的指定从者」；
  4. 整列没找到时点「列表更新」按钮 → OCR 校验确认弹窗 → 点「是」刷新列表并回到顶部重扫，**最多刷新 3 次**；仍找不到才依次走全局助战 / 职阶 / 客将 / 任意兜底；
  5. 好友名识别取条目最上方一行御主名（避免把紧贴「从者」标签的「御主留言」误当好友名）；选中后三重确认已回编队页并填入助战位。

### 4. 战斗与编队

- 编队 6 格从者/礼装识别、助战位定位（按「+助战」标记所在格判定，不写死格位）；助战选择完成后把**实际检测到的助战格**与**精确从者 ID**写入编队识别提示，同名多职阶从者（如 Caster/Berserker 阿尔托莉雅·卡斯特）不会被错误职阶覆盖；ORB 低置信/漏识别时对同一候选集懒加载 SIFT 二次匹配（修复陈宫等低纹理卡面漏识）。
- 战斗方案：优先执行 Chaldea / 本地方案（`assets/schema/battle_plan.schema.json`），无方案时走启发式；3T 编队校验；技能优先级配置；换人（order change）动作已实现。
- 魔神柱战固定打法：选关成功后按任务规格写入 `demon_pillar`（δ，两回合）或 `demon_pillar_gamma`（旋涡γ，三回合）脚本提示，`auto_battle` 取一次即清空（其它任务的选关动作也会先清空，避免串用）；脚本按 `done_skills` 逐步下发技能/换人/御主技能，出卡阶段按手牌 OCR + 助战标签选择 3 张指令卡（旋涡γ/阔边帽β 第 2 回合另按 `np_charged` 选支援宝具卡；第 3 回合固定所罗门宝具 + `CommandCardLibrary` 识别手牌归属后按「支援位奥尔加玛丽三色卡 > 一号位奥尔加玛丽三色卡 > 其他指令卡」配卡；`selected_card_slots` 能同时识别下排指令卡与上排宝具卡的「行动」选中标签）。
- 感知：阶段指示灯、血量/波次、NP、技能 CD、手牌、宝具卡；战败画面 OCR「战斗不能」早停。
- 安全停止：危险模板硬停 / 未知画面超时软停并落截图；白名单页面放行；支持停止后继续与任务队列暂停。

### 5. 客户端与平台能力

- **PySide6 桌面客户端**：连接设备 / 任务选择（多选、拖动排序、顺序队列）/ 运行日志与实时画面 / 数据资源图鉴 / 设置；窄窗口自适应布局。
- **任务页 UI**：可用任务列表只显示任务名；右侧栏「功能介绍」按钮点击后在中央弹窗按功能要点逐条展示；右侧栏按所选任务显示对应设置。
- **设置页**：常规（区服资源、预览刷新、日志/数据目录、资源热更检查安装）、助战选择、战斗配置、战后好友申请策略。
- **数据资源图鉴**：浏览从者、概念礼装（含技能效果）、指令纹章、道具、魔术礼装、关卡。
- **数据管线**：chaldea → 从者索引；数据资源图鉴；礼装卡面索引；GitHub Actions 每日自动构建/提交/发布。
- **资源热更**：stable / canary 双通道 + rollout 灰度、manifest 多源、sha256、staging、回滚；设置页可检查并安装。
- **无界面模式**：`--headless --selftest`（无设备自检）、`--headless`（设备诊断）、`--headless --task <入口>` 执行任务。
- **页面校验与自动回退**：选关/助战/进本导航入口先过页面识别；失败经「页面回退」回任务起点重来（每任务最多 2 次）。
- **打包分发**：PyInstaller onedir，`console=False`，产物约 642.8 MB，构建后自动运行冻结态自检。

### 6. 智能通关规划（阶段一 MVP 0.20.0 + GUI 预览页 0.21.0 + 实机执行层 0.22.0 + 每日任务接入 0.23.0 + 自动编队 0.24.0）

- **定位**：固定编队 + 已知关卡场景下的离线仿真和多策略候选方案生成；暂不直接点击游戏，不读取实机敌方 Buff 图标。输入是一个 `SmartScenario` JSON（编队从者 ATK/HP/配卡/技能等级/宝具等级与类型、礼装加成、关卡波次/敌人 HP/攻击力、可选固定手牌与随机种子）。
- **仿真范围**：指令卡红/蓝/绿倍率、首卡 Buster 加成、卡位补正、ATK/卡色/宝具/降防 Buff、NP 充能与消耗、技能等级/宝具等级成长、技能冷却、多波次推进、敌方简化反击、CE 初始 NP 与增伤、固定种子发牌；所有伤害/耗时都是**阶段一近似模型**，待实机校准。
- **多策略候选**：一次生成 `fastest` 最速 / `stable` 最稳定 / `fewest_turns` 最少回合 / `low_ops` 低操作 / `balanced` 均衡。不同策略共用同一候选池再按各自目标选优；`stable` 用 0.9x 最低伤害口径搜索并复算 `guaranteed_win`，找不到可行方案时返回告警，不编造方案。
- **方案输出**：`PlanCandidate` 包含回合手牌与动作、预计回合/耗时/操作数、技能/宝具/指令卡次数、最低伤害是否稳定、中文要点 `summary_lines()` 与说明 `notes`；`agent/smart/bridge.py` 可把方案转换为现有 `agent.battle.decider.Action`，供后续接入 `BattleRuntime`。
- **实机执行层（0.22.0，`agent/smart/live.py` + `auto_battle` 挂载点）**：
  - `SmartAdaptiveBattle` 实现 `BattleRuntime` 的 `plan.decide` 协议：技能阶段按所选策略离线候选方案的每回合技能顺序执行（仅回合首次进入技能阶段时按实机 `state.skills` 冻结过滤，重试/回退不漂移）；出卡阶段用 `map_live_hand` 把实机手牌映射为仿真手牌（`owner_sid` + `is_support` 区分同名玩家/助战，无法确定归属即 fail-closed），再用 `choose_attacks_for_hand` 对**当前手牌**枚举 3 张最优排列（`stable` 用 0.9x 最低伤害口径，其余按击杀/伤害推进/存活/少放宝具排序）；用实机 `np_charged` 同步内部 NP（避免盲点未满宝具或漏放已满宝具）；
  - `SmartBattleSelectionStore` 读写 `config/smart_plan_selected.json`（完整场景 + 策略 + 标题，损坏/非法返回 `None`）；「智能通关」页新增「设为当前战斗方案」按钮保存当前选中的候选方案；
  - `auto_battle` 支持新战斗脚本 id `smart_plan`：读取选中方案构造 `SmartAdaptiveBattle`，并按场景编队从者 ID 构建 `CommandCardLibrary` 供 `owner_sid` 识别；未保存方案/归属无法映射/离线无解时整段退回现有通用启发式；
  - **任务入口（0.23.0，实验）**：任务页「每日任务设置」新增「启用智能通关（实验）」勾选（存 `config/daily.json` 的 `smart_plan`）；启用后 `select_daily_quest` 选关前先确认 `config/smart_plan_selected.json` 已有当前方案（缺失明确失败，不浪费 AP），选关成功后写入 `smart_plan` 战斗脚本 id；`auto_battle` 构造 `SmartAdaptiveBattle` 前再校验实机编队识别 `servant_map` 的 1~3 号位与方案编队从者 ID 一致（不一致/缺失/手牌归属无法确定自动回退通用自动战斗）；当前要求场景编队/关卡与每日任务所选副本、实际出战队伍一致。
  - 尚未有独立「智能通关」任务页与专属选关配置（当前通过每日任务勾选触发），仍需后续补账号养成/关卡敌人数据导入与实机敌方 HP/Buff 感知。
- **自动编队搜索（0.24.0，`agent/smart/roster.py`）**：输入 `SmartRoster` JSON（从者池 `members` + 关卡 `quest` + `max_turns/seed/max_parties`，`assets/smart/sample_roster.json` 为演示示例）；启发式按有效 ATK、宝具倍率/类型、技能与礼装增伤/充能、波次敌人数量、色卡集中度对 3 人组合粗评分，取前 `max_parties` 套编队逐队调用 `plan_candidates` 精算（最多 12 套），产出 `RosterOption`（编队场景 + 候选方案 + 粗筛分/理由）；无可行编队时返回告警不编造方案。GUI「智能通关」页和 CLI 自动识别从者池 JSON（含 `members` 不含 `party`），点击候选后可「设为当前战斗方案」把对应编队场景保存给实机脚本。
  - GUI 预览页（0.21.0，左侧导航「智能通关」）：输入/选择 `SmartScenario` JSON 或 `SmartRoster` JSON，选择「全部候选方案」或指定策略，点击「生成方案」后左侧列表显示候选摘要（策略/编队/回合/预计耗时/操作数/最低伤害是否稳定），右侧显示逐回合动作、指标、粗筛理由、假设与策略说明；路径与默认策略自动保存到 `config/smart_plan.json`；可点击「设为当前战斗方案」把当前选中候选/编队写入 `config/smart_plan_selected.json`。仅规划预览，不连接设备、不启动战斗。
  - CLI 自动编队：`python tools/smart_plan.py --roster assets/smart/sample_roster.json --strategy fastest`（打包程序 `--smart-plan <roster.json>` 同样自动识别）。
- **离线 CLI**（不需要设备/不加载 Qt）：
  - 开发环境：`python tools/smart_plan.py --scenario assets/smart/sample_scenario.json`
  - 只看指定策略：`python tools/smart_plan.py --scenario assets/smart/sample_scenario.json --strategy fastest --strategy stable --json`
  - 打包程序：`Trismegistus.exe --smart-plan assets/smart/sample_scenario.json --smart-strategy fastest,stable --json`；窗口化 exe 的 stdout 在某些 PowerShell 捕获方式下不可靠，建议加 `--smart-out report.json` 直接写 UTF-8 报告文件
- **示例场景**：`assets/smart/sample_scenario.json` 是 2 波次演示场景，数值为演示用，不代表游戏实际数据。
- **下一阶段**：智能通关任务选关入口（把 `smart_plan` 战斗脚本 id 接到实际任务）、账号养成/关卡敌人数据导入、实机敌方 HP/Buff 感知与偏差重规划。

### 7. 当前限制

- 未实现主线章节推进（章节 NEXT、剧情跳过、灵脉石续关、关卡计数）。
- 日常子任务（每日一抽、友情十连、种树、礼物盒整理）仅有历史骨架，导航未标定，未挂任务入口。
- 材料本每日轮换职阶表暂未标定。
- 魔神柱战当前固化了两个关卡：Lostbelt No.3「马亚尔·永恒 追忆战 δ」（旧任务，两回合脚本）与 Lostbelt No.4「旋涡·剃刀 追忆战 γ」（0.19.5 新任务，三回合脚本）；若游戏改动区域入口、晶簇排列或列表顺序，需要同步更新 OCR/平移规则。两个固定打法脚本均按各自录制队伍与口述顺序硬编码（δ：1 号位奥尔加玛丽 / 2 号位光之高扬斯卡娅 / 3 号位助战奥尔加玛丽 / 4 号位所罗门；γ：1 号位奥尔加玛丽 / 2 号位诸葛孔明 / 3 号位助战奥尔加玛丽 / 4 号位所罗门，第 2 回合御主换人 2⇄4），换队或技能/站位变化时需同步调整脚本；γ 第 2/3 回合依赖 `np_charged` 读宝具槽，满槽判定失败时不盲点宝具只打指令卡。AP 不足 40 会按各自任务设置自动吃指定果实（默认黄金果实）；运行次数 > 1 / 无限次数时支持连续出击，连续出击后若识别到行动力回复页（模板或 OCR 兜底）则吃任务设置果实后等待自动进入助战选择页（不点回复页关闭）；体力足够未出现回复页则跳过补体力直接继续（无限次数会一直循环到手动停止或失败，建议不要和后续其它任务混排）；尚未实机完整跑消耗 AP 的连续多轮（已用录制帧与单测验证导航、选关、2.0 结算、管理室返回、连续出击弹窗、连续补果实流程与手牌夹具）。
- 敌方感知未完成；御主技能尚未完成；战斗仍为启发式 + 方案混合。
- 智能通关已具备**离线规划核心 + GUI 预览页 + 实机执行适配器 + 每日任务实验性入口 + 从者池自动编队粗筛**（每日任务右栏勾选「启用智能通关」后按已保存方案执行；需方案编队/关卡与实际每日任务一致），尚无独立智能通关任务/专属选关配置、账号养成数据自动导入与实机敌方 HP/Buff 感知；自动编队评分仅用于排序（粗筛 top-K 才精算，不能保证全局最优），伤害/耗时/敌人反击为近似模型，实机使用前需按版本校准。
- 仅 MuMu 12 实机验证；雷电 / 夜神 / 真机未实测。
- 游戏自动化可能违反游戏服务条款，存在账号处罚风险，使用后果自负。

---

## 四、开发进度

### 1. 里程碑

| 里程碑 | 状态 | 说明 |
|---|---|---|
| M0 连通骨架 | ✅ | 探测 / 连接 / 截图 / 打包链路验证；2026-12-19 0.14.5 重打产物并通过冻结态自检 |
| M1 登录与日常 | 🟡 | 冷启动归位可用；已固化为任务「启动游戏」，公告延迟弹出已处理；终章 2.0 魔神柱战刷关已固化为任务（0.16.0），0.17.0 补任务级指定助战与固定两回合打法脚本，0.17.1 修复终章 2.0 助战页新布局读取与停止后继续操作，0.18.0 补魔神柱 AP 自动吃果实、Ordeal Call 管理室回首页与运行次数>1 连续作战，0.18.1 补队伍确认页「编制限制」弹窗关闭与光之高扬斯卡娅二技能后动画等待，0.18.2 修复连续作战直接进战斗的识别失败与三技能动画后换人点击被吞导致的 2⇄4 未互换，0.19.0 新增魔神柱战无限次数运行（任务页复选框 + 队列/CLI 无限循环），0.19.2 修复旧 canary 热更包覆盖内置管线导致连续作战后卡在助战选择页；0.19.3 修复无斜杠 AP OCR 误停补体力与牵绊礼装奖励页点中央开出礼装详情页；0.19.4 修复点攻击进出卡过渡期误放技能导致选卡点击被吞、卡在「已选满 3 张指令卡，等待攻击」超时（过渡期守卫 + OCR 行动标签校验重选）；0.19.5 新增「魔神柱战·旋涡γ」（Lostbelt-No.4 第四个难度）独立任务、固定三回合打法与宝具卡选中校验，并将连续作战 AP 不足改为吃指定果实后直接进入助战选择页；日常子任务导航未标定 |
| M2 战斗引擎 | 🟡 | 3T 编队校验、感知/决策/执行闭环、战败 OCR 早停、换人动作已实现；0.20.0 新增智能通关阶段一离线仿真/多策略规划核心与 CLI，0.21.0 新增「智能通关」GUI 规划预览页与配置持久化，0.22.0 新增智能通关实机执行适配器（固定技能计划 + 实机手牌自适应出卡 + 自动兜底）与选中方案存储、auto_battle `smart_plan` 挂载点，0.23.0 每日任务右侧栏可勾选「启用智能通关（实验）」接入任务入口并校验方案存在/编队一致，0.24.0 新增从者池自动编队搜索（粗筛 top-K 编队 + 逐队精算，GUI/CLI 支持示例从者池 JSON）；独立智能通关任务、敌方感知、御主技能、偏差重规划待补 |
| M2.5 资源热更 | ✅ | 客户端 + stable/canary + rollout 灰度；GitHub Actions 自动发布已跑通 |
| M3 主线推进 | 🔴 | 无章节 NEXT / 剧情 / 关卡计数 / 灵脉石 |
| M4 数据管线 | ✅ | 从者索引（477 名 / 15 职阶）、图鉴（5850 条 / 6 类）、礼装卡面索引（2757 件）；每日自动构建发布 |
| M5 GUI 与发布 | ✅ | PySide6 客户端、UI 优化、图鉴、设置页、热更；PyInstaller 打包与实机启动验证 |
| M6 稳定性与多服 | ⬜ | 未开始（区服资源切换已具备基础） |

### 2. 版本进展（近期）

| 版本 | 主要变更 |
|---|---|
| **0.24.0** | 新增智能通关从者池自动编队搜索：① `agent/smart/roster.py` 新增 `SmartRoster`（`members` 从者池 + `quest` + `max_turns/seed/max_parties`，3~30 名校验、JSON 往返）、`_member_static_score` / `_party_heuristic`（按有效 ATK、宝具倍率/类型、技能与礼装增伤/充能、波次敌人数量 AOE/单体适配、全队充能、主色卡集中度粗评分）、`plan_roster`（3 人组合粗筛 top-`max_parties`（≤12）→ 逐队调用 `plan_candidates` 精算 → `RosterReport`/`RosterOption`，按策略顺序+粗筛分排序，无解给告警）、`format_roster_option` / `format_roster_report`、`looks_like_roster`；② `assets/smart/sample_roster.json` 演示从者池（示例场景 3 人 + 2 名演示从者）；③ `tools/smart_plan.py` 新增 `--roster` 与 `--max-parties`（与 `--scenario` 互斥），`app/main.py --smart-plan` 自动识别从者池 JSON 并输出/写入 `--smart-out`；④ 「智能通关」GUI 页自动识别从者池 JSON，候选列表显示编队+策略+指标，详情展示编队/粗筛理由/方案详情，选中后可「设为当前战斗方案」保存对应 3 人编队场景；⑤ 新增 `tests/test_smart_roster.py` 5 条测试（示例往返/校验、槽位重排、非法池拒绝、多编队规划/格式化/JSON、CLI 与 app.main 输出）并扩展 `test_smart_page.py` 1 条 GUI 从者池测试；全量 882 条测试通过（1 跳过），`validate_pipeline --strict` 0 error；版本号 0.24.0 |
| **0.23.0** | 每日任务接入智能通关实验入口：① `agent/flow/daily_config.py` `DailyQuestConfig` 新增 `smart_plan`（默认 False，JSON 兼容布尔/字符串归一，`normalize_bool_flag`；`describe()` 追加「战斗：智能通关（实验）」）；② GUI 任务页「每日任务设置」新增「启用智能通关（实验）」复选框（自动保存/回填，附提示需先在「智能通关」页设为当前战斗方案且方案编队须与实机编队一致）；③ `agent/custom/select_daily.py` 启用时选关前调用 `SmartBattleSelectionStore().load()` 校验已保存方案（缺失明确失败不浪费 AP），选关成功后调用 `context.set_battle_script("smart_plan")` 登记战斗脚本；④ `agent/custom/auto_battle.py` 新增 `smart_team_matches(scenario, servant_map)`：构造 `SmartAdaptiveBattle` 前校验实机编队 1~3 号位从者 ID 与方案编队一致（缺失/不一致回退通用自动战斗并记日志），避免方案槽位点错人；⑤ 补测试：`test_daily_config.py` 新增启用智能通关校验方案存在/写入脚本 id/未启用不串用 1 条，`test_smart_live.py` 新增编队一致性 1 条，`test_window.py` 扩展每日设置自动保存/回填含智能开关；全量 876 条测试通过（1 跳过），`validate_pipeline --strict` 0 error；版本号 0.23.0 |
| **0.22.0** | 新增智能通关实机执行层与选中方案管理：① `agent/smart/live.py` 新增 `SmartAdaptiveBattle`（实现 `BattleRuntime` 的 plan 协议：技能阶段按离线候选方案每回合技能序列执行，并在首次进入技能阶段按实机 `state.skills` 冻结过滤可用技能，重试/回退不漂移；出卡阶段对实机手牌实时枚举最优 3 张动作；用实机 `np_charged` 同步内部 NP；离线无解、离线方案未覆盖回合、手牌归属无法映射/状态非法时整段退回通用启发式，绝不盲点或卡死）与 `map_live_hand`（要求每张卡 `owner_sid` 可匹配编队且卡色有效；同名玩家/助战靠 `PartyMember.is_support` + `Card.is_support` 唯一区分，否则 fail-closed）；② `agent/smart/search.py` 新增 `choose_attacks_for_hand`：对当前手牌 + 可用宝具做 3 张排列枚举，按击杀/存活/伤害推进/少放宝具评分（`stable` 用 0.9x 最低伤害口径）；③ `models.py` `PartyMember` 新增 `is_support`（JSON 往返兼容，示例场景三号位标记助战）；④ `config.py` 新增 `SmartBattleSelectionStore`（`config/smart_plan_selected.json` 保存完整场景+策略+标题，损坏/非法返回 `None`），「智能通关」页新增「设为当前战斗方案」按钮；⑤ `auto_battle` 支持战斗脚本 id `smart_plan`：读取选中方案构造 `SmartAdaptiveBattle` 并按场景编队从者构建 `CommandCardLibrary`（未保存方案/异常回退通用自动战斗），等待后续任务选关入口写入脚本 id；⑥ 新增 `tests/test_smart_live.py` 7 条测试（同名助战映射、缺失归属/非法卡色 fail-closed、无标记歧义拒绝、技能链与实机手牌自适应出卡/重试幂等/回合续接、手牌不可映射回退通用启发式、选择存储往返与损坏回退）并在 `test_smart_page.py` 补 1 条「设为当前战斗方案」测试；全量 874 条测试通过（1 跳过），`validate_pipeline --strict` 0 error；版本号 0.22.0 |
| **0.21.0** | 新增「智能通关」GUI 规划预览页：① `app/smart_page.py::SmartPlanPage` 接入主窗口左侧导航第 5 项「智能通关」，可输入/选择 `SmartScenario` JSON，选择「全部候选方案」或单个策略，点击「生成方案」后左侧列出候选摘要（策略/回合/预计耗时/操作数/最低伤害是否稳定），右侧用 `format_candidate` 展示逐回合动作、指标、假设与说明；读取/规划失败只在页面状态栏提示不弹阻塞窗口，不连接设备/不操作游戏；② `agent/smart/config.py` 新增 `SmartPlanConfigStore`（`config/smart_plan.json` 原子写入，保存最近场景路径与默认策略，兼容非法/损坏配置回退默认，支持中文策略名归一），页面首次打开自动回填配置或内置示例场景；③ `app/window.py` 导航与内容栈新增智能通关页；④ 新增 `tests/test_smart_page.py` 6 条测试（配置往返/损坏回退、页面全候选生成/详情联动、单策略筛选与配置保存、无效场景错误提示、主窗口无设备暴露页面），全量 866 条测试通过（1 跳过），`validate_pipeline --strict` 0 error；仍为离线预览，未接实机战斗；版本号 0.21.0 |
| **0.20.0** | 新增「智能通关」阶段一离线规划核心与多策略候选方案（`agent/smart/` + CLI）：① `models.py` 定义 `SmartScenario`（编队/练度/礼装/关卡/手牌/seed）、`ServantProfile`（ATK/HP/配卡/NP 类型/宝具倍率/技能）、`SkillSpec` 与 `Effect`（atk_up/card_up/np_damage_up/np_charge/def_down，支持技能等级 `per_level`）、`CraftEssenceSpec`、`EnemySpec`/`WaveSpec`/`QuestSpec`、`SmartAction`/`PlanTurn`/`PlanCandidate`/`PlanMetrics`/`PlanningReport`、`Strategy`（fastest/stable/fewest_turns/low_ops/balanced）与 JSON 往返；② `simulator.py::BattleSimulator` 实现确定性近似仿真：红/蓝/绿卡倍率、首卡 Buster 加成、卡位补正、ATK/卡色/宝具/降防 Buff、技能冷却、NP 充能/消耗与宝具等级倍率、多波次推进、敌方简化反击与 CE 初始 NP/增伤；支持 `damage_scale=0.9` 最低伤害独立复算；③ `search.py::SmartPlanner` 使用技能 Beam + 手牌/宝具 3 张排列枚举的跨回合 Beam 搜索，一次候选池产出多策略排序（最速按预计耗时、最稳定按最低伤害保证与回合、最少回合、低操作按操作数、均衡综合），无解时返回可读告警；④ `bridge.py` 可把方案转换为现有 `decider.Action` 并输出中文报告；`tools/smart_plan.py` 与 `app/main.py --smart-plan`（可打包执行，不依赖设备/Qt）提供离线 CLI，并附 `assets/smart/sample_scenario.json` 示例；⑤ 新增 `tests/test_smart_battle.py` 11 条回归测试（模型/JSON 校验、伤害与 Buff/技能等级、CE 初始 NP/宝具等级/辅助宝具拒绝、技能冷却、波次/敌方反击、多策略取舍场景、无解告警、CLI 输出与无设备入口）；阶段一只做离线核心，未接入 GUI/实机战斗与敌方 Buff 感知；全量测试通过（1 条跳过），`validate_pipeline --strict` 0 error；版本号 0.20.0 |
| **0.19.10** | 调整魔神柱战旋涡γ / 阔边帽β第 3 回合出卡规则并新增手牌从者归属识别：① `build_turn3_actions` 改为「固定使用所罗门宝具卡（2 号位满槽时）+ 两张指令卡」：指令卡优先级为「支援位奥尔加玛丽三色卡（红>蓝>绿）> 一号位奥尔加玛丽三色卡（红>蓝>绿）> 其他指令卡（红>蓝>绿）」；不再选支援位奥尔加玛丽宝具卡，也不再把其他宝具卡插进配卡（所罗门宝具未满/OCR 读不到满槽时不盲点，直接按优先级补 3 张指令卡）；② 新增 `agent/vision/command_card.py::CommandCardLibrary`：利用仓库已内置但此前未使用的 `assets/resource/base/image/CommandCards/<从者ID>/card_servant_*.png` 透明立绘做 SIFT 特征匹配，把手牌归属写入 `Card.owner_sid`（候选 `4000100` 奥尔加玛丽 / `2801200` 所罗门；阈值 `MIN_SCORE=0.04`、`MIN_MARGIN=0.015`、`MIN_GOOD=8`，归属不确定 fail-closed 留空归入「其他」）；③ `hand.read_hand` 新增可选 `owner_library`，仅对非助战且卡色有效的牌做归属识别（助战卡凭「+ 助战」标签跳过）；`perceive` / `BattleRuntime` / `auto_battle` / `context.get_command_card_library()` 接线，仅魔神柱 γ/β 注入且 runtime 只在第 3 回合调用（其余回合/其他战斗零开销；未注入 `Card.owner_sid` 始终为空）；④ 新增实机第三回合截图夹具 `13_turn3_selected.jpg`（槽位 0/2/3 所罗门、槽位 1 奥尔加玛丽、槽位 4 被行动三遮挡 fail-closed）与 `tests/test_command_card_owner.py` 6 条测试，更新 `tests/test_demon_pillar_gamma.py` 第 3 回合 7 条回归测试（支援宝具不选、三级归属优先级、卡色排序、未知归属回退、decide 全链路）；全量 849 条测试通过（1 跳过），`validate_pipeline --strict` 0 error；版本号 0.19.10 |
| **0.19.9** | 新增独立任务「魔神柱战·阔边帽β」（终章 2.0 Lostbelt-No.2「阔边帽·默示录 追忆战 β」，第五个难度，沿用旋涡γ战斗）：① `demon_tasks.py` 新增 `SPEC_BETA` / `TASK_ENTRY_BETA="魔神柱β-调度"`（标题关键词兼容「阔边帽/国边/默示录」、`difficulty="beta"`、独立配置 `config/demon_pillar_beta.json` 与独立脚本 id `demon_pillar_beta`），`SPECS` 扩为 δ/γ/β；② `demon_pillar.py` 新增 `_merge_line_items` 合并同一行被 OCR 拆开的相邻文字框（实机截图 β 行 OCR 为「阔边帽」+「·默示录追忆战β」两框，不合并会匹配不到目标行），难度分类/行序补上 `α`（5→ε→δ→γ→β→α）并支持 β 行后缀读不出时按下方 α 的上一行推断；Lostbelt-No.2 复用实测平移序列并在标签被左边缘裁切时追加向右拖动；③ `demon_pillar_gamma_script.py` 新增 `BATTLE_SCRIPT_DEMON_PILLAR_BETA`，`auto_battle` 把 `demon_pillar_beta` 映射到同一个 `DemonPillarGammaBattle`（沿用旋涡γ三回合技能链/换人/配卡，且 `spec_for_battle_script` 能按 β 独立读配置）；④ 新增 `assets/resource/base/pipeline/86_demon_pillar_beta.json`、`interface.json` 第 8 个任务（版本 0.19.9）、`page_gate` 回退映射、任务级助战 β 标签、GUI 独立 β 配置存储；⑤ 新增 `tests/test_demon_pillar_beta.py` 9 条回归测试（含用户实机截图 OCR 拆框合并、β/α 难度换算、Lostbelt-No.2 裁切平移、cfg/队列/GUI 隔离、接口与脚本映射），并用实机截图实际 OCR 验证选关链路选中 β 行；全量 838 条测试通过（1 跳过），`validate_pipeline --strict` 0 error |
| **0.19.8** | 修复满羁绊解锁专属概念礼装后收尾卡死（2026-12-26 20:41 第 11 次旋涡γ）：实机日志显示战斗结束后 `ReturnHome` 连续 20 步「画面未识别，不点击」，停在「概念礼装详情页」（礼装名如「回归王之伟业」、左上角「关闭」、页签「能力 / 详细信息」、下方「持有技能」），随后 pipeline `收尾-战利品页 / 收尾-点返回 / 收尾-调度` 全部未命中导致任务失败。修复：① `agent/battle/end_screens.py` 新增 `concept_essence_close_point`：用页面固定结构「能力」+「详细信息」页签 +「持有技能」标签识别概念礼装详情页（不依赖会随从者变化的礼装名/技能文本），优先点击左上角「关闭」OCR 框中心（兼容低清预览把「关闭」误读成「美间」，取左上角文字框中心；完全读不出文字时退回安全点 `CE_DETAIL_CLOSE_SAFE_POINT=(70,30)`），绝不点画面中央；② `ReturnHome._decide` 在 `back` 分支后新增可选分支 `concept_essence_close`，识别到礼装详情页即点关闭，识别不到返回 None 直接跳过，不等待不阻塞正常收尾（非每场结算都会出现）；③ 新增 `test_concept_essence_detail_page_is_closed_when_present` 回归测试（用实机预览 OCR 结果验证识别/点击/缺结构不误判/收尾闭环），全量 829 条测试通过（1 跳过），`validate_pipeline --strict` 0 error；版本号 0.19.8 |
| **0.19.7** | 修复 0.19.6 实机「魔神柱战·旋涡γ」第一回合孔明 2 技能未释放、第二回合直接换人的问题：**根因是技能点击被战斗入场/回合转场动画吞掉，runtime 却已无条件 `done_skills += 1`**（19:32 日志：19:32:03 下发 `skill@2#2`，19:32:06 即 `open_cards`；第二回合同理会导致孔明 3 技能 / 1 技能被跳过直到换人）。修复：① `BattleRuntime` 新增点击生效校验——每个从者技能点击后记录 `pending_skill`，下一帧若仍为 SKILL 阶段且 `state.skills` 显示该技能仍可用（未进 CD），判定点击被吞并回退 `done_skills`，延时后重新下发同一技能，直到该技能进入冷却/动画；最多重试 6 次（防感知异常死循环）并记录 `skill_retry` / `wait_skill_confirm` / `skill_confirm_giveup` 事件；② 无目标技能给 1 帧（0.5s）宽限再判定，带目标技能（如孔明 1 技能→支援位奥尔加玛丽）保留「请选择对象」遮罩等待守卫，遮罩超时后若技能仍可用同样判定点击被吞并重试，不会跳过它去换人；③ 新增 `tests/test_battle_skill_confirm_retry.py` 2 条回归测试（第一回合无目标技能被吞重试到 CD 才出卡；第二回合目标技能被吞先重试并选目标再放后续技能），全量 828 条测试通过（1 跳过），`validate_pipeline --strict` 0 error；版本号 0.19.7 |
| **0.19.6** | 修复 0.19.5 实机旋涡γ连续作战问题并完善第 3 回合配卡：① **第三回合出卡完整优先级**——`build_turn3_actions` 统一按「支援位奥尔加玛丽宝具卡 > 支援位奥尔加玛丽指令卡（红>蓝>绿）> 其他宝具卡（1 号位奥尔加玛丽优先，其余按槽位）> 其他指令卡（红>蓝>绿）」依次取 3 张，只有 `np_charged` 读到的槽位才生成宝具 Action；② **连续作战补体力页识别修复**——实机截图显示点击连续出击 AP 不足后新版「行动力回复」页（标题 + 副标题「消耗道具回复行动力」）与旧模板 `stamina/recover_title_zh.png` 不匹配（实测仅 0.43~0.49），导致 `ReturnHome` 轮询超时后卡在行动力回复页，随后 `收尾-调度` 全节点未命中；新增 `refill_ap.detect_recover_page`：模板优先 + OCR 标题/副标题（兼容「消耗通具回量行动力」等误读）+ 多行果实列表兜底，`RefillAp._recover_open` 与 `ReturnHome._is_recover_page` 共用；③ **补体力改为可选页面处理**——连续出击弹窗阶段不再依赖 AP OCR 预判，点击「连续出击」后轮询等待：识别到行动力回复页就用任务设置的果实（默认黄金果实）补体力，确认后不点回复页关闭、直接等待助战选择页；若体力足够未出现回复页（直接进助战页）则跳过补体力继续任务；`ReturnHome` 新增 `recover_refill` 分支，即使后续帧才渲染出回复页也能接管；④ 新增/更新回归测试（第 3 回合 4 组优先级用例、回复页 OCR 标题/副标题/果实列表兜底与无回复页跳过、连续作战模板不命中仍能补体力），全量 826 条测试通过（1 跳过），`validate_pipeline --strict` 0 error；版本号 0.19.6 |
| **0.19.5** | 固化终章 2.0「旋涡·剃刀 追忆战 γ」并改进连续作战补体力：① 新增任务规格注册表 `agent/flow/demon_tasks.py`（δ / γ 的入口、Lostbelt 编号、标题关键词、难度、战斗脚本与配置文件），`demon_pillar.py` 泛化为 `find_lostbelt_label` / `find_target_rows(spec)` / `choose_target_row`，支持 `Lostbelt-No.4` 标签（兼容 `Deit-No.4` 残片，标签左缘被裁切时继续向右平移，旧 4 段后追加 2 段）、「旋涡/剃刀 + 追忆战」标题筛选、γ 难度 OCR（兼容 `Y`）与 5→ε→δ→γ→β 换算、γ 不可见时先向下滚再向上滚；② 新增 `agent/battle/demon_pillar_gamma_script.py` 固定三回合打法：回合1 孔明 2 技能+助战蓝>绿>红攒 NP；回合2 固定 12 步技能链（孔明 3 技→孔明 1 技目标 3 号位延迟 3s→御主换人 2⇄4→支援奥尔加玛丽 3/2 技→所罗门 1/2 技→1 号位奥尔加玛丽 2/3/1 技→支援奥尔加玛丽 1 技→御主 1 技）→ 支援宝具+两张支援红卡；回合3 所罗门 3 技→支援宝具+支援红>蓝>绿；回合4起三红优先回退旧配卡；③ `hand.selected_card_slots` 扩展识别宝具卡选中标签并返回 `10+slot` token，runtime 取消选中时调用 `select_np`；④ 连续作战 AP 不足改为点连续出击→行动力回复页→`RefillAp.use_on_open_recover_page` 选指定果实并确认（不点关闭）→等待游戏自动进入助战选择页，`auto_battle` 按当前魔神柱任务配置注入果实与 swipe，更新 `ReturnHome` 状态机与测试；⑤ 多魔神柱任务接入：`DemonPillarConfigStore(entry=...)` 按入口分文件（δ：`config/demon_pillar.json`，γ：`config/demon_pillar_gamma.json`），GUI 任务页按所选任务显示/保存各自运行次数、无限次数、果实与指定助战，`expand_task_queue(..., demon_configs=...)` / TaskWorker / headless / daily_config / page_gate 全部支持 γ；⑥ 新增 `assets/resource/base/pipeline/85_demon_pillar_gamma.json`（入口 `魔神柱γ-调度`，Custom Action 传 `{"quest":"gamma"}`）与 `interface.json` 新任务「魔神柱战·旋涡γ」，版本号 0.19.5；⑦ 新增 `tests/test_demon_pillar_gamma.py` 19 条回归测试并更新连续作战/选卡测试，全量 824 条测试通过（1 跳过），`validate_pipeline --strict` 0 error |
| **0.19.4** | 修复 2026-12-26 11:32 第 28 次魔神柱战战斗超时（`timeout（2 回合）超过 40 回合（步数保护 1200）`，卡在出卡界面「已选满 3 张指令卡，等待攻击」）：**根因是点「攻击」进出卡的过渡期误放技能 + 选卡点击被吞后无校验**——日志显示第 2 回合 `11:24:24` 先下发 `open_cards`（点攻击进出卡），下一帧 `11:24:25` 画面仍判 SKILL 且 NP 恰被读成 100%，脚本立刻切入爆发链放 `skill@3#3`；随后 `11:24:26` 出卡界面出现，3 次选卡点击（`card@slot1,card@slot3,card@slot2`）落在入场动画上全被吞，但 runtime 的 `done_cards` 仍按 `len(plan.actions)` 记成 3，之后每帧只打印「已选满 3 张指令卡，等待攻击」直到 1200 步超时（实机截图 OCR 出卡画面无任何「行动一/二/三」标签，0 张选中）。修复：① `BattleRuntime` 新增 `_opening_cards` 守卫：点「攻击」后最多等 3 帧 × 0.6s 让画面切到 CARD，过渡期间禁止下发技能/重复出卡（点攻击被吞掉的场景等待超时后照常重试）；② `hand.py` 新增 `selected_card_slots(frame, ocr)`：用 OCR 识别卡面「行动一/二/三」标签并按框中心 x 归到最近手牌槽位；③ 选满 3 张后若仍停在 CARD 超过 6 帧宽限，OCR 校验真实选中状态：0 张选中直接重置 `done_cards=0` 并同帧重选 3 张；仅 1~2 张选中先点已选卡取消再重选；3 张已选中（只是演出慢）或 OCR 不可用则继续等待；④ 新增 4 条回归测试（过渡期禁止技能、0 张选中重选、部分选中取消重选、行动标签槽位解析），全量 805 条测试通过（1 跳过），`validate_pipeline --strict` 0 error；版本号 0.19.4 |
| **0.19.3** | 修复 2026-12-26 凌晨/早上两次实机失败：① **05:50 第 80 次补体力误停**——`SelectDemonQuest` 用窄 ROI `(165,645,180,48)` 读到 `行动力27/140` 判定 AP 不足，但 `RefillAp.read_ap` 只读每日任务宽 ROI `(180,645,240,55)`，实机 OCR 把它读成「行动力27140」（丢斜杠）并混入右侧噪声块 `0/9`，`parse_ap` 拼接文本后匹配到非法 `400/9` 返回 None，导致「读不到当前行动力，拒绝补体力」连续 3 次页面回退后任务失败。修复：`daily_roi.parse_ap` 改为逐块解析（不再拼接噪声块），并支持带「行动力」前缀的无斜杠读数唯一还原（`27140`→`27/140`、`176140`→`176/140`；有歧义或无合法切分仍 fail-closed）；新增 `ROI_AP_NARROW=(165,645,180,48)` 作为宽 ROI 后的第二兜底，`RefillAp.read_ap` 改走 `daily_roi.read_ap` 的「宽 ROI → 左侧窄 ROI → 纯数字窄 ROI」三级兜底；② **07:30 第 13 次战后卡在概念礼装详情页**——本次牵绊升级同时奖励牵绊礼装「已成过去的观星之证」，`ReturnHome` 把「牵绊等级提升」页当成普通结算画面点中央 `(640,400)`，恰好点到页面中央的礼装卡面打开详情页；且标题 OCR 把「绊」读成「继」（「牵继等级提升」）。修复：`end_screens.py` 新增 `bond_levelup_tap_point`：优先点底部提示「请点击游戏界面」OCR 框中心（认「点击游戏」核心词，兼容 请→清 / 界面→思面 误读），只认出容错标题时退到底部安全点 `BOND_LEVELUP_SAFE_TAP=(640,648)`，绝不点画面中央；标题匹配兼容「牵继/絆」等误读；`ReturnHome._decide` 在通用 `is_new_result_stage` 之前先走 `bond_levelup` 专用分支；③ 新增/更新回归测试（无斜杠 AP 解析与歧义 fail-closed、宽 ROI 丢斜杠补体力、三级 ROI 兜底、牵绊礼装奖励页点提示不点卡面、标题误读容错），全量 801 条测试通过（1 跳过），`validate_pipeline --strict` 0 error；版本号 0.19.3 |
| **0.19.2** | 修复 0.19.1 实机连续作战后卡在助战选择页：**根因是过期热更包覆盖内置管线**——本机 canary 热更包 `resource_version=202612251129`（`update/canary` 分支仍停在 0.18.0 之前）把随 0.19.1 打包的内置 `assets/resource/base/pipeline/40_return_home.json` 覆盖成了没有 0.18.0 新增节点「收尾-连续待续」的旧版本；连续作战选完「连续出击」进入助战选择页后，`收尾-调度` 的 `next` 只剩 5 个旧分支，20 次轮询（`max_hit: 20`）全部未命中，20 秒后整任务失败，画面停在助战选择页（MaaFW 日志已核实 `收尾-调度` 的 next 列表缺失「收尾-连续待续」，当前助战页模板实测可 0.995 命中）。修复：① `ResourceUpdater.check` 增加版本防线：远端清单 `resource_version` ≤ `max(本机已安装热更版本, 安装包内置 update/manifest.json 基线版本)` 时拒绝应用（`eligible` 保持按灰度计算、`changed=[]`），旧清单不能再把内置新管线/模板降级覆盖；② 重建内置离线基线 `update/manifest.json` 及离线副本（`--version 202612260140 --min-app-version 0.19.2`，高于旧 canary 清单），配合启动时 `cleanup_stale_hot_overlay` 清理旧热更 overlay；③ 新增回归测试 `test_old_remote_manifest_rejected_by_bundled_baseline_and_state`（覆盖内置基线拦截、本机已安装更高版本拦截、新版本放行），全量 799 条测试通过（1 跳过），`validate_pipeline --strict` 0 error；版本号 0.19.2 |
| **0.19.1** | 修复 0.19.0 实机反馈的问题并补战后提示画面：① **连续作战后补体力卡住**：连续作战 AP<40 时回首页，下一轮选关前 `RefillAp` 吃果实后固定 1.5s 就点「关闭」，若使用动画/卡顿未结束，关闭点击被吞，行动力回复页留在屏幕上；但背景 AP 已更新，`read_ap` 仍读到 168 误判成功，随后 `SelectDemonQuest` 找不到关卡行并触发页面回退（日志 `补体力后找不到关卡行`）。现 `RefillAp` 点决定后轮询等待「是否执行？」确认弹窗消失（最多 10 次×0.35s），点关闭后验证 `stamina/recover_title_zh.png` 已不命中（未关闭最多重试 3 次，仍失败则报错），确认退出后再读 AP；`SelectDemonQuest` 补体力后最多轮询 8 次（0.4s 间隔）等待关卡面板恢复；② **关卡难度默认错选第一个难度**：列表顶部新增追忆战 5 / ε，旧逻辑取最上方目标行会点错；新增 `difficulty_suffix` / `classify_difficulty_text` / `classify_row_difficulty` / `choose_delta_row`：对每个可见行标题尾部裁 90/80px 做难度 OCR（非对称留白 6/8px 稳定读出 δ；δ 直接命中，否则按 ε 下一行 / γ 上一行 / 5 下两行推断，多行全读不出后缀则 fail-closed 不盲点），可见行推不出 δ 时向上滚动列表最多 3 次（需 `select_demon_quest` 传 `swipe`），仍无法确定返回失败拒绝进错难度；实机截图验证 5/ε/δ 三行命中 δ 行 `(779,514,190,19)`；③ 新增/更新回归测试共 8 条（补体力关闭重试、难度后缀分类、新列表选 δ、ε 推断、向上滚动、歧义 fail-closed、补体力后轮询等待、牵绊等级提升页跳过），全量 798 条测试通过（1 跳过），`validate_pipeline --strict` 0 error；④ **战后「牵绊等级提升」页卡住**：`end_screens.has_bond_levelup` 通过标题区 OCR「牵绊等级提升」或底部提示区「点击游戏界面」（兼容 OCR 把「请」读成「清」）识别该全屏页，并入 `is_new_result_stage`，战斗感知判 RESULT、收尾器点中央跳过（实机截图 OCR 已复核）；版本号 0.19.1 |
| **0.19.0** | 新增「魔神柱战」无限次数运行：① `DemonPillarConfig` 增加 `infinite`（持久化到 `config/demon_pillar.json`，兼容无该字段的旧配置），`describe()` 显示「运行 无限次（手动停止）」；新增 `is_infinite_for_entry` / `is_infinite_queue_label` 与队列后缀 `（无限次）`；② 任务页右侧栏「魔神柱战设置」新增「无限次数（手动停止或失败时结束）」复选框，勾选后禁用次数输入框并保留有限次数值，修改即保存/回填；③ `expand_task_queue(..., demon_infinite=True)` 对魔神柱只保留一条「魔神柱战（无限次）」队列项，每日任务有限次数展开不受影响；④ GUI `TaskWorker` 识别无限队列项后循环执行 `runner.run(entry, continuous_next=True)`，每轮标题/日志更新「第 N 次」，直到手动停止（含安全软/硬停与软停继续保留无限语义）或某轮失败；headless CLI 同样循环到 Ctrl+C（返回 130）或失败；⑤ 新增/更新回归测试（配置持久化/兼容旧配置/无限描述、队列无限展开、GUI 复选框保存回填与输入禁用、TaskWorker 无限循环与停止路径），全量 790 条测试通过（1 跳过），`validate_pipeline --strict` 0 error；版本号 0.19.0 |
| **0.18.2** | 修复 0.18.1 实机运行暴露的两个问题：① **连续作战卡死在关卡首轮**：`agent/custom/select_support.py` 的 `_is_battle_screen` 调 `TemplateLibrary.match()` 时多传了 `threshold=0.98`（真实签名 `match(frame, name, *, roi=None, seq=0, ts=0.0)` 不支持该关键字，阈值直接取模板自带的 0.98），`TypeError` 被 `except Exception` 吞掉导致连续作战选完助战进入战斗后永远判定「既不在编队页也不在战斗画面」，45s 后返回失败触发页面回退（日志 `23:27:52 连续作战：选完助战既未回编队页、也未在45s内进入战斗画面`），游戏实际停留在战斗首轮等待输入；去掉多余 `threshold` 参数即可正确命中 `battle/scene_main_battle.png`（实机抓帧 0.9999），pipeline 继续进入 `战斗-进入战斗` 执行自动战斗；② **二号位与四号位未互换**：0.18.1 让光之高扬斯卡娅 2 技能动画后能正确放出 3 技能，3 技能也是带 3 号位目标选择的慢动画；旧代码点完 3 号位后仅等 0.2s 就下发御主换人，换人菜单与御主技能 3 的点击落在 3 技能动画里被吞（日志 23:24:34 点目标 → 23:24:35 点御主菜单）；现给 3 技能同样加 `delay_s=3.0`，并把 `MENU_SETTLE_S` 0.45→0.8s、`ORDER_CHANGE_OPEN_S` 1.2→1.5s 增加卡顿余量；③ 更新/新增回归测试（真实模板库战斗画面识别、换人前等待与完整 2→4 点击序列、2/3 技能延迟断言），全量 787 条测试通过（1 跳过），`validate_pipeline --strict` 0 error；版本号 0.18.2 |
| **0.18.1** | 修复魔神柱战实机反馈的两个卡点：① **队伍确认页「编制限制」提示**：新增 `agent/flow/formation_popup.py`，对弹窗区域（ROI `(240,40,840,650)`）做 OCR，必须同时读到标题「编制限制 / 编成限制」与「关闭」按钮文本才点击按钮中心（不写死点位、认不出不点）；`select_support` 选完助战回队伍确认页后先检测并关闭该弹窗，再校验编队页与「+助战」占位标记；连续作战落地等待循环每 2 秒也检查一次；② **光之高扬斯卡娅 2 技能动画过慢导致 3 技能被跳过**：`Action` 新增 `delay_s`，魔神柱爆发链中光之高扬斯卡娅 2 技能（target=`slot3`）设置 `delay_s=3.0`，runtime 在 `TARGET_SELECT` 点完 3 号位目标后等待 3 秒再继续；同时新增「请选择对象」遮罩等待守卫——目标遮罩尚未出现时即使画面仍判成 SKILL 也禁止抢点下一步技能（最多额外等 4 轮，约 2.8s），避免 3 技能提前点击被吞而 `done_skills` 已步进；③ 新增 `tests/test_battle_skill_delay_and_popup.py` 共 7 条回归测试（弹窗识别/关闭/停止保护、技能延迟与遮罩等待）；全量 786 条测试通过（1 跳过），`validate_pipeline --strict` 0 error；版本号 0.18.1 |
| **0.18.0** | 魔神柱战刷关体验补齐：① **自动吃果实补体力**：`DemonPillarConfig` 新增 `fruit`（黄金 / 白银 / 青铜 / 赤铜，默认黄金果实），任务页右侧栏「魔神柱战设置」新增「AP 不足吃」下拉并自动保存；`SelectDemonQuest` 读面板 AP<40 时通过 `RefillAp` 按名称 OCR 定位果实行并补到足够，补完重读面板/AP 再选关；② **Ordeal Call 管理室回首页**：`ReturnHome` / `EnsureHome` 识别并点击两个视觉变体的「管理室」按钮（`btn_myroom_zh.png` / `btn_myroom_oc_zh.png`，阈值 0.92），解决关卡胜利逐层退回 Ordeal Call 地球地图后卡住；③ **运行次数>1 连续作战**：新增 Custom Action `demon_run_entry` 与 pipeline 节点「魔神柱-续战入口」；客户端队列/CLI 为魔神柱非最终轮传 `continuous_next=True`，`ReturnHome` 在「是否连续进行同一关卡？」弹窗点「连续出击」并等待助战选择页，通过进程级 `continuous_ready` 让下一轮直接跳到「助战-选择」（重新登记任务级助战与固定两回合脚本），`select_support` 兼容选完助战直接加载进战斗（跳过编队确认）或回编队页两种落地；收尾 `40_return_home` 新增「收尾-连续待续」节点；AP 不足时自动改点「关闭」回首页，由下一轮正常选关自动吃果实补体力，最终轮关闭弹窗回终端首页；④ 新增/更新回归测试共 13 条（覆盖补体力、管理室、连续出击、AP 不足回退、入口路由、队列参数与连续战场助战落地）；全量 779 条测试通过（1 跳过），`validate_pipeline --strict` 0 error；版本号 0.18.0 |
| **0.17.1** | 修复魔神柱战实机暴露的两个问题：① **助战页新布局识别**：终章 2.0 后「从者」标签右移至 x≈397、旧模板仅 0.315 分导致助战列表被判空并无限重试 `1/336`——`agent/flow/support_select.py` 在模板找不到行时改用 OCR 文本检测定位「从者」标签行（`ROI_LABEL_OCR`，过滤画面底部半截行，旧模板/旧夹具保持兼容）；好友名搜索带过滤「概念礼装」固定标签，避免首条好友被读成「概念礼装」；从者名文本与点击点改为取 OCR 文本框（不再用旧的亮度扫描，避免点到新布局左侧礼装图标；OCR 查过但定位不到时 fail-closed 不点），并以干净文本框文本覆盖整行 OCR 的「🙌从者U一奥尔加玛丽」噪声；名称归一改用 NFKC + 去连字符，修复词表 `Ｕ－奥尔加玛丽` 与 OCR `U一奥尔加玛丽` 失配导致 `servant_ids` 为空、任务级指定从者 4000100 匹配不上的问题；② **停止语义**：`agent/custom/context.py` 新增进程级停止旗标 `request_stop/clear_stop_request/stop_requested`，`AutomationRunner.stop()` 同步置位、新任务 `run()` 清零；`SelectSupportAction` 的主循环/滚动/刷新/点击前检查停止，等待改为 ≤0.1s 可中断（`_wait`），停止后立即返回 False 且不再截图/点击/滑动；控制器适配器 `click/swipe/long_press` 在停止后拒绝执行（双保险）；`page_gate` 停止后跳过校验、`page_recover` 停止后不再重定向回主界面、`auto_battle` 复用同一停止判据；③ 新增 `tests/test_support_new_layout_and_stop.py` 共 8 条回归测试；全量 766 条测试通过（1 跳过），`validate_pipeline --strict` 0 error；版本号 0.17.1 |
| **0.17.0** | 为魔神柱战补齐任务级指定助战与固定打法：① 任务页右侧栏新增「魔神柱战 · 指定助战」（从者/礼装/好友均可留空，留空走全局；按 entry `魔神柱-调度` 存 `config/task_support.json`，`select_demon_quest` 选关成功后写入候选）；② 新增 `agent/battle/demon_pillar_script.py` 固定两回合打法脚本并通过 `select_demon_quest`→`context`→`auto_battle` 接线：第 1 回合光之高扬斯卡娅 1 技能→3 号位补 40NP、助战蓝>绿>红配卡攒 NP；第 2 回合 3 号位 NP≥100% 后 12 步固定技能链（含御主换人 2⇄4）→ 助战红>绿>蓝、红红绿优先其次三红配卡；③ `hand.py` 新增 `battle/support_card_tag_zh.png`「+ 助战」标签识别（阈值 0.6，实机两回合手牌夹具验证），解决同名双奥尔加玛丽手牌归属区分；④ 其它任务选关/失败时清空战斗脚本与助战提示防串用；⑤ 新增 15 条回归测试（固定技能链、配卡优先级、任务级助战接线、GUI 保存回填、真实手牌夹具）；版本号 0.17.0 |
| **0.16.0** | 新增终章 2.0「魔神柱战」任务（入口 `魔神柱-调度`，目标「马亚尔·永恒 追忆战 δ」）：① 新增 `goto_demon_pillar` / `select_demon_quest` 动作与 `80_demon_pillar.json`：主界面 / Ordeal Call 地图点「终章」入口 → Lostbelt 地图 OCR 识别 `Lostbelt-No.3` 晶簇（不硬记坐标，当前屏看不到就按实测 4 段滑动序列平移并每次重新 OCR）→ 右侧「马亚尔·永恒 追忆战」行按 y 坐标取最上方 δ（不依赖 OCR 识别希腊字母后缀）→ 沿用全局助战 → 编队识别 → 自动战斗；② 适配 2.0 新结算画面：新增 `agent/battle/end_screens.py`，OCR 识别「战斗结束 / 与从者的牵绊 / 获得经验值」并点中央推进，`perceive_phase` 判定 RESULT，`ReturnHome` 注入 OCR 并新增中文 `back_zh.png` 逐层退出关卡列表与两张终章地图，`战斗-点开始任务/点决定` 增加 60s `timeout` 覆盖约 33s 加载；③ 任务页右侧栏新增「魔神柱战设置」运行次数 1~99（`config/demon_pillar.json`），`expand_task_queue` 支持魔神柱次数展开，CLI `runs_for_entry` 同步；④ AP < 40 时选关动作直接失败不点进回复弹窗、不自动吃果实；⑤ 新增终章入口模板 `demon_pillar/终章入口.png`（主界面 / Ordeal Call 地图均命中 1.0）、10 张魔神柱录制帧夹具与 23 条回归测试；版本号 0.16.0 |
| **0.15.5** | 修复启动游戏停在终章 2.0 标题页：`ensure_home` 归位状态机同步识别 `login/点击屏幕_2.0.png` 并点击屏幕中央；守卫识别为 `login_title` 但归位动作未命中时也补兜底点击，解决「守卫识别为 login_title，但没有对应导航」空转到失败；新增真实 2.0 标题页归位回归测试 |
| **0.15.4** | 适配 FGO 终章 2.0 白底标题页：旧版白字模板（点击屏幕 0.22 / 清除缓存 0.79）失效会卡启动游戏；标题页识别改为以固定文案「点击屏幕」为准——新增 `login/点击屏幕_2.0.png` 紧裁模板接入统一页面识别库（噪声 ≤0.42），并在 `10_login.json` 增加 `登录-标题页-点击屏幕2OCR`（OCR 只读「点击屏幕」文字，不依赖章节背景）+ 2.0 模板兜底节点；旧版标题页模板继续保留兼容；新增 2.0 标题页夹具与 2 条回归测试 |
| **0.15.3** | 修复编队从者识别：① 同名多职阶从者的 OCR 解析不再取第一个 ID 的职阶（`_class_of` 仅在唯一职阶时返回，避免助战位被 Caster 提示覆盖）；② 助战选择完成后按「+助战」实际位置写入精确从者 ID 提示，编队识别优先用该 ID 约束助战位候选，指定从者 ID 时不再被职阶名否决；③ ORB 低置信/失败时对当前候选集懒加载 SIFT 二次匹配（陈宫 504400 从 ORB ~0.017 提升到 SIFT ~0.22、good 94）；新增真实队伍夹具 `09_support_slot3_full_team.png` 与 3 条回归测试 |
| **0.15.2** | 启动时自动清理版本低于内置资源基线的过期热更 overlay（旧 `hot/` 的 pipeline 曾覆盖新版 `05_main.json`，导致每日任务走回旧 `日常-点击每日任务` 模板链并卡死）；仅删除状态中登记且 sha256 一致的派生缓存，不碰配置/日志；补 2 条清理回归测试 |
| **0.15.1** | 修复编队礼装识别误判：`CE_BOX_REL` 由 `(0,295,170,77)` 修正为 `(-14,284,188,84)`（完整对齐游戏内礼装卡面与 EquipFaces），正确礼装相似度从 ~0.5 提升到 0.86~0.99；`CraftEssenceLibrary` 阈值收紧为 `MIN_SCORE=0.80 / MIN_MARGIN=0.10`；补对齐回归测试 |
| **0.15.0** | 项目更名为 **Trismegistus**（全称 *Spiritron Calculation Engine: Trismegistus*，简称 Tris）：GitHub 仓库迁至 `Siryca/Trismegistus`，程序改名 `Trismegistus.exe`（产物目录 `dist/Trismegistus`）；窗口/侧栏/关于页/CLI 品牌同步更新，README/关于页加入「致敬紫苑与特里斯墨吉斯忒斯Ⅱ」；新增内部 CLI 别名 `sion.py`；热更与 User-Agent 同步新仓库名；保留用户数据目录 `%LOCALAPPDATA%\MAA_AUTO_FGO` 兼容 |
| **0.14.5** | 侧边栏左上角加入项目图标（84px 特里斯墨吉斯忒斯徽标）；README 顶部改为居中项目图标 + 标题（参照 MaaFramework）；刷新资源管理器 exe 图标缓存 |
| **0.14.4** | 项目图标定为特里斯墨吉斯忒斯方形图标（`assets/icon/trismegistus.ico` + 1024 PNG），接入 exe 图标与 PySide6 窗口/任务栏图标 |
| **0.14.3** | 选助战整列找不到时点「列表更新」→ OCR 校验确认弹窗 → 确认刷新回顶重扫，最多 3 次才走兜底 |
| 0.14.2 | 修复助战好友名误读为「御主留言」：改为取条目最上方御主名；实机命中好友「炒肉师傅看见了光明」的狂阶阿尔托莉雅·卡斯特 |
| 0.14.1 | 选助战先切指定从者职阶筛选（「返回」下方那排按钮），滚动上限 12→80 屏覆盖完整长列表 |
| 0.14.0 | 「每日任务」改名并迁移设置到任务页右侧栏：副本类别/副本/难度/运行次数 1~99/四种果实/指定助战；删除设置页旧每日任务 Tab |
| 0.13.0 | 代码审查清理：删约 2100 行过期代码、去重结构化、注释补齐；项目体积 24 GB → 1.30 GB |
| 0.12.0 | 任务页 UI 优化：列表只留任务名、功能介绍中央弹窗、区服资源移到设置统一管理 |
| 0.11.0 | 进本导航 `goto_daily` 按页面识别路由；页面分类修正；体力合成等导航接入页面回退 |
| 0.10.0 | 统一页面识别库 + 页面校验门；失败自动回主界面重来，认不出页面 fail-closed |
| 0.9.x | 每日任务遍历全列表 OCR 选关（不记固定点位）；「刷量子本」任务级指定助战；启动游戏公告延迟弹出修复 |
| 0.8.0 | 每日任务副本类型/难度/指定助战配置 |
| 0.7.0 | 新增「启动游戏」任务（冷启动到终端） |
| 0.6.x | 「刷量子本」固定流程、助战指定礼装与条目识别、编队 6 格与礼装识别、数据图鉴、热更自动发布、GUI 自适应、换人动作、安全停止、软停继续 |
| 0.5.0 | 资源热更客户端 + chaldea 数据管线 + 自动化发布 |
| 0.4.0 | AP 选关、好友申请、助战指定（职阶 + 从者名下拉） |
| 0.3.x | 体力合成、任务队列、战败 OCR 早停、PySide6 桌面客户端 |

更早的逐条变更记录见 Git 提交历史与 `docs/` 设计文档。

---

## 五、运行与开发

> 本项目开发环境使用嵌入式 Python `G:/FGO_Auto/MaaFGO/python/python.exe`；以下命令中 `python` 请替换为该解释器或加入 PATH 的 Python 3.12。

```bash
# 桌面客户端（PySide6；未安装时回退浏览器预览）
python run.py

# 内部 CLI 别名（等价于 run.py，开发/调试用；正式程序仍是 Trismegistus.exe）
python sion.py --headless --selftest

# 无设备自检 / 设备诊断
python run.py --headless --selftest
python run.py --headless

# 执行任务（--task 使用 pipeline 入口节点名，不是界面标签）
python run.py --headless --task 启动游戏
python run.py --headless --task 回主界面
python run.py --headless --task 主线调度      # 界面上的「每日任务」
python run.py --headless --task 量子本-调度    # 界面上的「刷量子本」
python run.py --headless --task 魔神柱-调度    # 界面上的「魔神柱战」（马亚尔δ）
python run.py --headless --task 魔神柱γ-调度   # 界面上的「魔神柱战·旋涡γ」
python run.py --headless --task 魔神柱β-调度   # 界面上的「魔神柱战·阔边帽β」
python run.py --headless --task 体力合成

# 单元测试（嵌入式 Python 的 sys.path 不含 cwd，必须带 -t .）
python -m unittest discover -s tests -t .

# 流水线 / 模板静态校验
python tools/validate_pipeline.py --strict
python tools/validate_templates.py

# 数据构建：从者索引 / 图鉴 / 礼装卡面索引
python tools/build_index.py --strict
python tools/build_atlas.py --strict
python tools/build_ce_face_index.py

# 生成资源/数据热更包
python tools/build_update_manifest.py

# 打包（onedir + 冻结态自检）
python tools/build_exe.py
```

### 环境注意事项

- **MuMu 12 加速**：`AdbController` 需显式配置 `extras.mumu.enable / path / index` 才能启用 EmulatorExtras 截图（约 10 ms/帧）；未配置会回退普通 ADB（约 328 ms/帧）。已在 `agent/device/controller.py::build_extras_config` 处理。
- **EmulatorExtras 输入**：MaaFW 5.14.3 在 rotation=90 下 EmulatorExtras 输入有坐标旋转问题，当前只用于截图，输入位标志固定 `1|2|4`。
- **目录**：仓库 `config/` 仅占位；实际用户配置与日志位于 `%LOCALAPPDATA%\MAA_AUTO_FGO\`（兼容旧目录名，不随显示名更改）。

---

## 六、文档与参考

| 文档 | 内容 |
|---|---|
| [09 详细设计方案](docs/09-详细设计方案.md) | **权威**：技术栈、F01–F11 功能设计、接口与验收标准 |
| [01 总体架构](docs/01-总体架构.md) | 六层架构、进程线程模型、目录结构、数据流 |
| [04 流水线与任务编排](docs/04-流水线与任务编排.md) | Pipeline 规范、任务编排、兜底节点组 |
| [05 战斗系统设计](docs/05-战斗系统设计.md) | 感知/决策/执行三层、方案格式、坐标定位 |
| [06 GUI 与打包分发](docs/06-GUI与打包分发.md) | PySide6 页面、PyInstaller 打包、分发 |
| [10 识别层与短间隔循环](docs/10-识别层与短间隔循环.md) | 绿幕识别、模板阈值、ROI 与循环节律 |
| [ADR 决策记录](docs/adr/) | ADR-000 ~ ADR-022：坐标体系、安全停止、助战选择、战斗修正等 |
| [QA 测试策略](docs/qa/test-strategy.md) / [验收判据](docs/qa/acceptance-criteria.md) | 测试分层、语料规范、M0–M6 验收判据 |

**技术栈**：MaaFramework（控制 + 识别）· Python 3.12（业务）· PySide6（桌面客户端）· PyInstaller（打包）· chaldea-data（知识库数据源）。

**与参考项目的关系**：控制层与资源组织参考 MaaAssistantArknights；知识数据取自 chaldea 数据管线产物；架构思路参考 MaaFgo / FGO-MuMu-Auto，不复制其源码，坐标与阈值均自行实测。

---

## 免责声明

本项目仅供学习与技术研究。游戏自动化可能违反游戏服务条款并带来账号处罚风险，使用后果由使用者自行承担。

本项目不修改游戏文件、不注入进程、不读写游戏内存，全部通过截图识别与模拟输入实现；不自动消耗圣晶石、令咒等付费资源。

Fate/Grand Order 版权归 TYPE-MOON / FGO PROJECT 所有，本项目与官方无关。