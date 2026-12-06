# Prism Search <img src="docs/assets/prism.svg" alt="" width="76" align="right">

[English](README.md) · [한국어](README.ko.md) · [日本語](README.ja.md) · [简体中文](README.zh-CN.md)

**最大 50 件の URL を並列検証して数 MB の HTML を 1 枚のコンパクトな根拠表に圧縮し、Web 検索のないローカルエージェントには API キー不要の無料検索を提供します。**

[uv](https://docs.astral.sh/uv/) と Python 3.11 以上でローカル実行できます。API キー、登録、Docker、モデルのダウンロードは不要です。MIT ライセンス。

## uv で試す

以下のコマンドは GitHub のソースから実行します。初回に依存パッケージをインストールします。

Claude Code、Antigravity、Codex でリンクを 1 件ずつ開いてコンテキストを消費する必要はありません。確認したい 1〜50 件の URL をまとめて Prism に渡せば、抜粋・日付・ドメインリダイレクト・GitHub/PyPI/npm/crates.io メタデータを 1 枚の表で返します（例: 3,759 KB HTML → 4.5 KB 表）。

```sh
uvx --from git+https://github.com/tenderloinsteak/prism-search prism-search verify https://github.com/encode/httpx https://pypi.org/project/httpx/ \
  --goal 'Python httpx latest release and license' --no-expand-hubs --fast --format table
```

Web 検索機能のないローカルモデルでは、質問を直接 Prism に渡せます。回答の根拠に使えるリンクと本文の抜粋が返ります。

```sh
uvx --from git+https://github.com/tenderloinsteak/prism-search prism-search 'Python httpx latest release and license' --temporality versioned --fast
```

[エージェントと連携](#エージェントから使う) · [Python SDK](#python-から使う) · [ベンチマーク](#計測結果)

## エージェントから使う

Web 検索機能がある場合は検証モードを選びます。利用できるツールは 2 つです。最初は指定 URL を 5 秒の予算で調べ、必要に応じてリンクをたどる設定を有効にできます。検索機能のないローカル MCP ホストでは全機能モードを使います。

**Claude Code / Codex**

```sh
claude mcp add prism-search -- uvx --from git+https://github.com/tenderloinsteak/prism-search prism-search serve --mode verify
codex mcp add prism-search -- uvx --from git+https://github.com/tenderloinsteak/prism-search prism-search serve --mode verify
```

**Antigravity**

IDE の MCP Servers → Manage MCP Servers → View raw config を開き、既存の設定に以下の項目を追加します。

```json
{
  "mcpServers": {
    "prism-search": {"command": "uvx", "args": ["--from", "git+https://github.com/tenderloinsteak/prism-search", "prism-search", "serve", "--mode", "verify"]}
  }
}
```

[Google Antigravity MCP docs](https://antigravity.google/docs/mcp) · **Claude Desktop / Cursor**

Claude Desktop と Cursor でも同じ JSON が使えます。全機能モードでは末尾の引数 2 つを削除します。

```sh
uvx --from git+https://github.com/tenderloinsteak/prism-search prism-search serve
```

Prism を呼び出す条件をエージェントに伝えるには、オプションのスキルをインストールします。インストール先のクライアント（`claude-code`、`cursor`、`codex`、`antigravity`、`gemini-cli`、`windsurf`、`hermes`）を指定するか、このマシンで見つかったすべてのクライアントに入れる場合は `--client detected` を使います。

```sh
uvx --from git+https://github.com/tenderloinsteak/prism-search prism-search setup --skill-only --client claude-code
```

[![Prism Verify のデモ。入力 URL 4 件から 11 ページと 4.5 KB の表を取得し、codeium.com から devin.ai への転送を表示。](docs/assets/terminal-demo.svg)](#url-一括確認のデモ)

## URL 一括確認のデモ

2026年12月4日の実測では、4 件の URL を入力し、そこからたどった 7 件を含む 11 ページを取得しました。3,759 KB の HTML を 4.5 KB の表にまとめ、codeium.com/pricing から devin.ai/pricing への転送を確認しました。結果と所要時間はサイトの状況によって変わります。入力は 1 回あたり最大 50 件です。

<details>
<summary>デモのコマンドを表示</summary>

```sh
uvx --from git+https://github.com/tenderloinsteak/prism-search prism-verify \
  https://codeium.com/pricing \
  https://aisubscriptioncomparison.com/pricing/windsurf/ \
  https://www.verdent.ai/guides/windsurf-vs-cursor-2026 \
  https://usagebar.com/blog/cursor-pricing-and-rate-limits \
  --goal 'Windsurf Pro and Cursor Pro monthly pricing 2026' --format table
```

</details>

## 期間フィルタ付きライブ検索（`prism-search`）

クエリ: `서울 크리스마스 마켓 운영 기간`（ソウルのクリスマスマーケットの開催期間）、2026 年 12 月 4 日（KST）に実行。

**通常のキーワード検索**はリンクを返します。NAVER の上位 8 件を順に並べました。

```text
2026 광화문 마켓 | 광화문광장 크리스마스 마켓 ·겨울 축제          korean.visitseoul.net
서울 크리스마스 마켓 2026, 공지 전 광화문 마켓 ·… 2025년 기간…    yugacrew.com
2026 롯데타운 크리스마스 마켓 ｜잠실 크리스마스 명소…              blog.naver.com
2026 연말 데이트 필수 코스! 서울 · 경기부터 전국 크리스마스 마켓…   cafe.naver.com   (JavaScript のみ)
서울 크리스마스 광화문 마켓 2026 세 시즌 운영 일정…                cafe.naver.com   (JavaScript のみ)
서울 크리스마스 마켓 광화문 마켓 일정과 운영 시간                  cafe.naver.com   (JavaScript のみ)
서울 크리스마스 마켓 2026.. 잠실·광화문·신세계 기간 과 예약 총정리   blog.naver.com
2026 서울 크리스마스 마켓 트리 명소 추천 더현대 잠실 광화문…        blog.naver.com
```

エージェントは各リンクを開き、日付を探し、そのページが今も有効かを推測する必要があります。

**Prism Search** は読み終えたページを、見つけた日付付きで返します。

```text
$ prism-search "서울 크리스마스 마켓 운영 기간" --region kr --live --must-be-active
satisfied · 9 results kept (target 8) · 7.0 s · lexical scoring

[1] 서울 크리스마스 마켓 가볼 만한 곳 4곳, 2026 일정·운영시간 정리
    https://2beginning.com/entry/…
    active, until 2027-01-31 · via ddg_reserve
    서울 크리스마스 마켓 가볼 만한 곳을 2026년 일정으로 정리했습니다. 광화문 마켓(12.11~1.10), 잠실 롯데타운…

[5] 2026 서울 크리스마스 마켓 일정 총정리 (광화문·잠실·더현대)
    https://m.blog.naver.com/…
    active, until 2027-01-03 · via ddg_reserve
    …2026 롯데타운 크리스마스 마켓 기간 : 2026년 11월 19일(목) ~ 2027년 1월 3일(일) 장소 : 잠실 롯데월드타워…

[8] '옥토버페스트 서울', 연말 크리스마스 마켓 운영
    https://www.betanews.net/article/view/beta202612030067
    active, until 2026-12-25 · via bing_news_rss
    …11월 28일부터 12월 25일까지 매주 주말(토·일)과 12월 24일·25일 서울 마포구 문화비축기지 입구에서…
(6 more)

sources: 5 answered, no answer from bing_web (UPSTREAM_BROKEN)
handles: fr_1eb7211b (search) · ev_1672e01c (evidence)
read: prism-search inspect ev_1672e01c --view passages
```

同じ実行は、除外したページも記録します。`prism-search inspect ev_1672e01c` の出力は次のとおりです。

```text
filtered: 3 expired, 0 duplicates, 0 login walls, 19 JavaScript-only
```

JavaScript のみの 19 件は、Google ニュースのリダイレクト 10 件、MSN の記事 6 件、上の NAVER カフェ投稿 3 件です。ほかの 6 件には、マーケットが現在開いていることを示す日付がありませんでした。Prism Search も誤ることがあるため、判断はすべて確認できる形で残します。この実行では、「期限切れ」3 件のうち 1 件はソウル観光財団の公式ページで、本文の「조기마감」（早期終了の可能性あり）という語が原因で除外されました。その後、終了表現の規則を修正し、現在は同じページが `upcoming, until 2027-01-10 (page also says: 조기마감)` として残ります。[既知の制限](#既知の制限)を参照してください。

## CLI と保存した根拠

```sh
uvx --from git+https://github.com/tenderloinsteak/prism-search prism-search doctor
uvx --from git+https://github.com/tenderloinsteak/prism-search prism-search "Python 3.14 what's new" --fast
uvx --from git+https://github.com/tenderloinsteak/prism-search prism-search "東京 無料 展覧会 今月" --region jp --live --must-be-active
```

`--fast` は検索時間の予算を 5 秒にします。ターミナルではテキスト、パイプに渡すと JSON で出力します。すべての検索は二つのハンドルを出力します。`fr_…` は同じ検索を広げるため、`ev_…` は保存された根拠をオフラインで読むために使います。

以下のハンドルは、ご自身の検索結果に表示された値に置き換えてください。

```sh
uvx --from git+https://github.com/tenderloinsteak/prism-search prism-search expand fr_1eb7211b                       # 新しい表現・リンク・他言語で広げる
uvx --from git+https://github.com/tenderloinsteak/prism-search prism-search inspect ev_1672e01c --view passages      # 残した結果を読む（ネットワーク不要）
uvx --from git+https://github.com/tenderloinsteak/prism-search prism-search inspect ev_1672e01c --view expired       # 除外した結果と理由を見る
```

## Python から使う

uv プロジェクトでは `uv add git+https://github.com/tenderloinsteak/prism-search` で SDK をインストールします。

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

- **期限と明示的な終了文を使って判定します。** 「Registration is closed」のような文を終了の根拠にします。「closed」「ended」「조기마감」などの語はヒントとして表示します。用途が明記されていない日付は日付の言及として保持します。除外した結果は `inspect <ev_…> --view expired` で確認できます。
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
| `prism-search[neural]` | `intfloat/multilingual-e5-small`（約 120 MB）による多言語ランキング。`uvx --from 'prism-search[neural] @ git+https://github.com/tenderloinsteak/prism-search' prism-search setup --model-only` を一度実行し、MCP コマンドにも `--from 'prism-search[neural] @ git+https://github.com/tenderloinsteak/prism-search'` を付けます。モデルの準備が終わるまで、検索は語彙モードで応答します。 |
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
