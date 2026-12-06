# Prism Search <img src="docs/assets/prism.svg" alt="" width="76" align="right">

[English](README.md) · [한국어](README.ko.md) · [日本語](README.ja.md) · [简体中文](README.zh-CN.md)

**최대 50개 URL을 병렬로 검증해 수 MB HTML을 한 장의 근거 표로 압축하고, 웹 검색이 없는 로컬 에이전트에는 API 키 없이 무료 검색을 붙여 줍니다.**

[uv](https://docs.astral.sh/uv/)와 Python 3.11 이상으로 로컬에서 실행합니다. API 키, 가입, Docker, 모델 다운로드는 필요 없습니다. MIT 라이선스입니다.

## 바로 써 보기

아래 명령은 GitHub 소스에서 실행합니다. 처음 실행할 때 의존성을 설치합니다.

Claude Code·Antigravity·Codex에서 링크를 하나씩 열어 컨텍스트를 태우지 마세요. 확인이 필요한 링크 1~50개를 Prism에 한 번에 넘기면 본문 발췌, 날짜, 도메인 리디렉션, GitHub·PyPI·npm·crates.io 메타데이터를 작은 표 하나로 돌려받습니다(예: 3,759 KB HTML → 4.5 KB 표).

```sh
uvx --from git+https://github.com/tenderloinsteak/prism-search prism-search verify https://github.com/encode/httpx https://pypi.org/project/httpx/ \
  --goal 'Python httpx latest release and license' --no-expand-hubs --fast --format table
```

웹 검색이 없는 로컬 모델이라면 질문을 바로 넣어 보세요. 답변에 쓸 링크와 본문 발췌를 받을 수 있습니다.

```sh
uvx --from git+https://github.com/tenderloinsteak/prism-search prism-search 'Python httpx latest release and license' --temporality versioned --fast
```

[에이전트 연결](#에이전트에서-쓰기) · [Python SDK](#python에서-쓰기) · [벤치마크](#측정-결과)

## 에이전트에서 쓰기

웹 검색이 있는 에이전트는 검증 전용 모드로 연결합니다. 도구 두 개만 노출하며, 처음에는 입력 링크에 5초 예산을 씁니다. 다음 링크까지 따라갈 필요가 생기면 확장을 켤 수 있습니다. 웹 검색이 없는 로컬 MCP 호스트에는 전체 모드를 연결합니다.

**Claude Code / Codex**

```sh
claude mcp add prism-search -- uvx --from git+https://github.com/tenderloinsteak/prism-search prism-search serve --mode verify
codex mcp add prism-search -- uvx --from git+https://github.com/tenderloinsteak/prism-search prism-search serve --mode verify
```

**Antigravity**

IDE에서 MCP Servers → Manage MCP Servers → View raw config를 열고 기존 설정에 아래 항목을 추가하세요.

```json
{
  "mcpServers": {
    "prism-search": {"command": "uvx", "args": ["--from", "git+https://github.com/tenderloinsteak/prism-search", "prism-search", "serve", "--mode", "verify"]}
  }
}
```

[Google Antigravity MCP docs](https://antigravity.google/docs/mcp) · **Claude Desktop / Cursor**

Claude Desktop과 Cursor에서도 같은 JSON을 쓸 수 있습니다. 전체 모드가 필요하면 마지막 인자 두 개를 빼세요.

```sh
uvx --from git+https://github.com/tenderloinsteak/prism-search prism-search serve
```

Prism을 언제 호출할지 에이전트에 알려 주려면 선택 스킬을 설치하세요. 설치할 클라이언트(`claude-code`, `cursor`, `codex`, `antigravity`, `gemini-cli`, `windsurf`, `hermes`)를 지정하거나, 이 컴퓨터에서 찾은 모든 클라이언트에 설치하려면 `--client detected`를 쓰세요.

```sh
uvx --from git+https://github.com/tenderloinsteak/prism-search prism-search setup --skill-only --client claude-code
```

[![Prism Verify 데모. 입력 URL 4개에서 페이지 11개와 4.5 KB 표가 나왔고 codeium.com에서 devin.ai로 이동한 기록이 표시됩니다.](docs/assets/terminal-demo.svg)](#url-일괄-확인-데모)

## URL 일괄 확인 데모

2026년 12월 4일, URL 4개를 넣어 11페이지를 읽었습니다. 이 중 7개는 입력 페이지에서 따라간 링크입니다. HTML 3,759 KB를 4.5 KB 표로 줄였고 codeium.com/pricing에서 devin.ai/pricing으로 이동한 기록을 확인했습니다. 결과와 소요 시간은 사이트 상태에 따라 달라집니다. 한 번에 입력 URL을 최대 50개 받습니다.

<details>
<summary>데모 실행 명령 보기</summary>

```sh
uvx --from git+https://github.com/tenderloinsteak/prism-search prism-verify \
  https://codeium.com/pricing \
  https://aisubscriptioncomparison.com/pricing/windsurf/ \
  https://www.verdent.ai/guides/windsurf-vs-cursor-2026 \
  https://usagebar.com/blog/cursor-pricing-and-rate-limits \
  --goal 'Windsurf Pro and Cursor Pro monthly pricing 2026' --format table
```

</details>

## 마감 필터링 라이브 검색 (`prism-search`)

질의: `서울 크리스마스 마켓 운영 기간`, 2026년 12월 4일(KST) 실행.

**일반 키워드 검색**은 링크를 돌려줍니다. 네이버 상위 8건을 순서대로 옮겼습니다.

```text
2026 광화문 마켓 | 광화문광장 크리스마스 마켓 ·겨울 축제          korean.visitseoul.net
서울 크리스마스 마켓 2026, 공지 전 광화문 마켓 ·… 2025년 기간…    yugacrew.com
2026 롯데타운 크리스마스 마켓 ｜잠실 크리스마스 명소…              blog.naver.com
2026 연말 데이트 필수 코스! 서울 · 경기부터 전국 크리스마스 마켓…   cafe.naver.com   (JavaScript 전용)
서울 크리스마스 광화문 마켓 2026 세 시즌 운영 일정…                cafe.naver.com   (JavaScript 전용)
서울 크리스마스 마켓 광화문 마켓 일정과 운영 시간                  cafe.naver.com   (JavaScript 전용)
서울 크리스마스 마켓 2026.. 잠실·광화문·신세계 기간 과 예약 총정리   blog.naver.com
2026 서울 크리스마스 마켓 트리 명소 추천 더현대 잠실 광화문…        blog.naver.com
```

에이전트는 여전히 링크를 하나씩 열고, 날짜를 찾고, 지금도 유효한 페이지인지 추측해야 합니다.

**Prism Search**는 직접 읽은 페이지를 돌려주고, 각 페이지에서 찾은 날짜를 붙입니다.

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

같은 실행은 뺀 페이지도 기록합니다. `prism-search inspect ev_1672e01c`의 출력은 다음과 같습니다.

```text
filtered: 3 expired, 0 duplicates, 0 login walls, 19 JavaScript-only
```

JavaScript 전용 19건은 Google 뉴스 리디렉션 10건, MSN 기사 6건, 위 네이버 카페 글 3건입니다. 다른 6건은 마켓이 지금 열려 있다는 날짜가 없었습니다. Prism Search도 틀릴 수 있으므로 판단을 모두 확인할 수 있게 남깁니다. 이 실행에서 "만료" 3건 중 1건은 서울관광재단 공식 페이지였고, 본문의 "조기마감"이라는 단어 때문에 빠졌습니다. 이후 종료 표현 규칙을 고쳤고, 지금은 같은 페이지가 `upcoming, until 2027-01-10 (page also says: 조기마감)`으로 남습니다. [알려진 한계](#알려진-한계)를 참고하세요.

## CLI와 저장된 근거

```sh
uvx --from git+https://github.com/tenderloinsteak/prism-search prism-search doctor
uvx --from git+https://github.com/tenderloinsteak/prism-search prism-search "Python 3.14 what's new" --fast
uvx --from git+https://github.com/tenderloinsteak/prism-search prism-search "이번 달 서울 무료 전시" --region kr --live --must-be-active
```

`--fast`는 검색 시간 예산을 5초로 정합니다. 터미널에서는 텍스트로, 파이프로 넘기면 JSON으로 출력합니다. 모든 검색은 핸들 두 개를 출력합니다. `fr_…`는 같은 검색을 넓힐 때, `ev_…`는 저장된 근거를 오프라인으로 읽을 때 씁니다.

아래 예시의 핸들은 검색 결과에 나온 값으로 바꿔서 실행하세요.

```sh
uvx --from git+https://github.com/tenderloinsteak/prism-search prism-search expand fr_1eb7211b                       # 새 표현·링크·다른 언어로 넓히기
uvx --from git+https://github.com/tenderloinsteak/prism-search prism-search inspect ev_1672e01c --view passages      # 남긴 결과 읽기(네트워크 없음)
uvx --from git+https://github.com/tenderloinsteak/prism-search prism-search inspect ev_1672e01c --view expired       # 뺀 결과와 이유 보기
```

## Python에서 쓰기

uv 프로젝트에서는 `uv add git+https://github.com/tenderloinsteak/prism-search`로 SDK를 설치합니다.

```python
from prism_search import search, verify

result = search("Python 3.14 what's new", time_budget_s=5)
table = verify(
    ["https://github.com/encode/httpx", "https://pypi.org/project/httpx/"], goal="httpx license"
)
for item in table["results"]:
    print(item["title"], item["final_url"], item.get("source_facts", {}))
```

`search()`와 `verify()`는 MCP 도구와 같은 옵션(`region`, `temporality`, `must_be_active`, `expand_hubs` 등)을 받습니다. 여러 번 호출하거나 비동기 코드에서 쓸 때는 `PrismClient`를 씁니다: `async with PrismClient() as c: await c.averify(...)`.

## 하는 일

| | |
|---|---|
| **키 없는 출처 17개** | 네이버 웹·블로그, Yahoo! JAPAN, Bing 웹·뉴스, Google 뉴스 RSS, DuckDuckGo, Wikipedia, Wikidata, Hacker News, Stack Exchange, GitHub, OpenAlex, Crossref, PubMed, arXiv, 버전 질문용 PyPI·npm·crates.io·RubyGems 레지스트리. 지역 팩이 `kr`, `jp`, `us`, `eu`, `global`별로 출처를 고릅니다. |
| **HTML·PDF를 읽고 돌려줌** | 웹 페이지와 공개 PDF(`pypdf`)를 내려받아 표·코드·링크가 살아 있는 구조화 Markdown(`--format markdown`, `inspect --view markdown`)과 날짜를 추출합니다. 로그인 벽·캡차·JS 전용 껍데기는 따로 표시하며, `--render auto`를 주면 로컬 Chrome 또는 `prism-search[browser]`로 JS SPA를 렌더링합니다. |
| **확인 가능한 날짜** | 페이지에서 날짜를 찾으면 원문과 해석한 기간을 기록합니다. 각 결과에는 상태(`active`, `closing_soon`, `upcoming`, `expired`, `unknown`)가 붙습니다. `--must-be-active`를 주면 만료 페이지를 걸러 `expired` 보기에 남깁니다. |
| **넓힐 수 있는 검색** | 검색 상태를 로컬 SQLite에 저장합니다. `expand`는 페이지에서 찾은 용어·링크·다른 언어 이름으로 같은 검색을 넓히고, 이미 본 URL은 다시 받지 않습니다. |
| **정직한 커버리지** | 응답마다 응답한 출처, 속도 제한에 걸린 출처, 검색을 멈춘 이유(`saturation_diagnosis`)를 보고합니다. 결과가 0건일 수 있고, 그때도 그렇게 알려 줍니다. |

## 측정 결과

핵심 두 가지 워크플로를 각각 별도 지표로 검증했습니다(도메인별 허용/차단 목록 0개).

1. **교차 분야 검증 벤치마크 (`benchmarks/verify_eval.py`):** 서로 다른 20개 분야(가격·세무·오픈소스·의료·EV·AI·여행·비자 등) 100개 사례 오프라인 측정 결과:

| 지표 | 실측 결과 |
|---|---|
| 사례 수 / 분야 수 / 크래시 | 100건 / 20개 분야 / 0건 |
| 2-hop 정밀도 (비관련·크롬 유출) | **100.0%** (99/99, 크롬 유출 0건, 오탐 0건) |
| `schema.org` JSON-LD 재현율 | **100.0%** (100/100) |
| 만료 공고 유출 (`--must-be-active`) | **0건** |
| 빈 SPA 탐지율 (`JS_REQUIRED`) | **100.0%** (100/100) |

이 사례들은 합성 페이지 템플릿 하나에 분야별 문자열을 바꿔 넣은 것입니다. 파서와 필터의 회귀 검사이며 실제 웹 페이지 정확도를 측정하지 않습니다. 실웹 오탐률은 아직 측정하지 않았습니다.

2. **점진적 탐색 벤치마크 ([40문항 벤치마크](benchmarks/README.md)):** 한국·일본·미국·유럽·글로벌 질문(진행 중인 행사와 마감, 특정 버전 질문, "이름을 모르는 개념")을 대상으로 검색 한 번(single shot)과 자동 확장 한 단계(progressive)를 비교합니다. 2026년 12월 4일(UTC)에 실행했고, 사례 오류는 0건이며, 두 실행 모두 기록된 관측값으로 재현됩니다.

| 점수 방식 | 결과가 있는 사례 | 활성 날짜가 확인된 라이브 슬롯(72개 중) | 반환된 만료 결과 | 상위 5개 용어에 든 개념(16개 중) |
|---|---|---|---|---|
| 어휘(기본, 0 MB) | 30 → 34 | 11 → 22 (30.6%) | 22건 중 0건 | 10 → 10 (62.5%) |
| 신경망(선택, ONNX) | 29 → 34 | 15 → 21 (29.2%) | 21건 중 0건 | 9 → 9 (56.3%) |

비교 기준으로, Prism 필터를 거치기 전 처음 받은 8개 페이지(raw Ring 0)에는 만료 페이지가 어휘 실행에서 48건 중 20건, 신경망 실행에서 46건 중 19건 있었습니다. 날짜와 종료 표현은 사람이 아니라 Prism 자체 추출기가 판정합니다. 따라서 "만료 0건"은 "Prism이 만료로 인식한 페이지 0건"이라는 뜻입니다. 분자·분모와 사례별 행은 [어휘 보고서](benchmarks/results/report.md)와 [신경망 보고서](benchmarks/results-neural/report.md)에 있습니다.

## 알려진 한계

- **기한과 명시적인 종료 문장으로 판정합니다.** “Registration is closed”나 “접수가 마감되었습니다”처럼 대상의 종료를 알리는 문장을 사용합니다. “closed”, “ended”, “조기마감” 같은 단어는 힌트로 표시합니다. 의미가 분명하지 않은 날짜는 날짜 언급으로 남깁니다. 제외된 결과는 `inspect <ev_…> --view expired`에서 확인할 수 있습니다.
- **결과는 바뀝니다.** 출처는 속도를 제한하고, 순서를 바꾸고, 페이지를 지웁니다. 위 수치는 하루치 측정입니다.
- **JavaScript 렌더링은 선택 옵션(`--render auto`)입니다.** 기본 모드에서는 JS 전용 페이지와 로그인 벽을 URL과 함께 보고합니다. `--render auto`를 켜면 PC의 Chrome·Chromium·Edge·Brave 또는 `prism-search[browser]`(Playwright)로 `JS_REQUIRED` 페이지를 렌더링합니다. 캡차·로그인 벽은 우회하지 않습니다.
- **`--fast`는 검색 예산이지 엄격한 실행 시간 제한이 아닙니다.** 기본 어휘 모드에서는 5초 근처를 지킵니다. 선택형 신경망 모드는 CPU 시간이 더 듭니다.
- **HTML을 읽는 출처는 깨질 수 있습니다.** 네이버, Yahoo! JAPAN, Bing, DuckDuckGo는 공개 HTML이나 RSS를 읽으므로 예고 없이 바뀔 수 있습니다.
- **일부 검색 페이지는 자동 접근을 허용하지 않습니다.** Bing, Yahoo! JAPAN, 네이버 검색의 robots.txt는 자동 접근을 막고, 네이버는 AI 검색 증강(RAG)을 명시적으로 금지합니다. Prism은 사용자가 검색을 실행할 때만 브라우저 User-Agent로 요청합니다. 이 규칙을 엄격히 따르려면 `PRISM_DISABLED_SOURCES`로 해당 출처를 끄거나(예: `naver_web,naver_view,bing_web,yahoo_jp_web`) 아래의 공식 네이버 검색 API 키를 쓰세요.
- **시스템 프록시 설정은 쓰지 않습니다.** 각 요청은 SSRF 검사를 통과한 주소로 직접 연결하므로 `HTTP_PROXY`·`HTTPS_PROXY`를 무시합니다. 프록시로만 외부에 나갈 수 있는 네트워크에서는 페이지를 가져올 수 없습니다.

## 선택 기능

모두 필수가 아닙니다.

| 옵션 | 추가되는 것 |
|---|---|
| `prism-search[browser]` | 로컬 Chrome·Chromium·Edge·Brave가 없을 때 `--render auto` / `--render always`에 쓰는 Playwright 폴백입니다. 필요 시 `playwright install chromium`을 한 번 실행합니다. |
| `prism-search[neural]` | `intfloat/multilingual-e5-small`(약 120 MB)로 다국어 순위를 매깁니다. `uvx --from 'prism-search[neural] @ git+https://github.com/tenderloinsteak/prism-search' prism-search setup --model-only`를 한 번 실행하고, MCP 명령에도 `--from 'prism-search[neural] @ git+https://github.com/tenderloinsteak/prism-search'`를 붙입니다. 모델이 준비될 때까지 검색은 어휘 모드로 응답합니다. |
| `NAVER_CLIENT_ID`, `NAVER_CLIENT_SECRET` | HTML 대신 무료 공식 네이버 검색 API(하루 25,000회)를 씁니다. |
| `PRISM_DISABLED_SOURCES` | 기본 출처를 이름으로 끕니다. 쉼표로 구분합니다(`prism-search doctor`가 이름을 보여 줍니다). |
| `GH_TOKEN` | GitHub 검색 속도 제한을 높입니다. |
| `PRISM_SEARXNG_URL` | 직접 운영하는 SearXNG 인스턴스(JSON 출력 활성화)를 출처로 추가합니다. |
| `PRISM_CACHE_DIR`, `PRISM_MAX_CACHE_MB` | 캐시 위치나 256 MB 상한을 바꿉니다. |

## 개인정보와 안전

Prism Search는 로컬에서 실행합니다. 검색은 선택한 출처에 질의를 보냅니다. 검증은 입력한 공개 URL을 읽으며, 허브 확장을 켜면 관련 링크도 확인합니다. 페이지를 받을 때 DNS를 해석해 사설·루프백·링크 로컬 주소를 차단하고, 리디렉션은 최대 5번, 페이지당 2 MiB까지만 받습니다. URL에 든 자격 증명은 저장 전에 지웁니다. 캐시는 `~/.cache/prism-search`에 있습니다. `--ephemeral`은 세션을 메모리에만 두고, `prism-search clear-cache`는 모든 기록을 지웁니다.

자세한 내용: [아키텍처](docs/ARCHITECTURE.md) · [벤치마크 규약](benchmarks/README.md) · [릴리스 안내](docs/RELEASE.md) · [변경 기록](CHANGELOG.md)

[MIT 라이선스](LICENSE)

Prism이 잘못 읽은 페이지가 있다면 [이슈를 남기거나](https://github.com/tenderloinsteak/prism-search/issues/new/choose) [기여 안내](CONTRIBUTING.md)를 참고해 주세요.

직접 모은 링크로 써 보고 도움이 됐다면 [GitHub에서 별](https://github.com/tenderloinsteak/prism-search)을 남겨 주세요.
