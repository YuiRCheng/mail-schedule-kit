**English** | [简体中文](#简体中文)

# MailSchedule

Turn your Gmail inbox into an automated schedule: **new mail arrives → background real-time fetch → AI structuring (classify / summarize / extract times, places, deadlines, links) → write local schedule DB → push to Google Calendar → render local HTML daily report**. A desktop program, single exe, all configuration done inside the app — no command line needed.

> **Privacy note**: when AI processing is enabled, mail subjects and bodies are sent to the AI endpoint you configure (e.g. DeepSeek). The app sends no telemetry; all credentials stay on your machine under `%APPDATA%\MailSchedule\`.

## Features

- **Real-time Gmail watcher**: IMAP IDLE push (read-only, never marks read, never deletes, never sends), auto-reconnect on drop; new mail lands in the DB within seconds.
- **AI processing**: any OpenAI-compatible `/chat/completions` API (DeepSeek / OpenAI / local Ollama …) analyses incoming mail in batches:
  - 7 categories: Registration confirmed / Open to register / Assessment·Exam / Application failed / Admin notice / Personal / Ads
  - Extracts items: name, topic (Jobs · Grad / Programs · Contests / Talks · Training / Courses / Certs · Exams / Perks / Other), time, location, deadline, link, Chinese description + English original
  - Decides deterministic events and idempotently pushes them to Google Calendar (three calendars: Main / Pending / Bus)
- **Local daily report**: single-file HTML, cumulative waterfall, multi-select topic filters (remembered), search, active/ended filter, monthly AI cost card.
- **English / 中文 UI**: toggle with `EN / 中` in the top-right corner of the report; language selector in the settings page; both pages stay in sync.
- **Dark mode**: Follow system / Light / Dark cycle (shared theme and memory across both pages).
- **Settings page (HTML page inside the same window)**: three sections — AI API / Gmail / Google Calendar — each with a "Test" button; once all green, start the background watcher and enable autostart with one click.
- **Desktop notification**: a non-activating card in the bottom-right corner after each processed batch (Windows).

## Usage (exe)

1. Run `MailSchedule.exe` (or a renamed build such as `日程日报.exe`). The window opens on the daily report first; **the top-right corner has `EN / 中` language toggle and a "⚙ Settings" button** which switches to the settings page inside the same window (top-left "← Back to Daily Report" returns).
2. **① AI API**: fill Base URL, Model, API Key → click "Test connection" → ✅ means reachable.
3. **② Gmail**: fill email address + 16-char "App password" ([create here](https://myaccount.google.com/apppasswords), enable 2-Step Verification first) → click "Test connection".
4. **③ Google Calendar (optional)**:
   - In [Google Cloud Console](https://console.cloud.google.com/apis/credentials) create a project → enable Google Calendar API → create a "Desktop app" OAuth client → download JSON;
   - Click "Choose client_secret.json…" to select it;
   - Click "Authorize with Google" → system browser opens consent page → after consent the app auto-checks and creates/binds the three calendars "Main / Pending / Bus".
5. Turn all three lights green → "Start background watcher"; check "Start watcher at login" if desired.
6. The home page is the daily report: it auto-refreshes when new mail has been processed (checks DB changes every ~3–4 s and rebuilds automatically).

Config lives in `%APPDATA%\MailSchedule\config.json` (override the folder with env `MAILSCHEDULE_HOME`).
The data directory defaults to the same folder (`schedule.db`, `report.html`, `credentials\`, logs); you can also point the `storage` section at an existing data folder and keep its file names, e.g.:

```json
"storage": {
  "data_dir": "D:\\\\my-schedule",
  "db_file": "schedule.db",
  "report_file": "report.html",
  "ledger_file": "",
  "credentials_dir": ""
}
```

## Command line (dev / advanced users)

```bash
pip install -e ".[full]"
python -m mailctl                 # open the daily report window (= exe home)
python -m mailctl --watch         # background watcher (IMAP IDLE + AI pipeline)
python -m mailctl --report --rebuild --no-open   # rebuild report HTML from the DB only
```

## Build the exe

Requires Windows + Python 3.10+:

```bat
pip install pyinstaller pywebview google-api-python-client google-auth-oauthlib
python packaging\\build_exe.py
:: custom product name:
python packaging\\build_exe.py 日程日报
```

Output: `packaging\\output\\MailSchedule\\MailSchedule.exe` (PyInstaller onedir, icon from `assets/app.ico`; pass a name to produce `packaging\\output\\<name>\\<name>.exe`).
Unsigned, so the first run may trigger Windows SmartScreen ("Unknown publisher") → "More info → Run anyway".

## How it works

```
Gmail (IMAP read-only)
   │ watcher.py: IMAP IDLE push; new mail → emails table summary_kind='pending'
   │             (all inbox mail, no domain whitelist; 40 s debounce batches)
   ▼
pipeline.py → AI API (ai_client.py, OpenAI-compatible /chat/completions)
   │ strict JSON: category / summary / action / deadline / event_time
   │               items[] (with topic) / calendar_events[]
   ├─→ emails: summary, category, deadline
   ├─→ items: structured entries (the report cards)
   ├─→ translations: Chinese description pairs
   ├─→ calsync.py: idempotent Google Calendar push (UID dedupe, ledger write-back)
   └─→ report.py: rebuild report.html (daily report)
   ▼
app.py window: pywebview shows the report; watches DB changes every few seconds, auto-rebuilds + reloads
settings_ui.py: connectivity checks (AI / Gmail / Google)
```

- Ads stay in the DB tagged `广告` and never become items; personal mail is hidden from items by default (both only affect the local mail table, never the report or calendar).
- Calendar rules live in `SYSTEM_PROMPT` in `pipeline.py`: only "company campus-recruiting deadlines / company talks & fairs / interviews & exams / assessment deadlines / explicit registration-open reminders / venue booking confirmations" go to the calendar; ordinary activity deadlines don't.
- Topic filter chips: `Jobs·Grad / Programs·Contests / Talks·Training / Courses / Certs·Exams / Perks / Other`, tagged by AI when extracting items; edit the prompt in `pipeline.py` for your own scenario.

## Layout

```
mailctl/
  app.py           main entry & single window (pywebview): report page + top-right ⚙ settings + pywebview.api
  settings_page.py settings page HTML (shown in the same window)
  settings_ui.py   three connectivity check functions (_check_ai / _check_gmail / _check_google)
  config.py        config / paths (%APPDATA%\MailSchedule)
  ai_client.py     OpenAI-compatible client + token usage accounting
  fetch_gmail.py   Gmail IMAP read-only fetcher (manual backfill)
  watcher.py       IMAP IDLE background watcher + debounce queue
  pipeline.py      AI batching → DB writes → calendar push → report rebuild
  calsync.py / calmgr.py   Google Calendar OAuth / idempotent push / ledger
  report.py        daily report HTML generator (render / filter / cost card)
  assets/notify-mail.ps1   Windows bottom-right notification card
  assets/app.ico           app icon
packaging/         PyInstaller build script
tests/             unit tests (python -m unittest discover tests)
```

## Known limitations

- Gmail only (IMAP + 16-char app password); other IMAP hosts can be changed in `fetch_gmail.py`.
- Google OAuth needs your own GCP project; in testing mode refresh tokens expire in 7 days, publish the app for long-lived tokens (fine for personal use).
- Windows build; the Python core is cross-platform, but the notification card and autostart are Windows-specific.
- "Monthly AI cost" is estimated from deepseek-flash public pricing; adjust the constants in `ai_client.py` for other providers.

## License

MIT


---

## 简体中文

# MailSchedule

把邮箱变成自动化日程管理：**新邮件到 Gmail → 后台实时抓取 → AI 结构化（分类 / 摘要 / 抽取时间地点截止链接）→ 写日程库 → 推送 Google 日历 → 生成本地「日程日报」**。桌面程序，单 exe，所有配置在程序内完成，不需要碰命令行。

> ⚠️ **隐私提示**：启用 AI 处理后，邮件的标题与正文会发送给你在设置里填写的 AI 接口（如 DeepSeek）。请自行评估是否适合你的邮箱内容。程序不发送任何遥测数据；所有凭据只保存在本机 `%APPDATA%\MailSchedule\`。

## 功能

- **实时监听 Gmail**：IMAP IDLE 推送（只读，不标已读、不删信、不发信），断线自动重连；新邮件到达几秒内入库。
- **AI 自动处理**：任何 OpenAI 兼容 `/chat/completions` 接口（DeepSeek / OpenAI / 本地 Ollama 等）批量分析邮件：
  - 七分类：报名确认 / 可报名 / 测评·笔试 / 报名失败 / 行政通知 / 私人 / 广告
  - 抽取条目：名称、主题分类（秋招·求职 / 项目·比赛 / 讲座·培训 / 学业·课程 / 证照·考试 / 福利·资源 / 其他）、时间、地点、截止、链接、中文说明 + 英文原文
  - 判定确定性日程，幂等推送到 Google 日历（主日程 / 待确认 / 校巴 三个日历）
- **本地日程日报**：单文件 HTML，累积式瀑布流、按主题多选筛选（选择会记住）、搜索、待关注/已结束、本月 AI 费用统计。
- **中英文界面切换**：日报页右上角 `EN / 中` 一键切换；设置页顶部语言下拉（中文 / English），两页联动记住。
- **明暗模式**：跟随系统 / 浅色 / 深色 三档循环（两页同一主题、同一记忆）。
- **设置页（同一窗口内的 HTML 页面）**：AI 接口 / Gmail / Google 日历三段配置，每一项都有「测试连通」按钮；三项全绿即可一键启动后台监听、开机自启。
- **桌面通知**：每批处理完成在右下角弹一张不抢焦点的卡片（Windows）。

## 使用（exe）

1. 运行 `MailSchedule.exe`（或自定义打包名如 `日程日报.exe`）。窗口首先显示日程日报；**右上角有 `EN / 中` 语言切换与「⚙ 设置」按钮**，点击后**在同一个窗口内**切到设置页面（左上角「← 返回日程日报」回到主页）。
2. **① AI 接口**：填 Base URL、Model、API Key → 点「测试连通」，出现 ✅ 即通。
3. **② Gmail**：填邮箱地址 + 16 位「应用专用密码」（[申请入口](https://myaccount.google.com/apppasswords)，需先开两步验证）→ 点「测试连接」。
4. **③ Google 日历（可选）**：
   - 到 [Google Cloud 控制台](https://console.cloud.google.com/apis/credentials) 建项目 → 启用 Google Calendar API → 创建「桌面应用」类型的 OAuth 客户端 → 下载 JSON；
   - 点「选择 client_secret.json…」选中它；
   - 点「去 Google 授权」→ 浏览器会打开 Google 授权页 → 同意后窗口自动检测，并自动创建/绑定「主日程 / 待确认 / 校巴」三个日历。
5. 底部三盏灯全绿 → 点「启动后台监听」，需要开机自启就勾选「开机自启监听」。
6. 主页就是日程日报：有新邮件处理完会自动刷新（每 3 秒检查数据库变化，自动重建）。

配置固定保存在 `%APPDATA%\MailSchedule\config.json`（可用环境变量 `MAILSCHEDULE_HOME` 改到别的目录）。
数据目录默认与配置同目录（`schedule.db`、`report.html`、`credentials\`、日志）；也可以在 `storage` 段指向已有数据目录并沿用原有文件名，例如：

```json
"storage": {
  "data_dir": "D:\my-schedule",
  "db_file": "schedule.db",
  "report_file": "report.html",
  "ledger_file": "",
  "credentials_dir": ""
}
```

## 命令行（开发 / 高级用户）

```bash
pip install -e ".[full]"
python -m mailctl                 # 打开日程日报窗口（= exe 主页）
python -m mailctl --watch         # 后台监听（IMAP IDLE + AI 流水线）
python -m mailctl --report --rebuild --no-open   # 只根据数据库重建日报 HTML
```

## 打包 exe

需要 Windows + Python 3.10+：

```bat
pip install pyinstaller pywebview google-api-python-client google-auth-oauthlib
python packaging\build_exe.py
```

产物在 `packaging\output\MailSchedule\MailSchedule.exe`（PyInstaller onedir）。
未做代码签名，首次运行 Windows SmartScreen 会提示「未知发布者」→ 点「更多信息 → 仍要运行」。

## 工作原理

```
Gmail（IMAP 只读）
   │ watcher.py：IMAP IDLE 推送；新邮件写 emails 表 summary_kind='pending'
   │            （全部来信入库，无域名白名单；40 秒防抖合并一批）
   ▼
pipeline.py → AI 接口（ai_client.py，OpenAI 兼容 /chat/completions）
   │ 输出严格 JSON：category / summary / action / deadline / event_time
   │                 items[]（含 topic 主题分类）/ calendar_events[]
   ├─→ emails：摘要、分类、截止
   ├─→ items：结构化条目（日程日报的卡片）
   ├─→ translations：中文说明对照
   ├─→ calsync.py：Google 日历幂等推送（UID 去重，台账回写）
   └─→ report.py：重建 report.html（日程日报）
   ▼
app.py 窗口：pywebview 显示日报；每 3 秒盯库变化自动重建 + 刷新
settings_ui.py：配置页（AI / Gmail / Google 三项测试）
```

- 广告邮件保留在库但标记 `广告`、不会进条目；私人邮件默认不显示条目（都只影响本地的邮件表，不进日报、不进日历）。
- 日历准入规则写在 `pipeline.py` 的 `SYSTEM_PROMPT`：只把「企业秋招网申截止 / 企业宣讲会·招聘会 / 笔试面试 / 测评截止 / 明确开放时刻的报名提醒 / 场地预约确认」写进日历；普通活动报名截止不进。
- 主题分类（筛选 chip）：`秋招·求职 / 项目·比赛 / 讲座·培训 / 学业·课程 / 证照·考试 / 福利·资源 / 其他`，由 AI 在抽取条目时打标，可在 `pipeline.py` 的 prompt 里按自己场景改。

## 目录

```
mailctl/
  app.py           主入口 & 单窗口（pywebview）：日报页 + 右上角 ⚙ 设置 + pywebview.api
  settings_page.py 设置页面 HTML（同一窗口内切换显示）
  settings_ui.py   三个连通性检测函数（_check_ai / _check_gmail / _check_google）
  config.py        配置/路径（%APPDATA%\MailSchedule）
  ai_client.py     OpenAI 兼容客户端 + token 用量记账
  fetch_gmail.py   Gmail IMAP 只读取信（供手动补录用）
  watcher.py       IMAP IDLE 后台监听 + 防抖队列
  pipeline.py      AI 批处理 → 写库 → 推日历 → 重建日报
  calsync.py / calmgr.py   Google 日历 OAuth / 幂等推送 / 台账
  report.py        日程日报 HTML 生成（渲染/筛选/费用卡）
  assets/notify-mail.ps1   Windows 右下角通知卡片
  assets/app.ico          应用图标
packaging/         PyInstaller 打包脚本
tests/             单元测试（python -m unittest discover tests）
```

## 已知边界

- 只面向 Gmail（IMAP + 16 位应用专用密码）；其它 IMAP 邮箱可改 `fetch_gmail.py` 的 host。
- Google OAuth 需要自己建 GCP 项目；测试模式下 refresh token 7 天有效，发布应用后长期有效（个人自用可发布）。
- Windows 打包；代码主体是跨平台的 Python，但通知卡片与开机自启是 Windows 实现。
- `AI 费用` 按 deepseek-flash 的公开价目估算，换别的服务商请自行调整 `ai_client.py` 的价格常量。

## License

MIT