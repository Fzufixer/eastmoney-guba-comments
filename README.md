<div align="center">

<img src="assets/icon.svg" width="88" alt="Eastmoney Guba Skill icon">

# 东方财富股吧数据采集 Skill

**一句话获取 A 股股吧主帖、一级评论、楼中楼及历史讨论，自动导出 CSV。**

Eastmoney Guba Comments · AI Agent Skill / Python CLI

[![Latest release](https://img.shields.io/github/v/release/Fzufixer/eastmoney-guba-comments?style=flat-square)](https://github.com/Fzufixer/eastmoney-guba-comments/releases/latest)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white)](#-命令行使用)
[![Stars](https://img.shields.io/github/stars/Fzufixer/eastmoney-guba-comments?style=flat-square&logo=github)](https://github.com/Fzufixer/eastmoney-guba-comments/stargazers)
[![Follow](https://img.shields.io/github/followers/Fzufixer?style=flat-square&logo=github&label=Follow%20Fzufixer)](https://github.com/Fzufixer)

[**📦 下载 Skill**](https://github.com/Fzufixer/eastmoney-guba-comments/releases/latest) · [**⭐ Star 支持一下**](https://github.com/Fzufixer/eastmoney-guba-comments) · [**关注作者**](https://github.com/Fzufixer) · [报告问题](https://github.com/Fzufixer/eastmoney-guba-comments/issues)

如果这个项目对你的投研、量化研究或数据分析有帮助，欢迎点亮右上角的 **Star**，并关注 **[@Fzufixer](https://github.com/Fzufixer)**。你的支持是继续打磨金融 AI 工具的动力！

</div>

---

## ✨ 能做什么

- **不仅抓主帖**：同时采集公开的一级评论、楼中楼，保留原帖与回复的关联。
- **支持历史查询**：按六位股票代码与起止日期读取；评论按其发表时间筛选，而非主帖日期。
- **长任务可恢复**：SQLite 保存采集进度，自动分批，真正中断后使用同一数据库继续；避免重复启动。
- **默认无需浏览器**：HTTP 模式仅使用 Python 标准库，无需 Cookie 或登录；可选 Playwright 浏览器模式。
- **直接分析**：UTF-8 BOM CSV 便于 Excel、Python 和其他数据分析工具读取。
- **诚实报告缺口**：输出层级数量与任务状态，遇到身份验证或访问限制停止，不把可见样本当作全量。

## 📸 实际使用演示

### 1. 用自然语言交给 AI

示例：贵州茅台（600519），2026 年 12 月 22 日约 17:00 的一次采集展示：164 条主帖、113 条一级评论、26 条楼中楼。

![AI Agent 中查询股吧及整理表格](docs/screenshots/agent-demo.png)

### 2. 查询历史日期

示例：紫金矿业（601899），2026 年 11 月 11 日的一次历史采集展示。

![紫金矿业历史日期查询及数量统计](docs/screenshots/historical-query.png)

### 3. 表格预览

![股吧数据导出表格预览](docs/screenshots/spreadsheet-preview.png)

> 图片为使用时的演示记录，数量随查询时间及平台可见数据变化。截图中 Excel 表格由 Agent 在 CSV 基础上整理，Skill 本身直接导出 CSV。

## 🚀 安装与使用

### 方式 A：安装为 AI Skill（推荐）

1. 打开 [Releases](https://github.com/Fzufixer/eastmoney-guba-comments/releases/latest)，下载 `eastmoney-guba-comments-v1.0.0.zip`。
2. 使用支持 Agent Skills 的客户端导入 ZIP，或将解压后的 `eastmoney-guba-comments/` 文件夹放入该客户端的 Skills 目录（具体入口以客户端为准）。
3. 使用自然语言提出查询，例如：

```text
查询贵州茅台今天的股吧，包含主帖、一级评论和楼中楼，整理成 CSV。
获取紫金矿业 2026 年 11 月 11 日的全部可见讨论。
抓取 600519 从 2026 年 11 月 1 日至 11 月 30 日的评论，保留回复关系。
```

### 💻 命令行使用

环境：Python 3.10+。默认 HTTP 模式无需安装第三方依赖。

```bash
git clone https://github.com/Fzufixer/eastmoney-guba-comments.git
cd eastmoney-guba-comments
python scripts/guba.py 601899 --start 2026-11-11 --end 2026-11-11 --db 601899.sqlite --csv 601899.csv
```

| 参数 | 说明 |
|---|---|
| `--mode all` | 默认：主帖 + 一级评论 + 楼中楼 |
| `--mode posts` | 仅主帖 |
| `--mode comments` | 仅回复 |
| `--start / --end` | 北京时间日期（含首尾）；默认最近 7 个自然日 |
| `--db / --csv` | SQLite 进度库与 CSV 路径（必填） |
| `--single-batch` | 只处理一批 |
| `--full-scan` | 禁用日期提前终止，历史穷尽扫描（使用新数据库，可能耗时很长） |
| `--retry-failed` | 补查有缺口的帖子一次 |
| `--source browser` | 手动选择旧浏览器模式，需 Playwright 与可用 Chromium/Chrome/Edge |
| `--delay` | 请求间隔，默认 1.5 秒，至少 1 秒 |

长查询中断后，用原始股票、日期、采集来源和数据库路径再次运行同一命令。不要同时运行多个进程写同一个数据库。

## 📊 输出字段

| 类型 | 关键字段 |
|---|---|
| 原帖 | `post_id`, `post_title`, `post_url`, `post_time_cn`, `post_author`, `views`, `post_comment_count` |
| 评论 | `comment_id`, `comment_time_cn`, `comment_text`, `comment_author`, `likes` |
| 回复关系 | `level`（0 主帖 / 1 一级 / 2 楼中楼）, `root_comment_id`, `reply_to_comment_id`, `reply_to_user` |
| 其他 | `shares`, `last_update_cn` |

未由接口提供的字段留空，不猜测。最终 JSON 中 `status=complete` 表示程序的可见扫描完成；`partial`、`stopped` 或 `paused` 应结合缺口和进度解释。退出码 0 也可能有缺口。

## 📁 项目结构

```text
eastmoney-guba-comments/
├── SKILL.md              # Agent 使用说明
├── agents/openai.yaml    # Agent 配置
├── assets/icon.svg       # Skill 图标
├── scripts/guba.py       # 采集、续跑、CSV 导出
└── docs/screenshots/     # 实际使用演示
```

## 注意事项

本项目为非官方研究工具，与东方财富无隶属关系；请遵守网站规则和适用法律，仅在授权与合理范围内处理公开数据，不绕过身份验证、访问限制或速率限制，不公开散布个人信息。历史分页上限、删帖、隐藏内容和实时变动均可能影响覆盖率，无法保证平台全量。输出供研究使用，不构成投资建议。

参考项目与接口说明见 [SKILL.md](SKILL.md)，感谢 [guba-consensus](https://github.com/youngcypress/guba-consensus)、[EastMoney_Crawler](https://github.com/zcyeee/EastMoney_Crawler) 与 [eastmoney-cli](https://github.com/wonchermaine960/eastmoney-cli)。

---

<div align="center">

**喜欢这个项目？请给一个 ⭐ Star，并关注 [@Fzufixer](https://github.com/Fzufixer)。**

欢迎通过 [Issues](https://github.com/Fzufixer/eastmoney-guba-comments/issues) 分享反馈与改进建议。

</div>
