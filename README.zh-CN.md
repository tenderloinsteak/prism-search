# Prism Search <img src="docs/assets/prism.svg" alt="" width="76" align="right">

[English](README.md) · [한국어](README.ko.md) · [日本語](README.ja.md) · [简体中文](README.zh-CN.md)

[![PyPI](https://img.shields.io/pypi/v/prism-search.svg)](https://pypi.org/project/prism-search/) [![CI](https://github.com/tenderloinsteak/prism-search/actions/workflows/ci.yml/badge.svg)](https://github.com/tenderloinsteak/prism-search/actions/workflows/ci.yml) [![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE) [![MCP Registry](https://img.shields.io/badge/MCP%20Registry-io.github.tenderloinsteak%2Fprism--search-0f766e.svg)](https://registry.modelcontextprotocol.io/v0.1/servers?search=prism-search)

![Prism Search — 为 AI 网页搜索提供更多依据。](docs/assets/social-preview.png)

**并行核验最多 50 个 URL，将数 MB HTML 压缩为一张精简事实表；同时为没有联网搜索的本地智能体提供免 API 密钥的免费搜索。**

使用 [uv](https://docs.astral.sh/uv/) 和 Python 3.11 或更高版本在本地运行。无需 API 密钥、注册、Docker 或下载模型。MIT 许可证。

## 用 uv 试一下

以下命令通过 `uvx` 直接运行 PyPI 包。首次运行时会安装依赖。

在 Claude Code、Antigravity 或 Codex 中，不必逐条抓取链接消耗上下文。将需要确认的 1–50 个链接一次性交给 Prism，即可在单次调用中拿到摘录、日期、跨域名重定向与 GitHub/PyPI/npm/crates.io 元数据表（例如 3,759 KB HTML → 4.5 KB 表格）。

```sh
uvx prism-search verify https://github.com/encode/httpx https://pypi.org/project/httpx/ \
  --goal 'Python httpx latest release and license' --no-expand-hubs --fast --format table
```

如果本地模型没有联网搜索，直接把问题交给 Prism。它会返回链接和正文摘录，供模型回答时参考。

```sh
uvx prism-search 'Python httpx latest release and license' --temporality versioned --fast
```

[连接智能体](#在智能体中使用) · [Python SDK](#在-python-中使用) · [基准测试](#实测结果)

[![Prism Verify 终端演示。输入 4 条 URL，读取 11 个页面，生成 4.5 KB 表格，并显示 codeium.com 到 devin.ai 的重定向。](docs/assets/terminal-demo.svg)](#url-批量核对演示)

## 在智能体中使用

有网页搜索的智能体可以使用核验模式。它提供两个工具，默认在 5 秒预算内检查传入的链接，需要进一步跟进时再开启链接扩展。给没有搜索功能的本地 MCP 客户端接入时，使用完整模式。

**Claude Code / Codex**

```sh
claude mcp add prism-search -- uvx prism-search serve --mode verify
codex mcp add prism-search -- uvx prism-search serve --mode verify
```

**Antigravity**

在 IDE 中打开 MCP Servers → Manage MCP Servers → View raw config，把下面的条目合并到现有配置中。

```json
{
  "mcpServers": {
    "prism-search": {"command": "uvx", "args": ["prism-search", "serve", "--mode", "verify"]}
  }
}
```

[Google Antigravity MCP docs](https://antigravity.google/docs/mcp) · **Claude Desktop / Cursor**

Claude Desktop 和 Cursor 也可使用同样的 JSON。需要完整模式时，去掉最后两个参数。

```sh
uvx prism-search serve
```

如需让智能体知道何时调用 Prism，可以安装随附技能。请指定客户端（`claude-code`、`cursor`、`codex`、`antigravity`、`gemini-cli`、`windsurf`、`hermes`），或用 `--client detected` 安装到本机检测到的所有客户端。

```sh
uvx prism-search setup --skill-only --client claude-code
```

## URL 批量核对演示

2026 年 12 月 4 日实测。提交 4 条 URL，读取 11 个页面，其中 7 个来自输入页面上的链接。Prism 将 3,759 KB HTML 汇总成 4.5 KB 的表格，并记录了从 codeium.com/pricing 到 devin.ai/pricing 的重定向。结果与耗时取决于站点的实际响应。每次最多可提交 50 条 URL。

<details>
<summary>查看演示命令</summary>

```sh
uvx --from prism-search prism-verify \
  https://codeium.com/pricing \
  https://aisubscriptioncomparison.com/pricing/windsurf/ \
  https://www.verdent.ai/guides/windsurf-vs-cursor-2026 \
  https://usagebar.com/blog/cursor-pricing-and-rate-limits \
  --goal 'Windsurf Pro and Cursor Pro monthly pricing 2026' --format table
```

</details>

## 带截止时间过滤的实时搜索（`prism-search`）

查询：`Christmas markets in New York dates`，于 2026 年 12 月 6 日（EST）运行。

**普通关键词搜索**返回链接。下面按顺序列出针对匿名美国请求的 Bing 前 8 条结果，抓取时间为 Prism 运行前一分钟：

```text
NYC Christmas Markets 2026-2027: Bryant Park & Dates              wonderfulwanderings.com
Christmas & Holiday Markets in New York 2026: Dates & Hours       bestchristmasmarketsusa.com
NYC Holiday Markets 2026: Dates, Hours, Which to Pick             newyorkexplained.com
New York Christmas: 2026 NYC Holiday Season Guide                 mychristmasinnewyork.com
Christmas markets in New York: where to go in 2026                winterfestivalnewyork.com
NYC Christmas Markets 2026: Dates for Every Market                museenyc.com
NYC Holiday Market Calendar 2026: Dates & Hours                   newyork.christmas
Christmas Markets in New York City - Free Tours by Foot           freetoursbyfoot.com
```

每个标题都写着 2026，但标题不等于日期。智能体仍然需要逐个打开链接、找到日期，并判断这些日期现在是否适用。

**Prism Search** 返回它已经读过的页面，并附上在每个页面中找到的日期：

```text
$ prism-search "Christmas markets in New York dates" --region us --live --must-be-active
satisfied · 8 results kept (target 8) · 5.3 s · lexical scoring

[1] Christmas & Holiday Markets in New York 2026: Dates & Hours
    https://bestchristmasmarketsusa.com/states/new-york/
    active, until 2027-01-04 (page also says: closed) · via bing_web
    Christmas & Holiday Markets in New York 2026 45 Christmas and holiday markets in New York, 41 with 2026 dates confirmed by the organizer. Most searched: Union Square Christmas Mar…

[5] NYC Holiday Markets 2026: Dates, Hours, Which to Pick
    https://www.newyorkexplained.com/guides/nyc-holiday-markets/
    active, until 2027-01-03 (page also says: closed) · via bing_web
    Where the prices and rules above come from. Check them yourself: - Bryant Park: Bank of America Winter Village — 2026 dates and hours - Grand Central Terminal: Holiday Fair — 2026…

[7] The best holiday markets in NYC to find the perfect gift
    https://www.timeout.com/newyork/shopping/holiday-markets-in-new-york-city
    active, until 2027-01-02 (page also says: closed) · via bing_web
    3. Address: Broadway from 32nd to 36th Streets in Herald Square Dates: Main market opens December 3, 2026 through January 2, 2027. Hours are Monday through Saturday, 11am to 8pm; …
(5 more)

sources: 3 answered, 1 stopped at the time limit
handles: fr_27e093e2 (search) · ev_b2be66bd (evidence)
read: prism-search inspect ev_b2be66bd --view passages
```

这次运行也记录了它排除了哪些页面。`prism-search inspect ev_b2be66bd` 的输出如下：

```text
filtered: 2 expired, 0 duplicates, 2 login walls, 2 JavaScript-only
```

对于一个涵盖多个市集的页面，`until` 是 Prism 在该页面上找到的最晚日期，而不是某一个市集的结束日期。`(page also says: closed)` 表示页面上某处出现了表示关闭的词。在 Time Out 上，它来自“closed for Thanksgiving”，而不是来自一个已关闭的市集。

Prism Search 也会出错，所以它的每个判断都可以查看。`prism-search inspect ev_b2be66bd --view expired` 会列出它丢弃的两个页面。其中一个是 2012 年的 Hacker News 帖子。另一个是 Bing 的第 4 条结果，即“2026 NYC Holiday Season Guide”。它把联合广场市集的日期写成“November 12 through December 24”，没有年份，而页面元数据表明它发布于 2024 年。因此，Prism 把这个日期范围理解为 2024 年，并将该页面标记为已过期。补全年份的规则现已修正：标题或 URL 中更新的年份优先，同一页面现在会保留为 `active, until 2026-12-24`。保留页面中的第 8 条结果是一篇关于洛克菲勒中心圣诞树点灯的新闻文章，而不是市集。参见[已知限制](#已知限制)。

区域包也会搜索韩语和日语来源。[韩语 README](README.ko.md#마감-필터링-라이브-검색-prism-search) 展示了针对首尔圣诞市集、对照 Naver 结果的相同检查。

## CLI 与本地证据

```sh
uvx prism-search doctor
uvx prism-search "Python 3.14 what's new" --fast
uvx prism-search "free exhibitions in New York this month" --region us --live --must-be-active
```

`--fast` 将搜索时间预算设为 5 秒。在终端中输出文本，通过管道传递时输出 JSON。每次搜索都会输出两个句柄：`fr_…` 用于扩展同一个搜索，`ev_…` 用于离线读取已保存的证据。

运行下面的命令时，请换成你自己的搜索结果中显示的句柄。

```sh
uvx prism-search expand fr_27e093e2                       # 用新措辞、链接和其他语言扩展
uvx prism-search inspect ev_b2be66bd --view passages      # 读取保留的结果（无需联网）
uvx prism-search inspect ev_b2be66bd --view expired       # 查看被排除的结果及原因
```

## 在 Python 中使用

在 uv 项目中运行 `uv add prism-search` 安装 SDK。

```python
from prism_search import search, verify

result = search("Python 3.14 what's new", time_budget_s=5)
table = verify(
    ["https://github.com/encode/httpx", "https://pypi.org/project/httpx/"], goal="httpx license"
)
for item in table["results"]:
    print(item["title"], item["final_url"], item.get("source_facts", {}))
```

`search()` 和 `verify()` 接受与 MCP 工具相同的选项（`region`、`temporality`、`must_be_active`、`expand_hubs` 等）。多次调用或在异步代码中使用时，请用 `PrismClient`：`async with PrismClient() as c: await c.averify(...)`。

## 功能

| | |
|---|---|
| **17 个免密钥来源** | Naver 网页与博客、Yahoo! JAPAN、Bing 网页与新闻、Google 新闻 RSS、DuckDuckGo、Wikipedia、Wikidata、Hacker News、Stack Exchange、GitHub、OpenAlex、Crossref、PubMed、arXiv,以及用于版本问题的 PyPI、npm、crates.io、RubyGems 注册表。地区包按 `kr`、`jp`、`us`、`eu`、`global` 选择来源。 |
| **先读再返回（HTML 与 PDF）** | 抓取网页和公开 PDF（`pypdf`），提取保留表格、代码块与链接的整洁 Markdown（`--format markdown`、`inspect --view markdown`）以及日期。加上 `--render auto` 可调用本地 Chrome 或 `prism-search[browser]` 渲染 JS SPA 页面。 |
| **可核对的日期** | 页面有可识别的日期时，Prism 会记录原文和解析出的时间范围。每个结果都会标注状态（`active`、`closing_soon`、`upcoming`、`expired`、`unknown`）。使用 `--must-be-active` 时，过期页面会被过滤，并保留在 `expired` 视图中。 |
| **可扩展的搜索** | 搜索状态保存在本地 SQLite 中。`expand` 会用页面中发现的术语、链接和其他语言名称扩展同一个搜索，不会重复抓取已访问的 URL。 |
| **如实的覆盖报告** | 每个响应都会报告哪些来源有响应、哪些被限流，以及搜索停止的原因（`saturation_diagnosis`）。搜索可能返回 0 条结果，此时也会如实说明。 |

## 实测结果

以下分别列出 URL 核验和逐步扩展搜索的测量结果。

1. **跨领域验证基准测试（`benchmarks/verify_eval.py`）：** 在 20 个互不相关的行业（定价、税务、开源、医疗、电动车、AI、旅游、签证等）共 100 个离线用例上测得：

| 指标 | 实测结果 |
|---|---|
| 用例数 / 领域数 / 崩溃数 | 100 用例 / 20 领域 / 0 崩溃 |
| 2-hop 准确率（无关页与导航泄露） | **100.0%**（99/99 命中，0 导航泄露，0 误扩） |
| `schema.org` JSON-LD 召回率 | **100.0%**（100/100） |
| 过期页面漏过（`--must-be-active`） | **0 条** |
| 空壳 SPA 检出率（`JS_REQUIRED`） | **100.0%**（100/100） |

这些用例使用同一个合成页面模板，只替换各领域的文本。它们是解析器和过滤器的回归测试，并不衡量真实网页上的准确率。真实网页的误报率尚未测量。

2. **渐进式搜索基准测试（[40 题基准测试](benchmarks/README.md)）：** 覆盖韩国、日本、美国、欧洲和全球问题（进行中的活动与截止日期、特定版本的问题，以及“不知道名称的概念”类问题），比较一次搜索（single shot）与一步自动扩展（progressive）。于 2026 年 12 月 4 日（UTC）运行，用例错误为 0，两次运行都可以从记录的观测值复现。

| 评分方式 | 有结果的用例 | 确认有效日期的实时槽位（共 72） | 返回的过期结果 | 前 5 个术语中命中的概念（共 16） |
|---|---|---|---|---|
| 词法（默认，0 MB） | 30 → 34 | 11 → 22 (30.6%) | 22 条中 0 条 | 10 → 10 (62.5%) |
| 神经网络（可选，ONNX） | 29 → 34 | 15 → 21 (29.2%) | 21 条中 0 条 | 9 → 9 (56.3%) |

作为对照，在 Prism 过滤之前最先抓取的 8 个页面（raw Ring 0）中，词法运行有 48 个中的 20 个是过期页面，神经网络运行有 46 个中的 19 个。日期和结束用语由 Prism 自己的抽取器判定，而不是人工审核，因此“0 条过期”的含义是“Prism 自己识别为过期的页面为 0 条”。完整的分子、分母和逐用例数据见[词法报告](benchmarks/results/report.md)和[神经网络报告](benchmarks/results-neural/report.md)。

## 已知限制

- **根据截止日期和明确的结束说明判断。** “Registration is closed”等明确的句子可作为结束证据。“closed”“ended”“조기마감”等单独出现时只作为提示。含义不明确的日期会保留为日期提及。没有年份的日期范围会按页面的发布日期补全年份；如果标题或 URL 写有更新的年份（最多到下一年），则使用该年份。为新一季改写、发布日期元数据未更新且标题和 URL 中都没有年份的页面，仍可能被判为已过期。可用 `inspect <ev_…> --view expired` 查看排除记录。
- **结果会变化。** 来源会限流、调整顺序或删除页面。上面的数字只代表一天的测量。
- **JavaScript 渲染为可选项（`--render auto`）。** 默认仅报告需要 JS 的页面和登录墙 URL；启用 `--render auto` 后会调用本机 Chrome / Chromium / Edge / Brave 或 `prism-search[browser]`（Playwright）渲染 SPA，但不会绕过验证码或登录墙。
- **`--fast` 是搜索预算，不是严格的运行时间上限。** 在默认词法模式下接近 5 秒，可选的神经网络模式会增加 CPU 时间。
- **读取 HTML 的来源可能失效。** Naver、Yahoo! JAPAN、Bing 和 DuckDuckGo 通过公开 HTML 或 RSS 读取，可能在没有通知的情况下变化。
- **部分搜索页面不允许自动访问。** Bing、Yahoo! JAPAN 和 Naver 搜索的 robots.txt 禁止自动客户端访问，Naver 还明确禁止 AI 检索增强（RAG）。Prism 只在用户执行搜索时以浏览器 User-Agent 发出请求。如需严格遵守这些规则，请用 `PRISM_DISABLED_SOURCES` 关闭相应来源（例如 `naver_web,naver_view,bing_web,yahoo_jp_web`），或使用下方的官方 Naver 搜索 API 密钥。
- **不使用系统代理设置。** 每个请求直接连接通过 SSRF 检查的地址，因此会忽略 `HTTP_PROXY`、`HTTPS_PROXY`。只能通过代理访问外网的网络无法抓取页面。

## 可选功能

以下都不是必需的。

| 选项 | 增加的功能 |
|---|---|
| `prism-search[browser]` | 本机未安装 Chrome / Chromium / Edge / Brave 时，为 `--render auto` / `--render always` 提供 Playwright 回退。按需执行一次 `playwright install chromium` 即可。 |
| `prism-search[neural]` | 使用 `intfloat/multilingual-e5-small`（约 120 MB）进行多语言排序。先运行一次 `uvx --from 'prism-search[neural]' prism-search setup --model-only`，并在 MCP 命令中同样加上 `--from 'prism-search[neural]'`。模型就绪前，搜索以词法模式响应。 |
| `NAVER_CLIENT_ID`、`NAVER_CLIENT_SECRET` | 使用免费的官方 Naver 搜索 API（每天 25,000 次）替代 HTML。 |
| `PRISM_DISABLED_SOURCES` | 按名称关闭内置来源，用逗号分隔（`prism-search doctor` 会列出名称）。 |
| `GH_TOKEN` | 提高 GitHub 搜索的限流上限。 |
| `PRISM_SEARXNG_URL` | 把你自己的 SearXNG 实例（需开启 JSON 输出）加入来源。 |
| `PRISM_CACHE_DIR`、`PRISM_MAX_CACHE_MB` | 修改缓存位置或 256 MB 的上限。 |

## 隐私与安全

Prism Search 在本地运行。搜索会向选定的来源发送查询。验证会读取你提供的公开 URL，开启链接扩展后也会访问相关链接。抓取时会解析 DNS 并阻止私有、回环和链路本地地址，最多跟随 5 次重定向，每个页面最多读取 2 MiB。URL 中的凭据会在保存前删除。缓存位于 `~/.cache/prism-search`；`--ephemeral` 只在内存中保留会话，`prism-search clear-cache` 删除全部记录。

更多信息：[架构](docs/ARCHITECTURE.md) · [基准测试规程](benchmarks/README.md) · [发布指南](docs/RELEASE.md) · [更新日志](CHANGELOG.md)

[MIT 许可证](LICENSE)

遇到读取错误？可以[提交 Issue](https://github.com/tenderloinsteak/prism-search/issues/new/choose)，或查看[贡献指南](CONTRIBUTING.md)。

用你手头的链接试试。如果 Prism 对你有帮助，欢迎在 [GitHub 上加星](https://github.com/tenderloinsteak/prism-search)。
