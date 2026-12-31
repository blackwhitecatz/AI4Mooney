# AI4Mooney

> 让 AI 在 **1–5 只 A 股** 上做「长期做 T」的虚拟盘实验。

[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.169-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

AI4Mooney 是一个**本地运行、轻量、可复现**的 AI 炒股实验项目：你只挑选 1–5 只股票，系统每天收盘后拉取行情、评估它们适不适合做 T、让 DeepSeek 在风控约束内给出买入 / 卖出 / 持有决策，并在**下一个交易日开盘**以虚拟盘撮合。不接实盘、不操作任何真实账户。

> [!WARNING]
> **免责声明**：本项目仅用于学习、研究和工程实验，**不构成任何投资建议**。所有交易均为虚拟盘模拟成交，回测/模拟结果不代表未来收益，也不代表实盘可复制。股市有风险，入市需谨慎。使用本项目即表示你理解并自行承担相关风险。

---

## 目录

- [它是什么](#它是什么)
- [每日工作流](#每日工作流)
- [快速开始](#快速开始)
- [首次使用：挑选 1–5 只股票](#首次使用挑选-15-只股票)
- [每天自动运行](#每天自动运行)
- [核心规则](#核心规则)
- [AI 决策与风控](#ai-决策与风控)
- [页面与 API](#页面与-api)
- [目录结构](#目录结构)
- [测试](#测试)
- [数据来源](#数据来源)
- [路线图](#路线图)
- [许可证](#许可证)

---

## 它是什么

传统的「AI 炒股」演示喜欢把全市场几千只股票丢给模型，既烧 token，也无法验证。AI4Mooney 反其道而行：

| 设计选择 | 原因 |
| --- | --- |
| **1–5 只股票的小观察池** | 只跟踪池内标的，新闻、行情、上下文都可控；更贴近个人投资者精力 |
| **长期做 T，不是日内** | 不使用分钟/tick 数据。每日盘后基于日线做一次决策，次日开盘成交，持仓可跨多日 |
| **虚拟盘** | 不接券商、不下真实订单；账户、持仓、费用、订单、成交都在本地模拟 |
| **AI 给建议，规则守底线** | DeepSeek 负责综合判断；仓位、现金、回撤、止损止盈等由确定性代码强制检查 |
| **本地优先、轻量** | Python + FastAPI + SQLite + 原生前端，单进程、低资源占用、数据可随时导出 |
| **可审计** | 每条 AI 决策保存输入摘要、原始输出、模型与 Prompt 版本；每笔模拟成交对应订单与流水 |
| **每天只跑一次** | 盘后任务最早 15:10（北京时间）运行，当日盘中重复点击/强制触发也会被跳过；几秒钟到十几秒完成，不需要常驻守护进程 |
| **行情复盘图** | 点击观察池个股可看 30 / 90 / 180 / 365 日日K线；K 线买卖点开关可按成交记录标注 B（买入）与 S（卖出） |

**不做什么**：不做全板块扫描、不做高频/日内、不做自动实盘、不保证盈利、不提供投资顾问服务。

## 每日工作流

每个交易日收盘后（**最早 15:10，北京时间**；默认也是 15:10）执行一次 `daily` 任务：

```mermaid
flowchart LR
    A[拉取观察池 3 年日线<br/>+ 快照/新闻] --> B{今天有行情?}
    B -- 非交易日/未更新 --> S[跳过并记录 skipped]
    B -- 有 --> C[更新做T适配度评分]
    C --> D[执行此前挂单<br/>按今日开盘价 ± 滑点]
    D --> E[盯市记账 + 净值/回撤快照]
    E --> F[规则止损/止盈<br/>生成次日卖单]
    F --> G[DeepSeek 逐只决策<br/>JSON]
    G --> H[确定性风控校验<br/>生成次日挂单]
    H --> I[记录 runs 状态并展示]
```

- **D 日盘后**：AI 看到的是截至 D 日收盘的数据，产生的订单是 **D+1 日开盘** 挂单。
- **D+1 日开盘**：系统用 D+1 日开盘价（买加 / 卖减 0.05% 滑点）撮合 D 日及更早的挂单；随后再做 D+1 日收盘后的决策。
- 因此不会出现「收盘后按当天收盘价成交」的偷价，也自然满足 A 股 **T+1**：当天买入的持仓不可能在当天开出卖单。
- 当天 **15:10 之前**不会运行每日任务（无论来自计划任务、网页按钮还是 `--force`），避免盘中未收盘行情与新闻导致同一天决策不一致；此时返回 `skipped`，不写入决策或订单。

## 快速开始

### 环境要求

- Python **3.11+**（已在 Windows + Python 3.11.9 验证）
- 操作系统：核心逻辑跨平台；自动定时任务脚本为 **Windows PowerShell / 任务计划程序**（其他系统可用 cron 调用 `python run.py daily`）
- 需要两个 API Key：
  - **同花顺金融数据**：见 [Hithink-Tech-Org/Financial-API](https://github.com/Hithink-Tech-Org/Financial-API)
  - **DeepSeek**：在 [platform.deepseek.com](https://platform.deepseek.com/) 申请

### 安装

```powershell
git clone https://github.com/blackwhitecatz/AI4Mooney AI4Mooney
cd AI4Mooney

python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 复制模板并填写你自己的 Key（.env 已被 .gitignore 忽略，不会提交）
Copy-Item .env.example .env
notepad .env
```

`.env` 最小配置：

```dotenv
HITHINK_FINANCE_API_KEY=sk-your-hithink-key
DEEPSEEK_API_KEY=sk-your-deepseek-key
DEEPSEEK_MODEL=deepseek-flash
```

> 2026-12 实测：DeepSeek 接口支持 `deepseek-flash` / `deepseek-v4-pro`；传入不支持的模型名（如 `v4.1-flash`）会返回 400。默认使用非 pro 的 `deepseek-flash`，你可在 `.env` 中更换。若调用时只想用临时环境变量而不落盘，见 `app/config.py` 的 `load_settings()`：它按常规环境变量读取，`.env` 仅是可选便利。

### 启动

```powershell
.\.venv\Scripts\python.exe run.py
# 等价于 run.py serve；默认 http://127.0.0.1:8000
```

打开浏览器访问 <http://127.0.0.1:8000>。默认仅监听本机回环地址，不对外暴露；如需改端口：`run.py serve --port 9000`，或用环境变量 `APP_HOST` / `APP_PORT`。

### 命令行

```powershell
run.py                     # 启动 Web 服务
run.py daily               # 立即执行一次收盘后任务（默认今天，北京时间；15:10 前会跳过）
run.py daily --date 2026-12-25 --force --no-news
run.py status              # 查看观察池、模型、密钥是否已配置、最近一次运行
run.py time 15:10          # 查看/设置每日运行时间（不得早于 15:10）
run.py init                # 仅初始化数据库
```

首次使用建议先不要设自动定时器，在页面上手动点 **「运行今日 AI 决策」** 观察一次完整结果。

## 首次使用：挑选 1–5 只股票

观察池为空时页面会弹出引导，提供三种方式：

1. **我有想法**：直接输入 6 位代码或名称搜索（本地候选池 + Hithink 证券搜索），自己加入观察池。
2. **按板块选股**：勾选一个或多个板块 → 点「评估所选板块」→ 系统拉取候选股近 3 年日线，计算 **做 T 适配度（0–1）** 并展示各分项，由你决定加到观察池。
3. **默认组合**：一键评估并采用默认的 5 只行业龙头股票（覆盖银行、家电、能源资源、保险券商 4 个板块，见下）。

内置候选池共 **23 只股票、8 个板块**（银行、家电、能源资源、保险券商、食品饮料、科技制造、公用事业、医药）。默认组合为：

| 代码 | 名称 | 板块 |
| --- | --- | --- |
| 600036.SH | 招商银行 | 银行 |
| 000333.SZ | 美的集团 | 家电 |
| 601088.SH | 中国神华 | 能源资源 |
| 601318.SH | 中国平安 | 保险券商 |
| 601899.SH | 紫金矿业 | 能源资源 |

> 默认组合只是开箱示例，**不是推荐**，也不保证适合当前行情。评分是「做 T 适配度」，不是「未来涨跌预测」。

观察池可以随时在 **「观察池管理」** 中调整（1–5 只）。若某只股票仍有持仓或未成交挂单，系统会阻止移除，避免账户状态悬空。

## 每天自动运行

Windows 计划任务（周一至周五）：

```powershell
# 默认读取网页/数据库里设置的运行时间（初始 15:10）
powershell -ExecutionPolicy Bypass -File scripts\install_task.ps1

# 也可以直接指定时间（会同时写入设置；最早 15:10）
powershell -ExecutionPolicy Bypass -File scripts\install_task.ps1 -At "15:30"

# 删除任务
powershell -ExecutionPolicy Bypass -File scripts\uninstall_task.ps1
```

- 任务名：`AI4Mooney_Daily`，运行 `scripts\run_daily.ps1` → `run.py daily`。
- 输出追加到 `logs\daily-YYYY-MM-DD.log`（UTF-8）。
- 页面修改运行时间后，重新执行一次 `install_task.ps1` 即可同步（不带 `-At` 会读取当前设置）。
- 任务在 **Windows 本地时区** 执行；项目内部按北京时间（UTC+8）判断交易日。若你的电脑不在东八区，请自行换算。
- **非交易日或行情尚未更新** 时任务会返回 `skipped` 并记录，不会生成决策或订单；同一交易日成功执行后再次触发也会跳过（除非 `--force` 或网页强制）。
- **最早运行时间**：每日任务在当天北京时间 **15:10** 之前一律跳过（即使网页/数据库里配置了更早时间，也只按不早于 15:10 执行；`--force` 同样不能绕过）；因此不会用盘中半截行情生成决策。网页和 `run.py time` 也不允许把时间设到 15:10 之前。补跑历史日期不受当日门槛限制。
- 机器休眠/关机时错过的运行不会自动补跑；下次成功运行时只按当日数据决策。
- Linux/macOS 可用 cron：`10 15 * * 1-5 cd /path/to/AI4Mooney && .venv/bin/python run.py daily >> logs/daily.log 2>&1`（请按需换算时区）。

## 核心规则

### 做 T 适配度评分（0–1）

评分只依赖观察池/候选股的历史日线（至少 120 个交易日），每日盘后随行情更新，结果写入 `scores` 便于追踪。五个维度：

| 维度 | 权重 | 衡量内容（日线，20 日窗口为主） |
| --- | --- | --- |
| 振幅（amplitude） | 25% | 20 日平均振幅 `(高-低)/前收`，振幅太低没有做 T 空间 |
| 均值回归（mean_reversion） | 25% | 量比 VR5（放大/缩量）与收益率一阶自相关 AR1；适度放量且涨跌有回归倾向得分高 |
| 趋势健康（trend_health） | 20% | 价格相对 MA200 的位置与样本区间收益；避免单边崩塌、保留趋势底仓价值 |
| 流动性（liquidity） | 15% | 20 日日均成交额（对数映射） |
| 风险控制（risk_control） | 15% | 年化波动率与 60 日最大回撤；同等条件下波动/回撤更可控者得分高 |

总分加权后落在 0–1；等级阈值：`≥0.72 高`、`≥0.62 较高`、`≥0.52 中等`、其余 `偏低`。页面会直接展示总分、各分项、等级以及关键指标（日均振幅、年化波动、量比、AR1、最大回撤、日均成交额等）。

### 虚拟盘撮合与费用

- 初始资金默认 **¥200,000**（首次初始化数据库时可用 `AI4MOONEY_INITIAL_CAPITAL` 调整，之后不会重置）。
- 买入必须为 **100 股整数倍**；卖出按持有股数，若持有零股（例如 150 股）清仓单可一次性卖出。
- 以次日开盘价成交：买入价 `开盘价 × 1.0005`，卖出价 `开盘价 × 0.9995`；价格四舍五入到 0.01 元。
- 费用（双边）：
  - 佣金 **0.025%**，单笔最低 **¥5**
  - 过户费 **0.001%**
  - 印花税 **0.05%**，仅卖出收取
- 涨停（开盘价 ≥ 涨停价 − 0.01）时拒绝买单；跌停（开盘价 ≤ 跌停价 + 0.01）时拒绝卖单；当日无行情则拒绝该挂单，均记录 `reject_reason`。
  - 涨跌幅限制：主板 10%，创业板/科创板（300/301/688/689 开头）20%，北交所 30%，名称含 `ST` 的 5%。
- 所有费用、成交、持仓变化、现金流水写入 SQLite；订单状态：`pending`（待成交）→ `filled` / `rejected`。
- 这是简化模型：**没有盘口、没有日内分钟数据、没有成交量约束**（全额按开盘价成交），也未模拟分红派息、配股、融资融券、涨跌停排队等真实细节。不要将模拟结果当作实盘收益预期。

### 仓位与风控默认值（页面可调）

| 设置 | 默认 | 含义 |
| --- | --- | --- |
| 单票仓位上限 `max_position_pct` | 35% | 单只股票市值不超过总权益的 35% |
| 单笔交易上限 `max_trade_pct` | 20% | 单次买入金额不超过总权益的 20%（按整手向下取整） |
| 最低现金比例 `min_cash_pct` | 10% | 买入后必须保留至少 10% 现金 |
| 最大回撤阈值 `max_drawdown_pct` | 15% | 账户从历史峰值回撤达到该值时，**暂停 AI 新买单**（规则止损卖单仍可生成） |
| 止损线 `stop_loss_pct` | 10% | 持仓收盘价相对持仓均价跌幅达到阈值 → 规则止损卖单；设为 0 关闭 |
| 止盈线 `take_profit_pct` | 30% | 持仓收盘价相对持仓均价涨幅达到阈值 → 规则止盈卖单；设为 0 关闭 |

这些参数保存在 SQLite `settings` 表中，可在页面「风控与运行设置」里修改并立即生效（下一次任务起）。验证范围：百分比设置须在 `0–1` 之间；仓位、单笔、现金、回撤、止损、止盈各有合理性上下限，前端与后端都会校验。

## AI 决策与风控

### AI 看到什么

对观察池中每只当日有行情的股票，`app/strategy/deepseek.py` 会构造精简输入：

- 日期、股票代码/名称/板块、是否风险规避；
- 最新日线衍生的关键指标（收盘、涨跌幅、均线、RSI、ATR、量比、AR1、波动率、60 日高低点、回撤等）以及近 260 根日线的部分数据；
- 做 T 适配度总分、等级与分项；
- 当前持仓（股数、成本、浮盈亏、权重）、账户现金、总权益、回撤、是否触发风控；
- 当前风控参数；
- 最近最多 5 条个股新闻（标题/时间等摘要；仅观察池股票，默认盘后任务抓取，抓取失败不阻塞任务）。

Prompt 要求模型**只输出 JSON**：

```json
{
  "action": "buy | sell | hold",
  "quantity": 500,
  "confidence": 0.72,
  "reason": "不超过 120 字的中文理由",
  "invalidation": "不超过 60 字的中文失效条件"
}
```

系统对模型输出做规范化（兼容中文动作词、夹带代码块等容错）；若输出被截断、不是合法 JSON 或不符合字段要求，会自动带上纠错提示重试（默认额外重试 2 次），仍不合格才让本次任务失败。每次任务会保存 `raw_response`、`input_json` 与 Prompt 版本号（当前 `v0.1`），可在页面的决策详情中审计。

如果某一只股票的 AI 调用最终失败，当天本次运行新增的 AI 决策与待成交挂单会全部回滚（已撮合的成交、持仓、现金流水保留），`runs` 记为 `failed`；修复后可重新运行当天任务。

### 确定性规则兜底

AI 的建议不会直接变成订单，必须经过 `app/risk.py`：

1. 账户回撤达到 `max_drawdown_pct` 时，**所有新买单被拒**，记录 `rejected_by_risk`；
2. 买入数量取整到 100 股，再受单笔上限、单票仓位上限、可用现金（扣除最低现金留存与费用）共同限制；
3. 卖出数量不超过实际持仓；若模型要求卖出 ≥ 持仓数量，则一次性清仓（包括零股）；
4. 风控止损/止盈由确定性规则触发，记录 `source="risk"`，优先级高于 AI 当日该股的决策；其卖单同样是**次日开盘**撮合；
5. 所有决策（含 `hold`）都写入 `decisions` 表，带 `confidence`、`reason`、`invalidation`、`risk_note` 与订单关联。

因此，模型可以看错、可以胡说，但**不能突破仓位、现金、回撤、T+1 和涨跌停的约束**。

## 页面与 API

### Web 界面

单页应用（`app/web/index.html` + `style.css` + `app.js`），无 Node 构建步骤，本地加载 ECharts 5.6.0 绘制图表：

- **总览**：总权益、现金、总盈亏、当前回撤；最近任务状态与运行按钮；
- **观察池**：当前 1–5 只标的、现价、日涨跌、做 T 评分；有持仓时显示股数、持仓市值、仓位占比、成本价与浮动盈亏；
- **今日 AI 决策**：买/卖/持有、理由、置信度、风控说明；点击查看完整详情（输入摘要、原始输出、创建订单）；
- **K 线图**：观察池任一只股票的日 K 与成交量（ECharts，可选 90/180/365 日）；
- **净值曲线**：每次每日任务保存的权益快照；
- **订单与成交**：待成交/已成交/被拒订单及成交明细（含费用与已实现盈亏）；
- **风控与运行设置**：六项风控参数、每日运行时间、计划任务安装状态、密钥配置状态；
- **观察池管理**：搜索添加、移除、三种选股引导；ECharts 与前端资源全部本地提供。

### HTTP API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/health` | 健康检查 |
| GET | `/api/onboarding` | 引导数据：观察池、板块概览、默认组合 |
| GET | `/api/candidates?sectors=银行,家电` | 候选股及已有评分 |
| POST | `/api/scores/refresh` | 拉取候选股行情并计算评分（需 Hithink Key） |
| GET | `/api/watchlist` | 观察池及现价/涨跌/评分/持仓 |
| POST | `/api/watchlist` | 加入观察池（1–5 只） |
| DELETE | `/api/watchlist/{thscode}` | 移除观察池（持仓/挂单保护） |
| GET | `/api/stocks/search?q=` | 搜索代码/名称 |
| GET | `/api/stocks/{thscode}/history?limit=180` | 日线历史与该股成交记录（给 K 线图和 B/S 买卖点标注） |
| GET | `/api/dashboard` | 总览：账户、持仓、决策、订单、成交、净值、任务状态 |
| GET | `/api/decisions` · `/api/decisions/{id}` | 决策列表 / 详情 |
| GET | `/api/orders` · `/api/trades` · `/api/equity` | 订单、成交、净值记录 |
| GET / PUT | `/api/risk` | 获取 / 更新风控参数（比例值 0–1） |
| GET / PUT | `/api/settings` | 运行时间、模型名、计划任务与密钥状态（不回显密钥） |
| POST | `/api/run/daily` | 触发一次每日任务（同步执行，带进程内锁防重复） |
| GET | `/api/export` | 导出完整 JSON 快照（账户/观察池/风控/决策/订单/成交/净值） |

> 所有接口默认只在本机监听，没有登录鉴权；请不要把服务直接暴露到公网。若需远程访问，请自行加反向代理与认证。

## 目录结构

```text
AI4Mooney/
├─ app/
│  ├─ cli.py              命令行入口（serve / daily / init / status / time）
│  ├─ config.py           环境变量与 Settings
│  ├─ db.py               SQLite schema、默认数据、种子设置
│  ├─ utils.py            北京时间、日期、JSON 容错解析等工具
│  ├─ data/hithink.py     同花顺金融数据 HTTP 客户端（日线/快照/搜索/新闻）
│  ├─ scoring/tscore.py   做 T 适配度评分与指标
│  ├─ strategy/deepseek.py DeepSeek Prompt、输入摘要、JSON 规范化
│  ├─ risk.py             确定性风控校验与止损止盈条件
│  ├─ broker.py           虚拟盘撮合、费用、持仓、现金、净值快照
│  ├─ services.py         评分缓存、观察池、搜索、总览、导出
│  ├─ jobs/daily.py       每日盘后任务编排（9 步）
│  ├─ main.py             FastAPI 应用工厂与路由
│  └─ web/                原生前端（index.html / style.css / app.js / vendor）
├─ scripts/               Windows 计划任务与每日运行脚本
├─ tests/                 pytest 测试（评分/风控/撮合/策略/服务/每日任务/API）
├─ run.py                 入口
├─ requirements.txt       依赖版本
├─ .env.example           配置模板（Key 需你自行填写）
├─ pyproject.toml         pytest 等工具配置
└─ LICENSE                MIT
```

运行时生成 `data/ai4mooney.sqlite3`（WAL 模式）与 `logs/`，都已被 `.gitignore` 忽略；不要提交数据库或密钥。旧于 90 天的评分会在每日任务后清理；行情只保留观察池/候选股，SQLite 体积很小。

## 测试

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

当前测试覆盖 66 个用例，涵盖：

- 做 T 评分：指标计算、权重加和、边界与等级、不同趋势/波动路径对比；
- 风控：买入限额、整手、现金留存、回撤禁买、卖单裁剪、止损止盈条件；
- 虚拟撮合：T+1 守卫、涨停拒买、跌停拒卖、费用（佣金最低 5 元/印花税/过户费）、零股清仓、资金不足、盯市与回撤快照；
- 策略：模型输出规范化、Prompt 输入精简、坏 JSON/空 Key 报错、截断 JSON 重试后成功、Mock DeepSeek 调用；
- 服务：默认种子、代码归一化、板块候选、观察池增删与持仓/挂单保护、搜索、评分缓存；
- 每日任务：4 个交易日的完整链路（AI 买入 → 次日开盘成交 → 跌超止损 → 次日开盘卖出）、非交易日跳过、AI 部分失败时回滚本次 AI 决策/挂单、当日 15:10 前与配置早于 15:10 时的运行门槛、空观察池、缺 Key；
- API：FastAPI TestClient 路由、参数校验、无状态服务（所有数据落 SQLite）、导出。

测试不需要真实 API Key，使用 `tests/helpers.py` 中的确定性 Fake 客户端。**真实联调**需要你配置 Hithink 与 DeepSeek Key。

## 数据来源

- **金融数据**：[Hithink-Tech-Org/Financial-API](https://github.com/Hithink-Tech-Org/Financial-API)。本项目实际调用的接口包括：
  - `GET /api/a-share/prices/historical-batch`（批量前复权日线，最多 10 只/请求、最多 3 年回看）
  - `GET /api/a-share/prices/snapshot`（观察池/候选股现价快照）
  - `GET /api/meta/tickers/search`（远程证券搜索）
  - `GET /api/news/stock/timeline-list`（观察池个股新闻，最多 5 条）
  - 认证方式：请求头 `X-api-key: $HITHINK_FINANCE_API_KEY`
- **大模型**：DeepSeek 官方 API，默认模型 `deepseek-flash`（OpenAI 兼容 `/chat/completions`，`response_format=json_object`，temperature 0.2，max_tokens 1024；输出不可解析或截断时自动纠错重试）。
- **图表**：[Apache ECharts 5.6.0](https://echarts.apache.org/)（本地 vendored，MIT 许可）。

本项目与同花顺、DeepSeek 无隶属或合作关系；使用第三方 API 需遵守其各自条款与配额限制。

## 路线图

这是一个用于探索「AI 能不能长期管好一个小观察池」的实验项目，后续可能的方向：

- 回放/回测模式：用历史日期重放每日任务，输出基准（沪深 300/持有不动）对比与交易归因；
- 更丰富的候选池导入（自定义 CSV / 指数成分股）与评分历史排名；
- 可选通知（Server 酱 / 邮件 / Webhook）与多账户实验对照；
- 更完善的费用/停牌/除权处理、滑点模型与做 T 专项绩效指标；
- 配置向导（首次启动检测 `.env` 是否缺失，给出清晰提示）；
- 英文文档与 Docker 镜像。

> 自动实盘交易**不在**默认路线内；如果你要接入真实券商，请自行评估合规、资金与风控风险，本项目不为实盘结果负责。

## 许可证

[MIT](LICENSE) © 2026 AI4Mooney contributors

欢迎 Issue 与 PR；如果这个项目对你有帮助，欢迎点一个 Star。
