# Prism Search <img src="docs/assets/prism.svg" alt="" width="76" align="right">

[English](README.md) · [한국어](README.ko.md) · [日本語](README.ja.md) · [简体中文](README.zh-CN.md)

[![PyPI](https://img.shields.io/pypi/v/prism-search.svg)](https://pypi.org/project/prism-search/) [![CI](https://github.com/tenderloinsteak/prism-search/actions/workflows/ci.yml/badge.svg)](https://github.com/tenderloinsteak/prism-search/actions/workflows/ci.yml) [![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE) [![MCP Registry](https://img.shields.io/badge/MCP%20Registry-io.github.tenderloinsteak%2Fprism--search-0f766e.svg)](https://registry.modelcontextprotocol.io/v0.1/servers?search=prism-search)

![Prism Search — AI Web検索のための根拠収集。](docs/assets/social-preview.png)

**最大 50 件の URL を並列検証して数 MB の HTML を 1 枚のコンパクトな根拠表に圧縮し、Web 検索のないローカルエージェントには API キー不要の無料検索を提供します。**

[uv](https://docs.astral.sh/uv/) と Python 3.11 以上でローカル実行できます。API キー、登録、Docker、モデルのダウンロードは不要です。MIT ライセンス。

## uv で試す

以下のコマンドは PyPI パッケージを `uvx` で直接実行します。初回に依存パッケージをインストールします。

Claude Code、Antigravity、Codex でリンクを 1 件ずつ開いてコンテキストを消費する必要はありません。確認したい 1〜50 件の URL をまとめて Prism に渡せば、抜粋・日付・ドメインリダイレクト・GitHub/PyPI/npm/crates.io メタデータを 1 枚の表で返します（例: 3,759 KB HTML → 4.5 KB 表）。

```sh
uvx prism-search verify https://github.com/encode/httpx https://pypi.org/project/httpx/ \
  --goal 'Python httpx latest release and license' --no-expand-hubs --fast --format table
```

Web 検索機能のないローカルモデルでは、質問を直接 Prism に渡せます。回答の根拠に使えるリンクと本文の抜粋が返ります。

```sh
uvx prism-search 'Python httpx latest release and license' --temporality versioned --fast
```

[エージェントと連携](#エージェントから使う) · [Python SDK](#python-から使う) · [ベンチマーク](#計測結果)

[![Prism Verify のデモ。入力 URL 4 件から 11 ページと 4.5 KB の表を取得し、codeium.com から devin.ai への転送を表示。](docs/assets/terminal-demo.svg)](#url-一括確認のデモ)

## エージェントから使う

Web 検索機能がある場合は検証モードを選びます。利用できるツールは 2 つです。最初は指定 URL を 5 秒の予算で調べ、必要に応じてリンクをたどる設定を有効にできます。検索機能のないローカル MCP ホストでは全機能モードを使います。

**Claude Code / Codex**

```sh
claude mcp add prism-search -- uvx prism-search serve --mode verify
codex mcp add prism-search -- uvx prism-search serve --mode verify
```

**Antigravity**

IDE の MCP Servers → Manage MCP Servers → View raw config を開き、既存の設定に以下の項目を追加します。

```json
{
  "mcpServers": {
    "prism-search": {"command": "uvx", "args": ["prism-search", "serve", "--mode", "verify"]}
  }
}
```

[Google Antigravity MCP docs](https://antigravity.google/docs/mcp) · **Claude Desktop / Cursor**

Claude Desktop と Cursor でも同じ JSON が使えます。全機能モードでは末尾の引数 2 つを削除します。

```sh
uvx prism-search serve
```

Prism を呼び出す条件をエージェントに伝えるには、オプションのスキルをインストールします。インストール先のクライアント（`claude-code`、`cursor`、`codex`、`antigravity`、`gemini-cli`、`windsurf`、`hermes`）を指定するか、このマシンで見つかったすべてのクライアントに入れる場合は `--client detected` を使います。

```sh
uvx prism-search setup --skill-only --client claude-code
```

## URL 一括確認のデモ

2026年12月4日の実測では、4 件の URL を入力し、そこからたどった 7 件を含む 11 ページを取得しました。3,759 KB の HTML を 4.5 KB の表にまとめ、codeium.com/pricing から devin.ai/pricing への転送を確認しました。結果と所要時間はサイトの状況によって変わります。入力は 1 回あたり最大 50 件です。

<details>
<summary>デモのコマンドを表示</summary>

```sh
uvx --from prism-search prism-verify \
  https://codeium.com/pricing \
  https://aisubscriptioncomparison.com/pricing/windsurf/ \
  https://www.verdent.ai/guides/windsurf-vs-cursor-2026 \
  https://usagebar.com/blog/cursor-pricing-and-rate-limits \
  --goal 'Windsurf Pro and Cursor Pro monthly pricing 2026' --format table
```

</details>

## 期間フィルタ付きライブ検索（`prism-search`）

クエリ: `Christmas markets in New York dates`、2026 年 12 月 6 日（EST）に実行。

**通常のキーワード検索**はリンクを返します。匿名の米国リクエストに対する Bing の上位 8 件を、Prism の実行 1 分前に取得し、順に並べました。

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

どのタイトルにも 2026 とありますが、タイトルは日付ではありません。エージェントは各リンクを開き、日付を探し、その日付が今に当てはまるかを判断する必要があります。

**Prism Search** は読み終えたページを、見つけた日付付きで返します。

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

同じ実行は、除外したページも記録します。`prism-search inspect ev_b2be66bd` の出力は次のとおりです。

```text
filtered: 2 expired, 0 duplicates, 2 login walls, 2 JavaScript-only
```

多くのマーケットを扱うページでは、`until` は Prism がそのページで見つけた最も遅い日付であり、1 つのマーケットの終了日ではありません。`(page also says: closed)` は、ページのどこかに閉じることを示す語があることを表します。Time Out の場合は「closed for Thanksgiving」（Thanksgiving のため閉館）という語によるもので、マーケットが閉じているわけではありません。

Prism Search も誤ることがあるため、判断はすべて確認できる形で残します。`prism-search inspect ev_b2be66bd --view expired` は、除外した 2 ページを一覧します。1 つは 2012 年の Hacker News のスレッドです。もう 1 つは Bing の 4 番目の結果で、「2026 NYC Holiday Season Guide」です。このページは Union Square マーケットの日程を年なしで「November 12 through December 24」と示し、ページのメタデータには 2024 年公開とあります。そのため Prism はこの範囲を 2024 年と読み、ページを期限切れとしました。その後、年を補う規則を修正しました。タイトルや URL にもっと新しい年があればその年を優先し、現在は同じページが `active, until 2026-12-24` として残ります。残ったページのうち結果 8 は、マーケットではなく Rockefeller Center のツリー点灯式に関するニュース記事でした。[既知の制限](#既知の制限)を参照してください。

リージョンパックは韓国語や日本語のソースも検索します。[韓国語 README](README.ko.md#마감-필터링-라이브-검색-prism-search) では、ソウルのクリスマスマーケットについて同じ確認を Naver の結果とともに行っています。

## CLI と保存した根拠

```sh
uvx prism-search doctor
uvx prism-search "Python 3.14 what's new" --fast
uvx prism-search "東京 無料 展覧会 今月" --region jp --live --must-be-active
```

`--fast` は検索時間の予算を 5 秒にします。ターミナルではテキスト、パイプに渡すと JSON で出力します。すべての検索は二つのハンドルを出力します。`fr_…` は同じ検索を広げるため、`ev_…` は保存された根拠をオフラインで読むために使います。

以下のハンドルは、ご自身の検索結果に表示された値に置き換えてください。

```sh
uvx prism-search expand fr_27e093e2                       # 新しい表現・リンク・他言語で広げる
uvx prism-search inspect ev_b2be66bd --view passages      # 残した結果を読む（ネットワーク不要）
uvx prism-search inspect ev_b2be66bd --view expired       # 除外した結果と理由を見る
```

## Python から使う

uv プロジェクトでは `uv add prism-search` で SDK をインストールします。

```python
from prism_search import search, verify

result = search("Python 3.14 what's new", time_budget_s=5)
table = verify(
    ["https://github.com/encode/httpx", "https://pypi.org/project/httpx/"], goal="httpx license"
)
for item in table["results"]:
    print(item["title"], item["final_url"], item.get("source_facts", {}))
```

`search()` と `verify()` は MCP ツールと同じオプション（`region`、`temporality`、`must_be_active`、`expand_hubs` など）を受け取ります。複数回の呼び出しや非同期コードでは `PrismClient` を使います: `async with PrismClient() as c: await c.averify(...)`。

## できること

| | |
|---|---|
| **キー不要の情報源 17 種** | NAVER Web・ブログ、Yahoo! JAPAN、Bing Web・ニュース、Google ニュース RSS、DuckDuckGo、Wikipedia、Wikidata、Hacker News、Stack Exchange、GitHub、OpenAlex、Crossref、PubMed、arXiv、バージョン質問用の PyPI・npm・crates.io・RubyGems レジストリ。地域パックが `kr`、`jp`、`us`、`eu`、`global` ごとに情報源を選びます。 |
| **HTML・PDF を読んで返す** | Web ページと公開 PDF（`pypdf`）を取得し、表・コード・リンクを保持した Markdown（`--format markdown`、`inspect --view markdown`）と日付を抽出します。`--render auto` を指定すると、ローカルの Chrome や `prism-search[browser]` で JS SPA もレンダリングします。 |
| **確認できる日付** | ページから日付を取得できた場合は、原文と解釈した期間を記録します。各結果には状態（`active`、`closing_soon`、`upcoming`、`expired`、`unknown`）が付きます。`--must-be-active` を付けると期限切れページを除外し、`expired` ビューに残します。 |
| **広げられる検索** | 検索の状態をローカルの SQLite に保存します。`expand` はページ内で見つけた用語・リンク・他言語の名称で同じ検索を広げ、取得済みの URL は再取得しません。 |
| **正直なカバレッジ** | 応答ごとに、応答した情報源、レート制限を受けた情報源、検索を止めた理由（`saturation_diagnosis`）を報告します。結果が 0 件のこともあり、その場合もそう伝えます。 |

## 計測結果

2 つの主要ワークフローを個別の指標で検証しています（ドメイン固有の許可・除外リストはゼロ）。

1. **クロスドメイン検証ベンチマーク（`benchmarks/verify_eval.py`）:** 異なる 20 分野（価格・税務・OSS・医療・EV・AI・旅行・ビザなど）の 100 ケースをオフライン実行した実測値:

| 指標 | 計測結果 |
|---|---|
| ケース数 / 分野数 / クラッシュ | 100 ケース / 20 分野 / 0 件 |
| 2-hop 適合率（無関係・クロム混入） | **100.0%**（99/99、クロム混入 0 件、誤検出 0 件） |
| `schema.org` JSON-LD 再現率 | **100.0%**（100/100） |
| 期限切れページの混入（`--must-be-active`） | **0 件** |
| 空 SPA 検出率（`JS_REQUIRED`） | **100.0%**（100/100） |

これらのケースは、1 つの合成ページテンプレートに分野ごとの文字列を入れ替えたものです。パーサーとフィルターの回帰テストであり、実際の Web ページでの精度は測定していません。実 Web での誤検出率はまだ測定していません。

2. **漸進的検索ベンチマーク（[40 問のベンチマーク](benchmarks/README.md)）:** 韓国・日本・米国・欧州・グローバルの質問（開催中のイベントや締め切り、特定バージョンの質問、「名前がわからない概念」の質問）を対象に、1 回の検索（single shot）と自動拡張 1 段階（progressive）を比較します。2026 年 12 月 4 日（UTC）に実行し、ケースエラーは 0 件で、両方の実行は記録された観測値から再現できます。

| スコアラー | 結果のあるケース | 有効な日付を確認できたライブ枠（72 中） | 返された期限切れ結果 | 上位 5 用語に入った概念（16 中） |
|---|---|---|---|---|
| 語彙（既定、0 MB） | 30 → 34 | 11 → 22 (30.6%) | 22 件中 0 件 | 10 → 10 (62.5%) |
| ニューラル（任意、ONNX） | 29 → 34 | 15 → 21 (29.2%) | 21 件中 0 件 | 9 → 9 (56.3%) |

比較のため、Prism のフィルター前に最初に取得した 8 ページ（raw Ring 0）には、期限切れページが語彙実行で 48 件中 20 件、ニューラル実行で 46 件中 19 件含まれていました。日付と終了表現は人手ではなく Prism 自身の抽出器が判定します。そのため「期限切れ 0 件」は「Prism が期限切れと認識したページが 0 件」という意味です。分子・分母とケースごとの行は[語彙レポート](benchmarks/results/report.md)と[ニューラルレポート](benchmarks/results-neural/report.md)にあります。

## 既知の制限

- **期限と明示的な終了文を使って判定します。** 「Registration is closed」のような文を終了の根拠にします。「closed」「ended」「조기마감」などの語はヒントとして表示します。用途が明記されていない日付は日付の言及として保持します。年のない期間は、ページの公開日から年を補います。ただし、タイトルや URL がもっと新しい年（翌年まで）を示す場合はその年を使います。新しいシーズン向けに書き直しても公開日のメタデータが古く、タイトルや URL にも年がないページは、期限切れと判定されることがあります。除外した結果は `inspect <ev_…> --view expired` で確認できます。
- **結果は変わります。** 情報源はレート制限をかけ、順序を変え、ページを削除します。上の数値は 1 日分の計測です。
- **JavaScript レンダリングは任意オプション（`--render auto`）です。** 既定では JS 専用ページとログイン壁を URL 付きで報告します。`--render auto` を付けるとローカルの Chrome / Chromium / Edge / Brave または `prism-search[browser]`（Playwright）で描画します。CAPTCHA やログイン壁はバイパスしません。
- **`--fast` は検索予算であり、厳密な実行時間の上限ではありません。** 既定の語彙モードでは 5 秒前後に収まります。任意のニューラルモードは CPU 時間が増えます。
- **HTML を読む情報源は壊れることがあります。** NAVER、Yahoo! JAPAN、Bing、DuckDuckGo は公開 HTML や RSS を読むため、予告なく変わることがあります。
- **一部の検索ページは自動アクセスを許可していません。** Bing、Yahoo! JAPAN、NAVER 検索の robots.txt は自動クライアントを禁止しており、NAVER は AI 検索拡張（RAG）を明示的に禁止しています。Prism はユーザーが検索を実行したときだけ、ブラウザの User-Agent でリクエストします。これらのルールを厳密に守る場合は、`PRISM_DISABLED_SOURCES`（例: `naver_web,naver_view,bing_web,yahoo_jp_web`）で情報源を無効にするか、下記の公式 NAVER 検索 API キーを使ってください。
- **システムのプロキシ設定は使いません。** 各リクエストは SSRF チェックを通過したアドレスに直接接続するため、`HTTP_PROXY`・`HTTPS_PROXY` は無視されます。プロキシ経由でしか外部に出られないネットワークではページを取得できません。

## オプション

どれも必須ではありません。

| オプション | 追加されるもの |
|---|---|
| `prism-search[browser]` | システムに Chrome / Chromium / Edge / Brave がない場合の `--render auto` / `--render always` 用 Playwright フォールバック。必要に応じて `playwright install chromium` を 1 回実行します。 |
| `prism-search[neural]` | `intfloat/multilingual-e5-small`（約 120 MB）による多言語ランキング。`uvx --from 'prism-search[neural]' prism-search setup --model-only` を一度実行し、MCP コマンドにも `--from 'prism-search[neural]'` を付けます。モデルの準備が終わるまで、検索は語彙モードで応答します。 |
| `NAVER_CLIENT_ID`、`NAVER_CLIENT_SECRET` | HTML の代わりに無料の公式 NAVER 検索 API（1 日 25,000 回）を使います。 |
| `PRISM_DISABLED_SOURCES` | 組み込みの情報源を名前で無効にします。カンマ区切りです（名前は `prism-search doctor` で確認できます）。 |
| `GH_TOKEN` | GitHub 検索のレート制限を引き上げます。 |
| `PRISM_SEARXNG_URL` | 自前の SearXNG インスタンス（JSON 出力を有効化）を情報源に加えます。 |
| `PRISM_CACHE_DIR`、`PRISM_MAX_CACHE_MB` | キャッシュの場所や 256 MB の上限を変更します。 |

## プライバシーと安全性

Prism Search はローカルで動作します。検索語は選択した情報源に送信します。検証では指定された公開 URL を取得し、ハブの展開を有効にすると関連リンクもたどります。取得時は DNS を解決してプライベート・ループバック・リンクローカルアドレスを遮断し、リダイレクトは最大 5 回、1 ページ 2 MiB までに制限します。URL に含まれる認証情報は保存前に削除します。キャッシュは `~/.cache/prism-search` にあります。`--ephemeral` はセッションをメモリーだけに置き、`prism-search clear-cache` はすべての記録を削除します。

詳細: [アーキテクチャ](docs/ARCHITECTURE.md) · [ベンチマーク規約](benchmarks/README.md) · [リリースガイド](docs/RELEASE.md) · [変更履歴](CHANGELOG.md)

[MIT ライセンス](LICENSE)

読み取り結果に問題があれば、[Issue](https://github.com/tenderloinsteak/prism-search/issues/new/choose) または [コントリビューションガイド](CONTRIBUTING.md)をご利用ください。

手元の URL でお試しください。役に立ったら、[GitHub でスター](https://github.com/tenderloinsteak/prism-search)を付けてもらえるとうれしいです。
