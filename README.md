# 飘投资 · P-Investing 研究库

个人投资研究的永久知识库网站，并带有自动更新的美股动量追踪工具。
全文搜索，手机可安装（PWA），离线可查。

## 日常用法

在 Claude Code 或 Codex 里做完分析后说一句 **「记录到网站」**，AI 会按
[CLAUDE.md](CLAUDE.md) / [AGENTS.md](AGENTS.md) 里的规则把内容写入
`content/<分类>/` 并运行 `python record.py` 发布。

手动操作也一样：写 md 文件 → `python record.py`。

## 本地预览

```
python build.py
python -m http.server 8000 -d docs
# 打开 http://localhost:8000
```

## 发布到 GitHub Pages（一次性设置）

1. 在 github.com 新建仓库 `p-investing`（Private 也可以，但 Pages 网站本身公开）
2. 本目录下执行：
   ```
   git remote add origin https://github.com/<你的用户名>/p-investing.git
   git push -u origin main
   ```
   首次推送会弹出浏览器登录 GitHub 授权。
3. 仓库页面 → Settings → Pages → Source 选 `Deploy from a branch`，
   Branch 选 `main`，目录选 `/docs`，保存。
4. 一两分钟后网站上线：`https://<你的用户名>.github.io/p-investing/`

## 手机安装（一次性）

- **iPhone**：Safari 打开网站 → 分享 → 添加到主屏幕
- **Android**：Chrome 打开网站 → 菜单 → 安装应用

安装后图标出现在桌面，联网打开会自动同步最新内容；之后**没有网络也能
打开查询**（显示最后一次同步的全部内容，搜索也可用）。

## 结构

```
content/          研究笔记（Markdown + frontmatter），永久档案
  companies/      公司基本面、动态数据、新闻
  industries/     行业研究
  options/        期权研究
  macro/          宏观经济
  history/        经济历史
build.py          content → docs/data.json，并更新离线缓存版本
record.py         构建 + git 提交 + 推送（= 发布）
docs/             网站本体（GitHub Pages 从这里发布）
```

## 每周新闻与信息追踪

网站导航中的“每周信息”汇总半导体、VC、AI 研究、公司与行业深度、亚洲供应链、能源基础设施、生物科技和高频信号来源。页面提供周次归档、来源/类别/梯队/费用筛选和来源抓取健康状态。每篇信息都有独立研究卡片，包含中文内容摘要、核心判断、投资影响、来源证据、可能受益/承压环节、后续验证项、风险、证据范围与置信度。

`.github/workflows/weekly-news.yml` 在每周一 08:05（新加坡时间）运行。来源注册表位于 `tools/weekly_news_sources.json`，抓取器位于 `tools/weekly_news_tracker.py`，逐篇分析器位于 `tools/weekly_news_analyzer.py`。系统优先读取官方 RSS/Atom；没有可用 Feed 时读取公开索引页。分析时可临时读取公开正文，但仓库只保存标题、链接、短公开摘要和分析结果，不保存文章正文，也不绕过登录或付费墙。拿不到正文时会明确标为“公开摘要”或“仅标题”，并降低置信度。

自动任务配置 `OPENAI_API_KEY` 后会通过 Responses API 的结构化输出增量分析新增或变化的文章，默认模型为 `gpt-6-luna`，也可用仓库变量 `NEWS_ANALYSIS_MODEL` 修改。没有模型密钥时仍会生成逐篇、来源标注的提取式卡片；之后配置密钥会自动升级这些低置信度记录。分析缓存按文章公开元数据哈希保存在 `data/weekly_news/analyses.json`。

少数动态索引页或付费墙页面若无法被自动解析，可在 `data/weekly_news/editorial_overrides.json` 保存基于公开页面核验的结构化卡片。分析器会按文章元数据与覆盖内容的双重哈希重放这些修订，避免后续定时任务把已核验内容降级。

本地可复现：

```
python tools/weekly_news_tracker.py
python tools/weekly_news_analyzer.py --provider auto --week latest
python build.py
```

本地安装 Ollama 后也可以完全离线生成模型分析：

```
ollama pull qwen3:1.7b
python tools/weekly_news_analyzer.py --provider ollama --model qwen3:1.7b --week latest
```

## AI 行业景气度每周监测

网站会在每周一 07:15（新加坡时间）自动生成一期 AI 行业景气度周报，保留历史快照，并重建 GitHub Pages 数据。自动化入口是 `.github/workflows/ai-weekly.yml`，核心口径和数据源位于 `tools/ai_weekly_sources.json`。

本地可用以下命令复现：

```
python tools/ai_weekly_tracker.py
python build.py
```

自动抓取包括 GPU 云报价、SEC 财务数据、OpenRouter 模型目录、Hugging Face 下载量、GitHub 开源项目和市场风险指标。电话会中的 CapEx 指引、RPO、付费席位、HBM 长约、大集群真实成交价和通电 MW 保留为人工复核项；来源失效时会在周报中明确标记，不静默填充未知数据。

## 热门趋势每周追踪

导航中的“热门趋势追踪”（`#/trends`）每周比较行业、主题、国家和资产方向，给出综合分、阶段、市场环境、排名变化与强势个股。方向与代表股名单在 `tools/trend_universe.json`，计算在 `tools/trend_tracker.py`（仅用标准库），测试在 `tools/test_trend_tracker.py`。

`.github/workflows/trend-weekly.yml` 的目标是每周五新加坡时间 18:00 前完成，使用周四美股收盘数据。GitHub 的定时任务经常延迟数小时，因此当天安排三次启动：第一次成功即发布，其余自动跳过。基准或超过一成方向缺数据时任务失败，网站保留上一期。每期结果存于 `data/trend_tracker/history.json`。

```
python tools/test_trend_tracker.py
python tools/trend_tracker.py
```

## 动量追踪每日更新

网站导航提供两个独立入口：“10倍股雷达”和“动量移动追踪”。前者完整呈现 33 项增长、质量、估值、催化和结论指标，后者完整呈现 51 项现货、期权、期限、Gamma、波动和结论指标。页面支持代码/公司搜索、行业与信号筛选、分数/市值/估值/增速阈值、全字段排序、分页、行级明细和全字段 CSV 导出。

“10倍股雷达”内置使用指南、完整方法论和交互式权重实验室。研究优先级三项权重、经营质量五维权重及三类风险扣分均可调整，也可直接选择原版平衡、成长优先、质量优先或催化动量预设。浏览器会按当前权重即时重算全部股票的经营质量分、研究优先级分、状态和排名；参数只保存在当前设备的浏览器中，并会继续应用于后续每日更新的数据。

10倍股基准池位于 `tools/tenx_universe.txt`，共 2,345 个唯一股票代码，完整对应 2026-08-08 核对版的“全量股票池”。每日任务会处理全部代码，而不是只取市值靠前的精选样本；公开接口暂时取数失败的股票仍保留在页面并显示数据不足。仓库仅保存代码清单及公开数据计算结果，不保存账号、会话、原始附件、付费评分或报告原文。

`.github/workflows/momentum-daily.yml` 会在每个美股交易日收盘后自动运行。数据由 `tools/momentum_tracker.py` 从公开的 Nasdaq 股票筛选器和 Yahoo Finance JSON 数据计算，不使用或保存任何第三方订阅账号、会话或付费附件。需要完整期权链、Gamma、Reddit 或分析师预期历史的指标会保留列位并显示“待授权源”，不会生成猜测值。可在本地复现：

```
python tools/momentum_tracker.py
```
