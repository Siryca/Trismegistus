<p align="center">
  <img src="assets/icon/trismegistus_icon_256.png" width="180" alt="Trismegistus 项目图标：灵子演算装置·特里斯墨吉斯忒斯">
</p>

<h1 align="center">Trismegistus</h1>

<p align="center">
  <strong>Spiritron Calculation Engine: Trismegistus</strong><br>
  命名致敬紫苑（Sion Eltnam Sokaris）与她的「特里斯墨吉斯忒斯Ⅱ」
</p>

<p align="center">基于 <a href="https://github.com/MaaXYZ/MaaFramework">MaaFramework</a> 的 <strong>Fate/Grand Order（FGO）自动化助手</strong>（实验性）· 简称 <strong>Tris</strong></p>

- **当前版本**：`0.19.0`
- **代码仓库**：`https://github.com/Siryca/Trismegistus`
- **项目图标**：`assets/icon/trismegistus_icon_256.png`（特里斯墨吉斯忒斯方形图标，1024 PNG + 16~256 多尺寸 ICO）
- **运行环境**：Windows · 横屏 16:9（推荐 1280×720）· 已实机验证 MuMu 12
- **质量状态**：全量单元测试 **790 条通过（1 跳过）**；`tools/validate_pipeline.py --strict` 0 error / 0 warning；打包产物冻结态自检通过
- **分发产物**：`dist/Trismegistus/Trismegistus.exe`（PyInstaller onedir，约 642.5 MB）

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
| **不写死关卡/助战点位** | 选关和找助战都通过模板 + 定点 OCR 遍历列表内容识别：关卡按名称/难度关键词匹配；助战先按从者 ID 推导职阶并点顶部职阶筛选，再整列扫描，必要时刷新列表重试。终章 2.0 魔神柱战同样不记晶簇点位：OCR 识别 `Lostbelt-No.3` 标签后点击标签上方晶簇，当前屏看不到就按实测序列平移地图并每次重新识别。 |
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
├── interface.json           任务清单（ProjectInterface V2：6 个任务、描述与功能要点）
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
│   │   ├── rarity.py        星级识别
│   │   ├── scan.py          扫描辅助
│   │   ├── classify.py      分类工具
│   │   └── watcher.py       画面监听辅助
│   ├── flow/                纯业务逻辑（无 MaaFW 依赖，可离线单测）
│   │   ├── ensure_home.py   任意画面 → 主界面归位状态机
│   │   ├── goto_daily.py    主界面 → 迦勒底之门 → 每日任务（按页面识别路由）
│   │   ├── demon_pillar.py  终章 2.0 魔神柱战：终章入口 → Lostbelt-No.3 晶簇 OCR/平移 → 选 δ 行
│   │   ├── demon_pillar_config.py 魔神柱战配置模型（运行次数 1~99 或无限，存 config/demon_pillar.json）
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
│   │   ├── end_screens.py          终章 2.0 新结算画面 OCR 识别（战斗结束 / 牵绊 / 获得经验值）
│   │   ├── demon_pillar_script.py  魔神柱战固定两回合打法脚本（技能链 + 助战卡配卡）
│   │   ├── np.py / np_types.py      NP 判定与宝具范围表
│   │   ├── hand.py / coords.py      手牌识别（含「+ 助战」标签识别）与坐标
│   │   ├── plan.py / decider.py     战斗方案与启发式决策
│   │   ├── executor.py / runtime.py 动作执行与战斗循环
│   │   ├── skills.py / skill_config.py 技能优先级配置
│   │   ├── formation_identify.py    编队从者/礼装识别
│   │   ├── support_config.py        全局助战配置
│   │   └── defeat.py                战败 OCR 早停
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
│   └── main.py              入口辅助
├── assets/                  静态资源
│   ├── icon/                项目图标（特里斯墨吉斯忒斯 1024/256 PNG + 多尺寸 ICO）
│   ├── resource/base/       Pipeline JSON、模板图、词表 JSON、OCR 模型
│   ├── resource/cn|jp/      区服覆盖包
│   ├── safety/              forbidden / whitelist 安全画面清单
│   ├── schema/              battle_plan.schema.json
│   └── qa/corpus.json       语料回放清单
├── data/index/              chaldea 索引、图鉴索引、礼装卡面索引
├── update/                  热更清单与文件副本（manifest.json）
├── docs/                    设计文档、ADR、QA、UI 草图
├── tools/                   数据构建 / 校验 / 打包 / 探针工具
├── tests/                   无设备单元测试 + fixtures 夹具帧
├── Trismegistus.spec        PyInstaller 配置
├── requirements.txt
└── LICENSE / THIRD_PARTY.md
```

> 运行时用户数据不在仓库内，位于 `%LOCALAPPDATA%\MAA_AUTO_FGO\`：`config/`（用户配置）、`logs/`（应用与 MaaFW 日志）、`hot/`（热更资源）、`data/`、`cache/`。这是改名前的**兼容目录名**，为保留已有配置/缓存而保持不变。

---

## 三、功能清单

### 1. 内置任务（`interface.json`，共 6 个）

| 任务名 | Pipeline 入口 | 功能说明 | 状态 |
|---|---|---|---|
| **启动游戏** | `启动游戏` | 先 force-stop 再拉起游戏，依次处理白加载、从者信息页、FGO 标题页、公告/推荐弹窗，直到终端主界面；标题页只认固定文案「点击屏幕」（终章 2.0 白底小字号版用 OCR + `login/点击屏幕_2.0.png` 模板，旧版模板保留），不依赖随主线章节变化的背景；公告页只识别固定标题「游戏公告」+ 右上角「×」，看到主界面后间隔 1.5s 连续复核 2 次，防止登录后延迟公告卡住流程 | ✅ 实机验证 |
| **回主界面** | `回主界面` | 从任意页面退回主界面（M0 连通性自检任务） | ✅ 可用 |
| **每日任务** | `主线调度` | 从主界面进每日任务列表；按任务页右侧栏设置选择副本类别（经验本 / 材料本 / 量子本）、副本名（按类别联动）、难度（初级 / 中级 / 上级 / 超级 / 极级）、运行次数 1~99、AP 不足自动吃指定果实（黄金 / 白银 / 青铜 / 赤铜）；遍历整个每日任务列表逐屏 OCR 识别关卡名（不记固定点位）；选助战、识别编队、3T 战斗、结算回主界面 | ✅ 量子本·极级实机跑通 |
| **刷量子本** | `量子本-调度` | 固定流程：进入每日任务 → 读行动力（不足 40 先吃黄金果实）→ 遍历列表 OCR 找到「打开宝物库之门 极级」→ 按「刷量子本 · 指定助战」或全局助战选择 → 编队识别 → 自动战斗 → 回主界面 | ✅ 可用 |
| **魔神柱战** | `魔神柱-调度` | 终章 2.0 专属：主界面 / Ordeal Call 地图点「终章」入口 → Lostbelt 地图 OCR 找 `Lostbelt-No.3` 晶簇（不硬记坐标，当前屏看不到就按实测序列平移并每次重新 OCR）→ 右侧「马亚尔·永恒 追忆战」面板按 y 坐标取最上方 δ 行（不依赖 OCR 识别希腊字母后缀）→ 按「魔神柱战 · 指定助战」或全局助战选择 → 编队识别（选完助战回队伍确认页时若弹出未通关关卡的「编制限制」提示，OCR 识别标题与关闭按钮并点击关闭；连续作战落地时也会周期检查）→ 自动战斗（固定两回合打法：第 1 回合光之高扬斯卡娅 1 技能给 3 号位补 NP、助战蓝>绿>红配卡攒 NP；第 2 回合 3 号位 NP≥100% 后按固定 12 步技能链含御主换人 2⇄4，其中光之高扬斯卡娅 2、3 技能目标选择后各等待 3 秒动画再下发下一步，且等待对象选择遮罩期间不会抢点下一步，出卡优先助战红>绿>蓝、红红绿→三红配卡）；运行次数 > 1 时连续作战选完助战直接加载进战斗的画面也能被战斗模板正确识别（不再误判 45s 超时触发页面回退）→ 适配 2.0 新结算画面（OCR 识别「战斗结束 / 与从者的牵绊 / 获得经验值」，战利品点下一步）→ 关卡列表与 Lostbelt 地图逐层返回，Ordeal Call 地球地图点左上角「管理室」回终端首页；任务页右侧栏可设运行次数 1~99 或勾选「无限次数」持续循环（手动停止或失败时结束；无限次数时每轮胜利后自动选择「连续出击」）、AP 不足自动吃的指定果实（默认黄金果实）与任务级指定助战；AP < 40 时先吃果实补体力再选关；运行次数 > 1 时胜利后自动选择「连续出击」连续作战（AP 不足则关闭回首页由下一轮自动补体力） | 🟡 逻辑与固定打法完成，待实机跑通一轮 |
| **体力合成** | `体力合成` | 主界面点行动力「+」→ 行动力回复页 → 兑换青铜树苗 → 数量滑条拖到最大 → 交换 → 关闭弹窗回主界面；AP < 40 或树苗不足时明确失败 | ✅ 实机跑通 |

### 2. 每日任务与魔神柱战设置（任务页右侧栏）

- **副本类别**：经验本 / 材料本 / 量子本；**副本选择**按类别联动（经验本分篇种火、材料本各职阶修炼场与自动项、量子本「打开宝物库之门」）。
- **难度**：初级 / 中级 / 上级 / 超级 / 极级。
- **运行次数**：1~99；`expand_task_queue()` 展开为顺序队列项，每项执行一轮完整流程，同一 entry 某轮失败后跳过后续重复项。
- **AP 不足吃果实**：黄金果实 / 白银果实 / 青铜果实 / 赤铜果实；回复页按果实名称 OCR 定位并滚动查找，一次没补满会继续吃到 AP 足够（最多 10 次）。
- **每日任务 · 指定助战**：从者 / 礼装 / 好友三项均可留空；任务级指定优先，留空时使用「设置 → 助战选择」的全局助战。
- **材料本轮换表**：每日轮换职阶的「周几 → 职阶」对照暂未标定（留空），自动项按「修炼场 + 难度」匹配当天开放项。
- **魔神柱战设置**：运行次数 1~99、**无限次数** 与「AP 不足吃」果实（黄金 / 白银 / 青铜 / 赤铜，默认黄金果实，自动保存 `config/demon_pillar.json`，新增 `infinite` 字段兼容旧配置）；勾选「无限次数（手动停止或失败时结束）」后禁用次数输入并保留原有限次数值，开始任务时队列只保留一条「魔神柱战（无限次）」项：GUI `TaskWorker` 循环调用 `runner.run(entry, continuous_next=True)`，每轮更新「第 N 次」标题/日志，直到用户点击停止、触发安全停止或某轮失败（普通失败结束无限队列并继续后续任务）；headless CLI 同样循环到 Ctrl+C 或失败。AP < 40 时选关前自动吃指定果实补体力并重读面板确认，补体力失败才报错不点关；运行次数 > 1 / 无限次数时由队列/CLI 为魔神柱传 `continuous_next=True`：胜利后在「是否连续进行同一关卡？」弹窗点「连续出击」→ 停在助战选择页 → 下一轮入口 `demon_run_entry` 直接跳到「助战-选择」并重新登记任务级助战与固定两回合脚本；AP 不足时自动改点「关闭」回首页，由下一轮正常选关吃果实；有限次数的最后一轮关闭弹窗回终端首页（支持 Ordeal Call 地图「管理室」按钮）。若同时排了多个任务，建议把魔神柱战放在队列最后。
- **魔神柱战 · 指定助战**：从者 / 礼装 / 好友三项均可留空，任务页右侧栏单独配置并存 `config/task_support.json`（按 entry `魔神柱-调度` 分键）；填了任务级优先，留空使用「设置 → 助战选择」全局助战。选择流程与刷量子本一致（先切指定从者职阶列表，再找指定好友的指定从者）。
- **魔神柱战 · 固定打法**：选关成功后写入 `demon_pillar` 战斗脚本提示，`auto_battle` 消费后走 `agent/battle/demon_pillar_script.py`：① 第 1 回合光之高扬斯卡娅 1 技能 → 3 号位（补 40NP），出卡优先助战奥尔加玛丽蓝>绿>红、其它随意，主要攒到 100NP；② 第 2 回合 3 号位 NP<100% 继续攒 NP，≥100% 时按 12 步固定链执行：3 号位 3 技能 → 光之高扬斯卡娅 2、3 技能给 3 号位 → 御主技能 3 换人（2 号位⇄4 号位）→ 1 号位奥尔加玛丽 2→3→1 技能（对自己）→ 2 号位所罗门 1→2 技能（对自己）→ 3 号位奥尔加玛丽 2→1 技能（对自己）→ 御主技能 1；③ 爆发出卡优先助战奥尔加玛丽红>绿>蓝，组合优先红红绿，其次三红，不主动选宝具卡。手牌归属用 `battle/support_card_tag_zh.png` 识别「+ 助战」标签区分同名双奥尔加玛丽。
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
- 魔神柱战固定打法：`select_demon_quest` 选关成功后写 `demon_pillar` 脚本提示，`auto_battle` 取一次即清空（其它任务的选关动作也会先清空，避免串用）；脚本按 `done_skills` 逐步下发技能/换人/御主技能，出卡阶段按手牌 OCR + 助战标签选择 3 张指令卡。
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
- **打包分发**：PyInstaller onedir，`console=False`，产物约 642.5 MB，构建后自动运行冻结态自检。

### 6. 当前限制

- 未实现主线章节推进（章节 NEXT、剧情跳过、灵脉石续关、关卡计数）。
- 日常子任务（每日一抽、友情十连、种树、礼物盒整理）仅有历史骨架，导航未标定，未挂任务入口。
- 材料本每日轮换职阶表暂未标定。
- 魔神柱战当前只固化了 Lostbelt No.3「马亚尔·永恒 追忆战 δ」（列表最上方一行）；若游戏改动区域入口、晶簇排列或列表顺序，需要同步更新 OCR/平移规则；固定打法脚本按当前队伍（1 号位奥尔加玛丽 / 2 号位光之高扬斯卡娅 / 3 号位助战奥尔加玛丽 / 4 号位所罗门）与口述顺序硬编码，换队或技能/站位变化时需同步调整脚本，且不主动选宝具卡；AP 不足 40 会按「魔神柱战设置」自动吃指定果实（默认黄金果实）；运行次数 > 1 / 无限次数时支持连续出击（AP 不足时先关闭弹窗回首页补体力；无限次数会一直循环到手动停止或失败，建议不要和后续其它任务混排）；尚未实机完整跑消耗 AP 的连续多轮（已用录制帧回放验证导航、选关、2.0 结算、管理室返回、连续出击弹窗与手牌夹具）。
- 敌方感知未完成；御主技能尚未完成；战斗仍为启发式 + 方案混合。
- 仅 MuMu 12 实机验证；雷电 / 夜神 / 真机未实测。
- 游戏自动化可能违反游戏服务条款，存在账号处罚风险，使用后果自负。

---

## 四、开发进度

### 1. 里程碑

| 里程碑 | 状态 | 说明 |
|---|---|---|
| M0 连通骨架 | ✅ | 探测 / 连接 / 截图 / 打包链路验证；2026-12-19 0.14.5 重打产物并通过冻结态自检 |
| M1 登录与日常 | 🟡 | 冷启动归位可用；已固化为任务「启动游戏」，公告延迟弹出已处理；终章 2.0 魔神柱战刷关已固化为任务（0.16.0），0.17.0 补任务级指定助战与固定两回合打法脚本，0.17.1 修复终章 2.0 助战页新布局读取与停止后继续操作，0.18.0 补魔神柱 AP 自动吃果实、Ordeal Call 管理室回首页与运行次数>1 连续作战，0.18.1 补队伍确认页「编制限制」弹窗关闭与光之高扬斯卡娅二技能后动画等待，0.18.2 修复连续作战直接进战斗的识别失败与三技能动画后换人点击被吞导致的 2⇄4 未互换，0.19.0 新增魔神柱战无限次数运行（任务页复选框 + 队列/CLI 无限循环）；日常子任务导航未标定 |
| M2 战斗引擎 | 🟡 | 3T 编队校验、感知/决策/执行闭环、战败 OCR 早停、换人动作已实现；敌方感知、御主技能待补 |
| M2.5 资源热更 | ✅ | 客户端 + stable/canary + rollout 灰度；GitHub Actions 自动发布已跑通 |
| M3 主线推进 | 🔴 | 无章节 NEXT / 剧情 / 关卡计数 / 灵脉石 |
| M4 数据管线 | ✅ | 从者索引（477 名 / 15 职阶）、图鉴（5850 条 / 6 类）、礼装卡面索引（2757 件）；每日自动构建发布 |
| M5 GUI 与发布 | ✅ | PySide6 客户端、UI 优化、图鉴、设置页、热更；PyInstaller 打包与实机启动验证 |
| M6 稳定性与多服 | ⬜ | 未开始（区服资源切换已具备基础） |

### 2. 版本进展（近期）

| 版本 | 主要变更 |
|---|---|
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
python run.py --headless --task 魔神柱-调度    # 界面上的「魔神柱战」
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