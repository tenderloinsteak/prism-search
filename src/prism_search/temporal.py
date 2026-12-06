"""Region-aware date/range parser, closure marker detector, and temporal classifier."""

from __future__ import annotations

import datetime as dt
import email.utils
import re
from dataclasses import dataclass

from prism_search.contracts import TemporalFacts, TemporalStatus
from prism_search.regions import RegionPack

_MONTH_MAP: dict[str, int] = {
    "jan": 1,
    "january": 1,
    "januar": 1,
    "janvier": 1,
    "janv": 1,
    "feb": 2,
    "february": 2,
    "februar": 2,
    "février": 2,
    "fevrier": 2,
    "févr": 2,
    "fevr": 2,
    "mar": 3,
    "march": 3,
    "märz": 3,
    "maerz": 3,
    "mrz": 3,
    "mars": 3,
    "apr": 4,
    "april": 4,
    "avril": 4,
    "avr": 4,
    "may": 5,
    "mai": 5,
    "jun": 6,
    "june": 6,
    "juni": 6,
    "juin": 6,
    "jul": 7,
    "july": 7,
    "juli": 7,
    "juillet": 7,
    "juil": 7,
    "aug": 8,
    "august": 8,
    "août": 8,
    "aout": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "septembre": 9,
    "oct": 10,
    "october": 10,
    "oktober": 10,
    "okt": 10,
    "octobre": 10,
    "nov": 11,
    "november": 11,
    "novembre": 11,
    "dec": 12,
    "december": 12,
    "dezember": 12,
    "dez": 12,
    "décembre": 12,
    "decembre": 12,
    "déc": 12,
}

_MONTH_NAMES_PAT = (
    r"(?:Jan(?:uary|uar|vier|v)?|Feb(?:ruary|ruar)?|F[ée]vr(?:ier)?|März|Maerz|Mrz|Mar(?:ch|s)?|"
    r"Apr(?:il)?|Avr(?:il)?|Ma[iy]|Jun[ei]|Juin|Jul[iy]|Juil(?:let)?|Aug(?:ust)?|Ao[ûu]t|"
    r"Sep(?:t(?:ember|embre)?)?|Oct(?:ober|obre)?|Okt(?:ober)?|Nov(?:ember|embre)?|"
    r"Dec(?:ember)?|Dez(?:ember)?|D[ée]c(?:embre)?)\.?"
)

_DOW_OPT = r"(?:\s*\([월화수목금토일月火水木金土日]\))?"
_TIME_OPT = r"(?:\s+\d{1,2}:\d{2})?"
_RANGE_SEP = (
    r"(?:\s*(?:~|〜|～|–|—|부터|から)\s*|\s+(?:-|to|through|thru|bis(?:\s+zum)?|au|jusqu['’]au)\s+)"
)
_ENG_RANGE_SEP = (
    r"(?:\s*(?:~|〜|～|–|—|-)\s*|\s+(?:to|through|thru|bis(?:\s+zum)?|au|jusqu['’]au)\s+)"
)

# --- Category 1: Date Range patterns ---

# 1A. YMD numeric range: 2026.12.01 ~ 2026.12.20, 2026/12/01〜2026/12/20, 2026.12.01 ~ 12.20
_RE_RANGE_YMD = re.compile(
    rf"(?<!\d)"
    rf"(?P<y1>(?:19|20)\d{{2}})\s*[./-]\s*(?P<m1>\d{{1,2}})\s*[./-]\s*(?P<d1>\d{{1,2}})\.?"
    rf"{_DOW_OPT}{_TIME_OPT}"
    rf"{_RANGE_SEP}"
    rf"(?:(?P<y2>(?:19|20)\d{{2}})\s*[./-]\s*)?"
    rf"(?P<m2>\d{{1,2}})\s*[./-]\s*(?P<d2>\d{{1,2}})\.?"
    rf"{_DOW_OPT}{_TIME_OPT}(?:\s*(?:까지|まで))?"
    rf"(?!\d)",
    re.IGNORECASE,
)

# 1B. CJK (Korean/Japanese) range: 2026년 12월 1일 ~ 12월 15일, 12월 1일 ~ 12월 15일, 2026年12月1日〜12月20日まで
_RE_RANGE_CJK = re.compile(
    rf"(?:(?P<era1>令和)?(?P<y1>\d{{1,4}})\s*[년年]\s*)?"
    rf"(?P<m1>\d{{1,2}})\s*[월月]\s*(?P<d1>\d{{1,2}})\s*[일日]"
    rf"{_DOW_OPT}{_TIME_OPT}"
    rf"{_RANGE_SEP}"
    rf"(?:(?P<era2>令和)?(?P<y2>\d{{1,4}})\s*[년年]\s*)?"
    rf"(?:(?P<m2>\d{{1,2}})\s*[월月]\s*)?"
    rf"(?P<d2>\d{{1,2}})\s*[일日]"
    rf"{_DOW_OPT}{_TIME_OPT}(?:\s*(?:까지|まで))?",
)

# 1C. MDY/DMY numeric range (4-digit year at end): 01/12/2026 - 20/12/2026, 01.12.2026 - 20.12.2026
_RE_RANGE_MDY_DMY = re.compile(
    rf"(?<!\d)"
    rf"(?P<a1>\d{{1,2}})(?P<sep1>[./-])(?P<b1>\d{{1,2}})(?:(?P=sep1)(?P<y1>(?:19|20)\d{{2}}))?"
    rf"{_RANGE_SEP}"
    rf"(?P<a2>\d{{1,2}})(?P<sep2>[./-])(?P<b2>\d{{1,2}})(?P=sep2)(?P<y2>(?:19|20)\d{{2}})"
    rf"(?!\d)",
    re.IGNORECASE,
)

# 1D-1. English month-first range: Dec 1 - Dec 20, 2026 / Dec 1 - 20, 2026 / Dec 1, 2026 - Jan 10, 2027
_RE_RANGE_ENG_MDY = re.compile(
    rf"\b(?P<mon1>{_MONTH_NAMES_PAT})\s+(?P<d1>\d{{1,2}})(?:st|nd|rd|th)?"
    rf"(?:"
    rf",\s*(?P<y1>(?:19|20)\d{{2}}){_ENG_RANGE_SEP}(?P<mon2a>{_MONTH_NAMES_PAT})\s+(?P<d2a>\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s*(?P<y2a>(?:19|20)\d{{2}}))?"
    rf"|{_ENG_RANGE_SEP}(?:(?P<mon2b>{_MONTH_NAMES_PAT})\s+)?(?P<d2b>\d{{1,2}})(?:st|nd|rd|th)?(?!%)(?:,?\s*(?P<y2b>(?:19|20)\d{{2}}))?"
    rf")\b",
    re.IGNORECASE,
)

# 1D-2. English/German/French day-first range: 1 Dec - 20 Dec 2026 / 1. Oktober bis 31. Dezember 2026 / 15 octobre au 14 novembre 2026
_RE_RANGE_ENG_DMY = re.compile(
    rf"\b(?P<d1>\d{{1,2}})(?:st|nd|rd|th|er|\.)?"
    rf"(?:\s+(?P<mon1>{_MONTH_NAMES_PAT})(?:\s+(?P<y1>(?:19|20)\d{{2}}))?)?"
    rf"{_ENG_RANGE_SEP}"
    rf"(?P<d2>\d{{1,2}})(?:st|nd|rd|th|er|\.)?\s+"
    rf"(?P<mon2>{_MONTH_NAMES_PAT})"
    rf"(?:,?\s*(?P<y2>(?:19|20)\d{{2}}))?(?!\w)",
    re.IGNORECASE,
)

# 1E. Yearless numeric range: 12/01 ~ 12/20, 12.01 ~ 12.20
_RE_RANGE_YEARLESS_NUM = re.compile(
    rf"(?<![\d./-])"
    rf"(?P<a1>\d{{1,2}})(?P<sep1>[./])(?P<b1>\d{{1,2}}){_DOW_OPT}"
    rf"{_RANGE_SEP}"
    rf"(?P<a2>\d{{1,2}})(?P<sep2>[./])(?P<b2>\d{{1,2}}){_DOW_OPT}"
    rf"(?:\s*(?:까지|まで))?(?![\d./-])",
    re.IGNORECASE,
)

# --- Category 2: Explicit Deadline patterns ---

# 2A. Korean/Japanese suffix 까지 / まで (or date immediately followed by 마감/종료)
_RE_DEADLINE_CJK_SUFFIX = re.compile(
    rf"(?:"
    rf"(?:(?P<era>令和)?(?P<yc>\d{{1,4}})\s*[년年]\s*)?(?P<mc>\d{{1,2}})\s*[월月]\s*(?P<dc>\d{{1,2}})\s*[일日]"
    rf"|(?<!\d)(?P<yn>(?:19|20)\d{{2}})\s*[./-]\s*(?P<mn>\d{{1,2}})\s*[./-]\s*(?P<dn>\d{{1,2}})\.?"
    rf"|(?<![\d./-])(?P<as>\d{{1,2}})[./](?P<bs>\d{{1,2}})(?![\d./-])"
    rf"){_DOW_OPT}{_TIME_OPT}\s*(?:까지|まで|(?:마감|종료)(?![가-힣]))",
)

# 2B. Open-start tilde deadline: ~12/31, ~ 2026.12.31, ~12월 31일
_RE_DEADLINE_TILDE = re.compile(
    rf"(?:~|〜|～)\s*(?:"
    rf"(?:(?P<era>令和)?(?P<yc>\d{{1,4}})\s*[년年]\s*)?(?P<mc>\d{{1,2}})\s*[월月]\s*(?P<dc>\d{{1,2}})\s*[일日]"
    rf"|(?P<yn>(?:19|20)\d{{2}})\s*[./-]\s*(?P<mn>\d{{1,2}})\s*[./-]\s*(?P<dn>\d{{1,2}})\.?"
    rf"|(?P<as>\d{{1,2}})[./](?P<bs>\d{{1,2}})(?![\d./-])"
    rf"){_DOW_OPT}{_TIME_OPT}(?:\s*(?:까지|まで))?",
)

# 2C. Labeled deadline prefix (KR / JP / EN)
_KR_JP_DEADLINE_LABEL = (
    r"(?:마감일시?|신청\s*마감|접수\s*마감|모집\s*마감|응모\s*마감|종료일시?|마감|기한|"
    r"締切日?|締め切り|応募締切|終了日|期限)"
)
_RE_DEADLINE_LABELED_CJK = re.compile(
    rf"{_KR_JP_DEADLINE_LABEL}\s*[:：]?\s*(?:"
    rf"(?:(?P<era>令和)?(?P<yc>\d{{1,4}})\s*[년年]\s*)?(?P<mc>\d{{1,2}})\s*[월月]\s*(?P<dc>\d{{1,2}})\s*[일日]"
    rf"|(?P<yn>(?:19|20)\d{{2}})\s*[./-]\s*(?P<mn>\d{{1,2}})\s*[./-]\s*(?P<dn>\d{{1,2}})\.?"
    rf"|(?P<as>\d{{1,2}})[./](?P<bs>\d{{1,2}})(?![\d./-])"
    rf"){_DOW_OPT}{_TIME_OPT}(?:\s*(?:까지|まで))?",
)

_EN_DEADLINE_LABEL = (
    r"(?:\b(?:until|through|thru|by|before|ends?(?:\s+on)?|closes?(?:\s+on)?|"
    r"valid\s+(?:until|through|thru)|open\s+(?:until|through)|"
    r"bis(?:\s+zum)?|endet\s+am|jusqu['’]au|fin\s+le)\s+|"
    r"\b(?:deadline|due(?:\s+(?:date|by))?|"
    r"bewerbungsfrist|einsendeschluss|meldeschluss|frist|"
    r"date\s+limite|cl[ôo]ture)\s*(?:[:：]\s*|\s+))"
)
_RE_DEADLINE_LABELED_EN = re.compile(
    rf"{_EN_DEADLINE_LABEL}(?:"
    rf"(?P<mon_m>{_MONTH_NAMES_PAT})\s+(?P<d_m>\d{{1,2}})(?:st|nd|rd|th|er|\.)?(?:,?\s*(?P<y_m>(?:19|20)\d{{2}}))?"
    rf"|(?P<d_d>\d{{1,2}})(?:st|nd|rd|th|er|\.)?\s+(?P<mon_d>{_MONTH_NAMES_PAT})(?:,?\s*(?P<y_d>(?:19|20)\d{{2}}))?"
    rf"|(?P<yn>(?:19|20)\d{{2}})[./-](?P<mn>\d{{1,2}})[./-](?P<dn>\d{{1,2}})"
    rf"|(?P<a4>\d{{1,2}})(?P<sep4>[./-])(?P<b4>\d{{1,2}})(?P=sep4)(?P<y4>(?:19|20)\d{{2}})"
    rf"|(?P<as>\d{{1,2}})/(?P<bs>\d{{1,2}})(?![\d/])"
    rf")(?![A-Za-z0-9])",
    re.IGNORECASE,
)

# 2D. Application-window labels. A date range or deadline right after one of these
# labels is the page's own sign-up window; it outranks unlabelled dates elsewhere
# on the page (sidebars, "other contests", footers).
_APPLY_WINDOW_LABEL_RE = re.compile(
    r"(?:접수|모집|신청|응모|참가\s*신청|참가\s*접수|등록|지원|제출|서류\s*접수)"
    r"(?:\s*(?:기간|기한|마감일?|일정|일시))?"
    r"|(?:募集|応募|受付|申込|申し込み|登録|エントリー)(?:期間|締切|締め切り|期限)?"
    r"|\b(?:registration|applications?|submissions?|sign[- ]?ups?|entries|"
    r"call\s+for\s+(?:papers|proposals|speakers)|cfp)\b"
    r"(?:\s+(?:period|window|deadline|dates?|open|opens|closes?|due|ends?))?",
    re.IGNORECASE,
)
_LABEL_LOOKBACK = 32


def _is_application_labelled(body: str, char_start: int, match_text: str = "") -> bool:
    """True when an application-window label sits right before the date (or inside a
    labelled-deadline match before its first digit), with no other digits in between."""
    if char_start < 0:
        return False
    lead = re.match(r"[^\d]*", match_text).group(0) if match_text else ""
    window = body[max(0, char_start - _LABEL_LOOKBACK) : char_start] + lead
    last = None
    for m in _APPLY_WINDOW_LABEL_RE.finditer(window):
        last = m
    if last is None:
        return False
    gap = window[last.end() :]
    return not re.search(r"\d", gap) and len(gap.strip(" \t|:：-–—()[]")) <= 12


# --- Category 3: Publication-labeled dates ---

_PUB_LABEL = (
    r"(?:작성일|등록일|게시일|발행일|출시일|배포일|입력|수정일|확인일|"
    r"公開日|投稿日|更新日|リリース日|配信日|"
    r"\bpublished(?:\s+on)?|\bposted(?:\s+on)?|\bupdated(?:\s+on)?|\breleased(?:\s+on)?|"
    r"\bsubmitted(?:\s+on)?|\brevised(?:\s+on)?|"
    r"\bretrieved(?:\s+on)?|\baccessed(?:\s+on)?|\barchived(?:\s+from\s+the\s+original)?(?:\s+on)?|"
    r"\bveröffentlicht(?:\s+am)?|\baktualisiert(?:\s+am)?|"
    r"\bpubli[ée](?:\s+le)?|\bmis\s+à\s+jour(?:\s+le)?)"
)

_BIBLIOGRAPHY_HEADING_RE = re.compile(
    r"\n[^\S\n]*(?:References|Works cited|Further reading|Bibliography|External links|참고\s*문헌|각주|외부\s*링크)\s*"
    r"(?:\n\s*\[\s*\n?edit\n?\s*\]|\n(?:\s*↑|\s*\[\d+\]|\s*(?:DOI|doi|ISBN)))",
    re.IGNORECASE,
)
_RE_PUB_LABELED = re.compile(
    rf"{_PUB_LABEL}\s*[:：]?\s*(?:"
    rf"(?:(?P<era>令和)?(?P<yc>\d{{1,4}})\s*[년年]\s*)?(?P<mc>\d{{1,2}})\s*[월月]\s*(?P<dc>\d{{1,2}})\s*[일日]"
    rf"|(?P<yn>(?:19|20)\d{{2}})\s*[./-]\s*(?P<mn>\d{{1,2}})\s*[./-]\s*(?P<dn>\d{{1,2}})\.?"
    rf"|(?P<a4>\d{{1,2}})(?P<sep4>[./-])(?P<b4>\d{{1,2}})(?P=sep4)(?P<y4>(?:19|20)\d{{2}})"
    rf"|(?P<mon_m>{_MONTH_NAMES_PAT})\s+(?P<d_m>\d{{1,2}})(?:st|nd|rd|th|er|\.)?,?\s*(?P<y_m>(?:19|20)\d{{2}})"
    rf"|(?P<d_d>\d{{1,2}})(?:st|nd|rd|th|er|\.)?\s+(?P<mon_d>{_MONTH_NAMES_PAT}),?\s*(?P<y_d>(?:19|20)\d{{2}})"
    rf")",
    re.IGNORECASE,
)

# --- Category 4: Standalone full dates (must include 4-digit year or Reiwa era) ---

_RE_STANDALONE_FULL = re.compile(
    rf"(?:"
    rf"(?P<era>令和)?(?P<yc>(?:19|20)\d{{2}}|\d{{1,2}})\s*[년年]\s*(?P<mc>\d{{1,2}})\s*[월月]\s*(?P<dc>\d{{1,2}})\s*[일日]"
    rf"|(?<!\d)(?P<yn>(?:19|20)\d{{2}})[./-](?P<mn>\d{{1,2}})[./-](?P<dn>\d{{1,2}})(?!\d)"
    rf"|(?<!\d)(?P<a4>\d{{1,2}})(?P<sep4>[./-])(?P<b4>\d{{1,2}})(?P=sep4)(?P<y4>(?:19|20)\d{{2}})(?!\d)"
    rf"|\b(?P<mon_m>{_MONTH_NAMES_PAT})\s+(?P<d_m>\d{{1,2}})(?:st|nd|rd|th|er|\.)?,?\s+(?P<y_m>(?:19|20)\d{{2}})\b"
    rf"|\b(?P<d_d>\d{{1,2}})(?:st|nd|rd|th|er|\.)?\s+(?P<mon_d>{_MONTH_NAMES_PAT}),?\s+(?P<y_d>(?:19|20)\d{{2}})\b"
    rf")",
    re.IGNORECASE,
)

# --- Closure marker patterns ---

_DATE_FOLLOW_RE = re.compile(
    rf"^\s*(?:[:：]\s*)?(?:[~〜～]\s*)?(?:"
    rf"(?:19|20)\d{{2}}\s*[./년年-]"
    rf"|令和\d{{1,2}}年"
    rf"|\d{{1,2}}\s*[월月]"
    rf"|\d{{1,2}}\s*[./-]\s*\d{{1,2}}"
    rf"|{_MONTH_NAMES_PAT}\s+\d{{1,2}}"
    rf")",
    re.IGNORECASE,
)

_DATE_PRECEDE_RE = re.compile(
    rf"(?:(?:19|20)\d{{2}}\s*[./-]\s*\d{{1,2}}\s*[./-]\s*\d{{1,2}}\.?|"
    rf"\d{{1,2}}\s*[월月]\s*\d{{1,2}}\s*[일日]|"
    rf"\d{{1,2}}[./]\d{{1,2}}|까지|まで){_DOW_OPT}{_TIME_OPT}\s*$"
)

_KR_STRONG_CLOSURES = (
    re.compile(r"종료된\s*(?:이벤트|행사|프로모션|캠페인|설문|공모전|모집|공고)"),
    re.compile(r"(?:(?:신청|접수|모집|응모|이벤트|행사)\s*)?(?:마감|종료)(?:되었습니다|됐습니다)"),
    re.compile(
        r"(?:본|해당)\s*(?:이벤트|행사|프로모션|캠페인|설문|공모전|모집|공고)(?:은|는)"
        r"\s*(?:마감|종료)(?=\s*(?:[.!?]|$))"
    ),
)

_KR_SOFT_CLOSURE_RE = re.compile(
    r"(?:선착순|조기)\s*(?:마감|종료)(?!\s*(?:시|될|할|예정|가능|될\s*수))"
)

_KR_WINNER_RE = re.compile(r"당첨자\s*발표")
_KR_WINNER_FUTURE_FOLLOW_RE = re.compile(r"^\s*(?:예정|일정)")

_KR_APPLY_CLOSE_RE = re.compile(r"(?:신청|접수|모집|응모|이벤트|행사)\s*(?:마감|종료)")
_KR_BARE_CLOSE_RE = re.compile(r"(?:마감|종료)")
_KR_CLOSE_NON_CLOSURE_FOLLOW_RE = re.compile(
    r"^(?:일|일자|기한|시간|시각|임박|예정|전|까지|후|시|될|할|가능|안내|공지|기준|직전|재|처리|공사|버튼|"
    r"\s+(?:임박|예정|전|까지|후|시|될|할|가능|직전))"
)
_KR_CLOSE_VALID_HANGUL_FOLLOW = re.compile(r"^(?:되었|됐|됨|함|합|입|완|했|하)")
_KR_NON_CLOSURE_PREFIX_RE = re.compile(
    r"(?:입장|매표|티켓|발권|주문|라스트오더|소진\s*시|우천\s*시|재료\s*소진)\s*$"
)
_KR_TIME_FOLLOW_RE = re.compile(r"^\s*(?:시간\s*[:：]?\s*)?(?:(?:오전|오후)\s*)?\d{1,2}\s*[:시]")

_JP_STRONG_CLOSURES = (
    re.compile(r"(?:受付|応募|募集|キャンペーン|販売)終了"),
    re.compile(r"終了(?:しました|いたしました|済)"),
    re.compile(r"締[め]?切りました"),
)
_JP_BARE_CLOSE_RE = re.compile(r"終了")
_JP_NON_CLOSURE_FOLLOW_RE = re.compile(
    r"^(?:日|予定|まで|後|前|時刻|時間|する場合|となります|となる場合|次第|間近)"
)
_JP_NON_CLOSURE_PREFIX_RE = re.compile(
    r"(?:入館|入場|最終入場|なくなり次第|無くなり次第|達し次第|売り切れ次第|荒天|雨天|予定数)\s*$"
)
_JP_ARCHIVE_OR_TIME_FOLLOW_RE = re.compile(
    r"^(?:\s*\d{1,2}\s*[:：時]|した(?:展覧会|展示|イベント|企画)|の(?:展覧会|展示)|展覧会)"
)

_EN_ENDED_RE = re.compile(r"\bended\b", re.IGNORECASE)
_EN_CLOSED_RE = re.compile(r"\bclosed\b", re.IGNORECASE)
_EN_EXPIRED_RE = re.compile(r"\bexpired\b", re.IGNORECASE)
_EN_NO_LONGER_RE = re.compile(r"\bno\s+longer\s+accepting\b", re.IGNORECASE)
_EN_NEGATION_PREFIX_RE = re.compile(r"(?:\bnot|\bn't|\bnever|\bnon-|\bun)\s*$", re.IGNORECASE)
_EN_CLOSED_DET_PREFIX_RE = re.compile(
    r"(?:\b(?:this|that|the|an?|its|their|our|your|my|any|each|every|some|such)|half-|semi-)\s*$",
    re.IGNORECASE,
)
_EN_WEEKDAYS_PAT = (
    r"(?:Mon(?:day)?s?|Tue(?:sday)?s?|Wed(?:nesday)?s?|Thu(?:rsday)?s?|"
    r"Fri(?:day)?s?|Sat(?:urday)?s?|Sun(?:day)?s?)"
)
_EN_CLOSED_NON_CLOSURE_FOLLOW_RE = re.compile(
    rf"^(?:-source|\s+(?:source|beta|alpha|loop|caption|captions|circuit|door|doors|system|form|set|sets|"
    rf"domain|domains|interval|intervals|world|curve|curves|manifold|manifolds|chain|chains|graph|graphs|"
    rf"group|groups|field|fields|topology|under|to|box|range|"
    rf"{_EN_WEEKDAYS_PAT}|daily|weekdays|weekends|(?:public\s+)?holidays|Christmas|Thanksgiving|New\s+Year|"
    rf"{_MONTH_NAMES_PAT}|"
    rf"on\s+(?:{_EN_WEEKDAYS_PAT}|(?:public\s+)?holidays|Christmas|Thanksgiving|New\s+Year|{_MONTH_NAMES_PAT}|\d{{1,2}})|"
    rf"for\s+(?:lunch|maintenance|renovation|cleaning|(?:the\s+)?holidays?|private)|"
    rf"at\s+\d|from\s+\d|between\s+\d))\b",
    re.IGNORECASE,
)
_DE_FR_CLOSURE_PATTERNS = (
    re.compile(r"\bbewerbungsfrist\s+(?:ist\s+)?abgelaufen\b", re.IGNORECASE),
    re.compile(
        r"\b(?:veranstaltung|ausstellung|aktion|ausschreibung)\s+(?:ist\s+)?beendet\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:exposition|inscription|candidature|concours)\s+(?:est\s+)?(?:termin[ée]e?|cl[ôo]tur[ée]e?)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\binscriptions?\s+closes?\b", re.IGNORECASE),
)

# Bracketed Korean closure tag at the start of the text or of any line.
_KR_BRACKET_CLOSURE_RE = re.compile(
    r"^[ \t]*(?:\[|\(|【)\s*(?:신청|접수|모집|응모|참가|예약)?\s*(?:마감|종료)\s*(?:\]|\)|】)",
    re.MULTILINE,
)

# English strong closure phrases: an explicit statement that the opportunity itself is over.
_EN_STRONG_SUBJECT_CLOSED_RE = re.compile(
    r"\b(?:applications?|registrations?|submissions?|entries|enrol(?:l)?ments?|sign-?ups?|"
    r"the\s+call\s+for\s+(?:papers|proposals)|cfp|ticket\s+sales|sales|voting|nominations?)"
    r"\s+(?:(?:are|is|have|has)\s+(?:now\s+)?(?:been\s+)?(?:closed|ended|over)|(?:now\s+)?(?:closed|ended))\b",
    re.IGNORECASE,
)
_EN_STRONG_DET_CLOSED_RE = re.compile(
    r"\b(?:this|the)\s+(?:event|sale|offer|promotional\s+offer|promotion|campaign|contest|"
    r"competition|giveaway|hackathon|program(?:me)?|application\s+period|survey|auction|"
    r"listing|job|position|posting)\s+(?:has|have|is)\s+(?:now\s+)?(?:ended|closed|expired|over)\b",
    re.IGNORECASE,
)

# A complete venue closure sentence, without an opening-hours qualifier.
_EN_VENUE_CLOSED_RE = re.compile(
    r"\b(?:this|the)\s+venue\s+is\s+(?:permanently\s+)?closed(?=\s*(?:[.!?]|$))",
    re.IGNORECASE,
)

# Venue-hours style follow for "closed" (weekdays, holidays, "closed on 24 December", etc.).
# These never close a page; they are kept as hints only.
_EN_CLOSED_HOURS_FOLLOW_RE = re.compile(
    rf"^(?:\s+(?:{_EN_WEEKDAYS_PAT}|daily|weekdays|weekends|(?:public\s+)?holidays|"
    rf"Christmas|Thanksgiving|New\s+Year|{_MONTH_NAMES_PAT}|"
    rf"on\s+(?:{_EN_WEEKDAYS_PAT}|(?:public\s+)?holidays|Christmas|Thanksgiving|New\s+Year|"
    rf"{_MONTH_NAMES_PAT}|\d{{1,2}})|"
    rf"for\s+(?:lunch|maintenance|renovation|cleaning|(?:the\s+)?holidays?|private)|"
    rf"at\s+\d|from\s+\d|between\s+\d))\b",
    re.IGNORECASE,
)
_EN_CLOSED_RANGE_PREFIX_RE = re.compile(
    r"\bclosed(?:\s+to\s+the\s+public)?(?:\s+(?:from|on|between))?\s*[:–—-]?\s*$",
    re.IGNORECASE,
)


@dataclass
class _DateRangeMatch:
    start: dt.date
    end: dt.date
    span: str
    char_start: int = -1


@dataclass
class _SingleDateMatch:
    date: dt.date
    span: str
    char_start: int
    char_end: int


def _safe_date(year: int, month: int, day: int) -> dt.date | None:
    if not (1990 <= year <= 2100 and 1 <= month <= 12 and 1 <= day <= 31):
        return None
    try:
        return dt.date(year, month, day)
    except ValueError:
        return None


def _parse_year_with_era(year_str: str | None, era: str | None) -> int | None:
    if not year_str:
        return None
    val = int(year_str)
    if era == "令和":
        return 2018 + val
    if val < 100:
        return None
    return val


def _month_from_name(name: str) -> int | None:
    return _MONTH_MAP.get(name.rstrip(".").lower())


_HINT_YEAR_RE = re.compile(r"(?<!\d)(20\d{2})(?!\d)")


def _season_anchor(hint: str | None, pub_date: dt.date, today: dt.date) -> dt.date | None:
    """Move the year anchor to a newer year that the page's title or URL names.

    A page rewritten for a new season often keeps its first publication date. Its
    title or URL ("2026 Holiday Guide", /christmas-2026-dates/) then names the year
    that dates without a year belong to. The earliest such year after the publication
    year wins, so "2026-2027" anchors to 2026. Years after next year are ignored.
    """
    if not hint:
        return None
    newer = sorted(
        y
        for y in {int(m) for m in _HINT_YEAR_RE.findall(hint)}
        if pub_date.year < y <= today.year + 1
    )
    if not newer:
        return None
    return dt.date(newer[0], pub_date.month, min(pub_date.day, 28))


def _infer_year(month: int, day: int, anchor: dt.date) -> dt.date | None:
    cand = _safe_date(anchor.year, month, day)
    if cand is None:
        return _safe_date(anchor.year + 1, month, day)
    if (anchor - cand).days > 270:
        rolled = _safe_date(anchor.year + 1, month, day)
        if rolled is not None:
            return rolled
    return cand


def _resolve_ordered_md(a: int, b: int, year: int, date_order: str) -> dt.date | None:
    if date_order == "DMY":
        d = _safe_date(year, b, a)
        if d is not None:
            return d
        if b > 12 and a <= 12:
            return _safe_date(year, a, b)
        return None
    d = _safe_date(year, a, b)
    if d is not None:
        return d
    if a > 12 and b <= 12:
        return _safe_date(year, b, a)
    return None


def _resolve_yearless_md(a: int, b: int, anchor: dt.date, date_order: str) -> dt.date | None:
    if date_order == "DMY":
        if 1 <= b <= 12 and 1 <= a <= 31:
            d = _infer_year(b, a, anchor)
            if d is not None:
                return d
        if b > 12 and 1 <= a <= 12:
            return _infer_year(a, b, anchor)
        return None
    if 1 <= a <= 12 and 1 <= b <= 31:
        d = _infer_year(a, b, anchor)
        if d is not None:
            return d
    if a > 12 and 1 <= b <= 12:
        return _infer_year(b, a, anchor)
    return None


def _extract_date_from_groups(
    m: re.Match[str],
    *,
    anchor: dt.date,
    date_order: str,
) -> dt.date | None:
    g = m.groupdict()

    if g.get("mc") and g.get("dc"):
        month = int(g["mc"])
        day = int(g["dc"])
        year = _parse_year_with_era(g.get("yc"), g.get("era"))
        if year is not None:
            return _safe_date(year, month, day)
        if g.get("yc") is not None:
            # Had a 1-2 digit year without era (e.g. invalid standalone year)
            return None
        return _infer_year(month, day, anchor)

    if g.get("yn") and g.get("mn") and g.get("dn"):
        return _safe_date(int(g["yn"]), int(g["mn"]), int(g["dn"]))

    if g.get("a4") and g.get("b4") and g.get("y4"):
        return _resolve_ordered_md(int(g["a4"]), int(g["b4"]), int(g["y4"]), date_order)

    if g.get("mon_m") and g.get("d_m"):
        mon = _month_from_name(g["mon_m"])
        if mon is None:
            return None
        day = int(g["d_m"])
        if g.get("y_m"):
            return _safe_date(int(g["y_m"]), mon, day)
        return _infer_year(mon, day, anchor)

    if g.get("mon_d") and g.get("d_d"):
        mon = _month_from_name(g["mon_d"])
        if mon is None:
            return None
        day = int(g["d_d"])
        if g.get("y_d"):
            return _safe_date(int(g["y_d"]), mon, day)
        return _infer_year(mon, day, anchor)

    if g.get("as") and g.get("bs"):
        return _resolve_yearless_md(int(g["as"]), int(g["bs"]), anchor, date_order)

    return None


def _parse_published_date(published_at: str | None, date_order: str) -> dt.date | None:
    if not published_at:
        return None
    raw = published_at.strip()
    if not raw:
        return None

    # ISO 8601 date or datetime
    iso_m = re.match(r"^((?:19|20)\d{2})-(\d{2})-(\d{2})", raw)
    if iso_m:
        return _safe_date(int(iso_m.group(1)), int(iso_m.group(2)), int(iso_m.group(3)))

    # RFC 2822 (RSS pubDate)
    try:
        parsed_dt = email.utils.parsedate_to_datetime(raw)
        if parsed_dt is not None:
            return parsed_dt.date()
    except (TypeError, ValueError, IndexError):
        pass

    # Fallback to standalone full date parser
    m = _RE_STANDALONE_FULL.search(raw)
    if m:
        return _extract_date_from_groups(m, anchor=dt.date.today(), date_order=date_order)
    return None


def _extract_ranges(
    text: str,
    *,
    anchor: dt.date,
    date_order: str,
) -> list[_DateRangeMatch]:
    ranges: list[_DateRangeMatch] = []
    consumed_spans: list[tuple[int, int]] = []

    def _overlaps(s: int, e: int) -> bool:
        return any(not (e <= cs or s >= ce) for cs, ce in consumed_spans)

    # 1A. YMD numeric ranges
    for m in _RE_RANGE_YMD.finditer(text):
        y1, m1, d1 = int(m.group("y1")), int(m.group("m1")), int(m.group("d1"))
        start = _safe_date(y1, m1, d1)
        if start is None:
            continue
        m2, d2 = int(m.group("m2")), int(m.group("d2"))
        y2 = int(m.group("y2")) if m.group("y2") else y1
        end = _safe_date(y2, m2, d2)
        if end is not None and not m.group("y2") and end < start:
            end = _safe_date(y1 + 1, m2, d2)
        if end is not None and end >= start:
            ranges.append(
                _DateRangeMatch(start=start, end=end, span=m.group(0).strip(), char_start=m.start())
            )
            consumed_spans.append(m.span())

    # 1B. CJK ranges
    for m in _RE_RANGE_CJK.finditer(text):
        if _overlaps(*m.span()):
            continue
        y1 = _parse_year_with_era(m.group("y1"), m.group("era1"))
        m1, d1 = int(m.group("m1")), int(m.group("d1"))
        if m.group("y1") and y1 is None:
            continue
        start = _safe_date(y1, m1, d1) if y1 is not None else _infer_year(m1, d1, anchor)
        if start is None:
            continue

        y2 = _parse_year_with_era(m.group("y2"), m.group("era2"))
        if m.group("y2") and y2 is None:
            continue
        m2 = int(m.group("m2")) if m.group("m2") else m1
        d2 = int(m.group("d2"))
        target_y2 = y2 if y2 is not None else start.year
        end = _safe_date(target_y2, m2, d2)
        if end is not None and y2 is None and end < start:
            end = _safe_date(start.year + 1, m2, d2)
        if end is not None and end >= start:
            ranges.append(
                _DateRangeMatch(start=start, end=end, span=m.group(0).strip(), char_start=m.start())
            )
            consumed_spans.append(m.span())

    # 1C. MDY / DMY numeric ranges
    for m in _RE_RANGE_MDY_DMY.finditer(text):
        if _overlaps(*m.span()):
            continue
        y2 = int(m.group("y2"))
        y1 = int(m.group("y1")) if m.group("y1") else y2
        start = _resolve_ordered_md(int(m.group("a1")), int(m.group("b1")), y1, date_order)
        end = _resolve_ordered_md(int(m.group("a2")), int(m.group("b2")), y2, date_order)
        if start is not None and end is not None and end >= start:
            ranges.append(
                _DateRangeMatch(start=start, end=end, span=m.group(0).strip(), char_start=m.start())
            )
            consumed_spans.append(m.span())

    # 1D-1. English month-first ranges
    for m in _RE_RANGE_ENG_MDY.finditer(text):
        if _overlaps(*m.span()):
            continue
        mon1 = _month_from_name(m.group("mon1"))
        if mon1 is None:
            continue
        mon2_raw = m.group("mon2a") or m.group("mon2b")
        mon2 = _month_from_name(mon2_raw) if mon2_raw else mon1
        if mon2 is None:
            continue
        d1 = int(m.group("d1"))
        d2 = int(m.group("d2a") or m.group("d2b"))
        y1_s = m.group("y1")
        y2_s = m.group("y2a") or m.group("y2b")
        if y1_s and y2_s:
            start = _safe_date(int(y1_s), mon1, d1)
            end = _safe_date(int(y2_s), mon2, d2)
        elif y2_s:
            y2_val = int(y2_s)
            end = _safe_date(y2_val, mon2, d2)
            start = _safe_date(y2_val, mon1, d1)
            if start is not None and end is not None and start > end:
                start = _safe_date(y2_val - 1, mon1, d1)
        elif y1_s:
            y1_val = int(y1_s)
            start = _safe_date(y1_val, mon1, d1)
            end = _safe_date(y1_val, mon2, d2)
            if start is not None and end is not None and end < start:
                end = _safe_date(y1_val + 1, mon2, d2)
        else:
            start = _infer_year(mon1, d1, anchor)
            if start is None:
                continue
            end = _safe_date(start.year, mon2, d2)
            if end is not None and end < start:
                end = _safe_date(start.year + 1, mon2, d2)
        if start is not None and end is not None and end >= start:
            ranges.append(
                _DateRangeMatch(start=start, end=end, span=m.group(0).strip(), char_start=m.start())
            )
            consumed_spans.append(m.span())

    # 1D-2. English day-first ranges
    for m in _RE_RANGE_ENG_DMY.finditer(text):
        if _overlaps(*m.span()):
            continue
        mon2 = _month_from_name(m.group("mon2"))
        if mon2 is None:
            continue
        mon1 = _month_from_name(m.group("mon1")) if m.group("mon1") else mon2
        if mon1 is None:
            continue
        d1, d2 = int(m.group("d1")), int(m.group("d2"))
        y1_s, y2_s = m.group("y1"), m.group("y2")
        if y1_s and y2_s:
            start = _safe_date(int(y1_s), mon1, d1)
            end = _safe_date(int(y2_s), mon2, d2)
        elif y2_s:
            y2_val = int(y2_s)
            end = _safe_date(y2_val, mon2, d2)
            start = _safe_date(y2_val, mon1, d1)
            if start is not None and end is not None and start > end:
                start = _safe_date(y2_val - 1, mon1, d1)
        else:
            start = _infer_year(mon1, d1, anchor)
            if start is None:
                continue
            end = _safe_date(start.year, mon2, d2)
            if end is not None and end < start:
                end = _safe_date(start.year + 1, mon2, d2)
        if start is not None and end is not None and end >= start:
            ranges.append(
                _DateRangeMatch(start=start, end=end, span=m.group(0).strip(), char_start=m.start())
            )
            consumed_spans.append(m.span())

    # 1E. Yearless numeric slash/dot ranges
    for m in _RE_RANGE_YEARLESS_NUM.finditer(text):
        if _overlaps(*m.span()):
            continue
        start = _resolve_yearless_md(int(m.group("a1")), int(m.group("b1")), anchor, date_order)
        if start is None:
            continue
        a2, b2 = int(m.group("a2")), int(m.group("b2"))
        end = _resolve_ordered_md(a2, b2, start.year, date_order)
        if end is not None and end < start:
            end = _resolve_ordered_md(a2, b2, start.year + 1, date_order)
        if end is not None and end >= start:
            ranges.append(
                _DateRangeMatch(start=start, end=end, span=m.group(0).strip(), char_start=m.start())
            )
            consumed_spans.append(m.span())

    return ranges


def _extract_explicit_deadlines(
    text: str,
    *,
    anchor: dt.date,
    date_order: str,
) -> list[_SingleDateMatch]:
    deadlines: list[_SingleDateMatch] = []
    seen_spans: list[tuple[int, int]] = []

    def _overlaps(s: int, e: int) -> bool:
        return any(not (e <= cs or s >= ce) for cs, ce in seen_spans)

    for pattern in (
        _RE_DEADLINE_LABELED_CJK,
        _RE_DEADLINE_LABELED_EN,
        _RE_DEADLINE_CJK_SUFFIX,
        _RE_DEADLINE_TILDE,
    ):
        for m in pattern.finditer(text):
            if _overlaps(*m.span()):
                continue
            d = _extract_date_from_groups(m, anchor=anchor, date_order=date_order)
            if d is not None:
                deadlines.append(
                    _SingleDateMatch(
                        date=d,
                        span=m.group(0).strip(),
                        char_start=m.start(),
                        char_end=m.end(),
                    )
                )
                seen_spans.append(m.span())
    return deadlines


def _extract_pub_labeled_dates(
    text: str,
    *,
    anchor: dt.date,
    date_order: str,
) -> list[_SingleDateMatch]:
    matches: list[_SingleDateMatch] = []
    for m in _RE_PUB_LABELED.finditer(text):
        d = _extract_date_from_groups(m, anchor=anchor, date_order=date_order)
        if d is not None:
            matches.append(
                _SingleDateMatch(
                    date=d,
                    span=m.group(0).strip(),
                    char_start=m.start(),
                    char_end=m.end(),
                )
            )
    return matches


def _extract_standalone_dates(
    text: str,
    *,
    anchor: dt.date,
    date_order: str,
    exclude_spans: list[tuple[int, int]],
) -> list[_SingleDateMatch]:
    matches: list[_SingleDateMatch] = []
    for m in _RE_STANDALONE_FULL.finditer(text):
        s, e = m.span()
        if any(not (e <= xs or s >= xe) for xs, xe in exclude_spans):
            continue
        # Ignore bare bibliographic/citation dates like "(2022-05-31)" or "↑ Author (2025-12-14)"
        if s > 0 and e < len(text) and text[s - 1] == "(" and text[e] == ")":
            continue
        ctx_line_start = max(0, text.rfind("\n", 0, max(0, s - 48)))
        if "↑" in text[ctx_line_start:s]:
            continue
        d = _extract_date_from_groups(m, anchor=anchor, date_order=date_order)
        if d is not None:
            matches.append(
                _SingleDateMatch(
                    date=d,
                    span=m.group(0).strip(),
                    char_start=s,
                    char_end=e,
                )
            )
    return matches


def _detect_closure_markers(
    text: str,
    *,
    today: dt.date,
    anchor: dt.date,
    date_order: str,
) -> tuple[list[str], list[str], list[str]]:
    """Return (strong, weak, notes) closure cues.

    strong markers always close a page; weak markers close it only when no future end date is
    known; notes (opening-hours wording such as "closed on Mondays") never close it.
    """
    strong: list[str] = []
    weak: list[str] = []
    notes: list[str] = []
    seen_lower: set[str] = set()
    covered_spans: list[tuple[int, int]] = []
    strong_spans: list[tuple[int, int]] = []

    def _add(target: list[str], label: str, span: tuple[int, int]) -> None:
        key = label.strip().lower()
        if key and key not in seen_lower:
            seen_lower.add(key)
            target.append(label.strip())
        covered_spans.append(span)
        if target is strong:
            strong_spans.append(span)

    def _is_covered(span: tuple[int, int]) -> bool:
        s, e = span
        return any(cs <= s and e <= ce for cs, ce in covered_spans)

    def _covered_by_strong(span: tuple[int, int]) -> bool:
        s, e = span
        return any(cs <= s and e <= ce for cs, ce in strong_spans)

    def _add_weak(label: str, span: tuple[int, int]) -> None:
        if _covered_by_strong(span):
            return
        _add(weak, label, span)

    # --- STRONG: an explicit statement that the whole page's opportunity is over ---

    # 1. Strong Korean closure patterns
    for pat in _KR_STRONG_CLOSURES:
        for m in pat.finditer(text):
            _add(strong, m.group(0), m.span())

    # 2. 당첨자 발표 (exclude future scheduled winner announcements like "당첨자 발표 예정" or future date)
    for m in _KR_WINNER_RE.finditer(text):
        tail = text[m.end() : m.end() + 40]
        if _KR_WINNER_FUTURE_FOLLOW_RE.match(tail):
            continue
        date_follow = _DATE_FOLLOW_RE.match(tail)
        if date_follow:
            # Check whether the following date is in the future
            sub_m = _RE_STANDALONE_FULL.search(tail[:30])
            sub_d = (
                _extract_date_from_groups(sub_m, anchor=anchor, date_order=date_order)
                if sub_m
                else None
            )
            if sub_d is None:
                cjk_m = re.search(r"(\d{1,2})\s*월\s*(\d{1,2})\s*일", tail[:25])
                if cjk_m:
                    sub_d = _infer_year(int(cjk_m.group(1)), int(cjk_m.group(2)), anchor)
            if sub_d is not None and sub_d > today:
                continue
        _add(strong, m.group(0), m.span())

    # 3. Bracketed Korean closure tag at the start of the text or of a line
    for m in _KR_BRACKET_CLOSURE_RE.finditer(text):
        _add(strong, m.group(0), m.span())

    # 4. Japanese strong closure markers
    for pat in _JP_STRONG_CLOSURES:
        for m in pat.finditer(text):
            prefix = text[max(0, m.start() - 16) : m.start()]
            tail = text[m.end() : m.end() + 30]
            if _JP_NON_CLOSURE_PREFIX_RE.search(prefix) or _JP_ARCHIVE_OR_TIME_FOLLOW_RE.match(
                tail
            ):
                continue
            _add(strong, m.group(0), m.span())

    # 5. English strong closure markers
    for m in _EN_NO_LONGER_RE.finditer(text):
        _add(strong, "no longer accepting", m.span())

    for pat in (_EN_STRONG_SUBJECT_CLOSED_RE, _EN_STRONG_DET_CLOSED_RE, _EN_VENUE_CLOSED_RE):
        for m in pat.finditer(text):
            prefix = text[max(0, m.start() - 16) : m.start()]
            if _EN_NEGATION_PREFIX_RE.search(prefix):
                continue
            _add(strong, m.group(0), m.span())

    # 6. German and French strong closure markers
    for pat in _DE_FR_CLOSURE_PATTERNS:
        for m in pat.finditer(text):
            _add(strong, m.group(0), m.span())

    # --- WEAK: a word that may refer to one item, an opening-hours note, or a past sub-event ---

    # 7. Korean soft cues (선착순/조기 마감) that may refer to a single sub-program
    for m in _KR_SOFT_CLOSURE_RE.finditer(text):
        _add_weak(m.group(0), m.span())

    # 8. Compound Korean markers (신청 마감, 접수 마감, 이벤트 종료, etc.)
    for m in _KR_APPLY_CLOSE_RE.finditer(text):
        if _is_covered(m.span()):
            continue
        prefix = text[max(0, m.start() - 16) : m.start()]
        tail = text[m.end() : m.end() + 30]
        if (
            _KR_NON_CLOSURE_PREFIX_RE.search(prefix)
            or _KR_TIME_FOLLOW_RE.match(tail)
            or _KR_CLOSE_NON_CLOSURE_FOLLOW_RE.match(tail)
            or _DATE_FOLLOW_RE.match(tail)
        ):
            continue
        _add_weak(m.group(0), m.span())

    # 9. Bare Korean 마감 / 종료 (strictly guard against 마감일: ..., 마감 12월 20일, 12월 20일 마감, 입장 마감 20:30, etc.)
    for m in _KR_BARE_CLOSE_RE.finditer(text):
        if _is_covered(m.span()):
            continue
        prefix = text[max(0, m.start() - 32) : m.start()]
        tail = text[m.end() : m.end() + 30]
        if (
            _KR_NON_CLOSURE_PREFIX_RE.search(prefix)
            or _KR_TIME_FOLLOW_RE.match(tail)
            or _KR_CLOSE_NON_CLOSURE_FOLLOW_RE.match(tail)
            or _DATE_FOLLOW_RE.match(tail)
        ):
            continue
        if _DATE_PRECEDE_RE.search(prefix) and not _KR_CLOSE_VALID_HANGUL_FOLLOW.match(tail):
            continue
        # If immediately followed by a Hangul syllable, only accept known closure inflections
        if (
            tail
            and "\uac00" <= tail[0] <= "\ud7a3"
            and not _KR_CLOSE_VALID_HANGUL_FOLLOW.match(tail)
        ):
            continue
        _add_weak(m.group(0), m.span())

    # 10. Japanese bare 終了
    for m in _JP_BARE_CLOSE_RE.finditer(text):
        if _is_covered(m.span()):
            continue
        prefix = text[max(0, m.start() - 16) : m.start()]
        tail = text[m.end() : m.end() + 30]
        if (
            _JP_NON_CLOSURE_PREFIX_RE.search(prefix)
            or _JP_ARCHIVE_OR_TIME_FOLLOW_RE.match(tail)
            or _JP_NON_CLOSURE_FOLLOW_RE.match(tail)
            or _DATE_FOLLOW_RE.match(tail)
        ):
            continue
        _add_weak(m.group(0), m.span())

    # 11. English weak words (bare ended / closed / expired)
    for m in _EN_ENDED_RE.finditer(text):
        prefix = text[max(0, m.start() - 16) : m.start()]
        if _EN_NEGATION_PREFIX_RE.search(prefix):
            continue
        _add_weak("ended", m.span())

    for m in _EN_CLOSED_RE.finditer(text):
        prefix = text[max(0, m.start() - 20) : m.start()]
        tail = text[m.end() : m.end() + 28]
        if _EN_NEGATION_PREFIX_RE.search(prefix):
            continue
        if _EN_CLOSED_DET_PREFIX_RE.search(prefix) and (
            tail.startswith(",") or re.match(r"^\s+[A-Za-z]", tail)
        ):
            continue
        if _EN_CLOSED_NON_CLOSURE_FOLLOW_RE.match(tail):
            if _EN_CLOSED_HOURS_FOLLOW_RE.match(tail) and "closed" not in notes:
                notes.append("closed")
            continue
        _add_weak("closed", m.span())

    for m in _EN_EXPIRED_RE.finditer(text):
        prefix = text[max(0, m.start() - 16) : m.start()]
        if _EN_NEGATION_PREFIX_RE.search(prefix):
            continue
        _add_weak("expired", m.span())

    return strong, weak, notes


def classify_temporal_status(
    today: dt.date,
    *,
    start_date: dt.date | None,
    end_date: dt.date | None,
    published: dt.date | None,
    closed: bool,
    freshness_days: int | None,
) -> TemporalStatus:
    """Classify observations as of this regional date and the current search constraints."""
    status = TemporalStatus.UNKNOWN
    if closed or (end_date is not None and end_date < today):
        status = TemporalStatus.EXPIRED
    elif start_date is not None and start_date > today:
        status = TemporalStatus.UPCOMING
    elif end_date is not None:
        days_left = (end_date - today).days
        status = TemporalStatus.CLOSING_SOON if 0 <= days_left <= 3 else TemporalStatus.ACTIVE
    elif published is not None and freshness_days is not None:
        age_days = (today - published).days
        status = TemporalStatus.EXPIRED if age_days > freshness_days else TemporalStatus.ACTIVE

    return status


def extract_temporal_facts(
    text: str,
    *,
    region: RegionPack,
    today: dt.date | None = None,
    published_at: str | None = None,
    freshness_days: int | None = None,
    structured_ranges: list[tuple[str | None, str | None]] | None = None,
    year_hint: str | None = None,
) -> TemporalFacts:
    """Extract region-aware dates, date ranges, deadlines, closure markers, and temporal status.

    `year_hint` is the page title and URL. A newer year named there replaces the
    publication year when dates without a year are resolved.
    """
    ref_today = today or dt.date.fromisoformat(region.now_context().iso_date)
    date_order = region.date_order
    raw_body = text or ""
    bib_match = _BIBLIOGRAPHY_HEADING_RE.search(raw_body)
    body = raw_body[: bib_match.start()] if bib_match is not None else raw_body

    pub_date = _parse_published_date(published_at, date_order)
    pub_labeled = _extract_pub_labeled_dates(body, anchor=ref_today, date_order=date_order)
    if pub_date is None and pub_labeled:
        pub_date = pub_labeled[0].date

    anchor = pub_date if pub_date is not None else ref_today
    if pub_date is not None:
        anchor = _season_anchor(year_hint, pub_date, ref_today) or anchor

    ranges = []
    closed_windows = []
    for date_range in _extract_ranges(body, anchor=anchor, date_order=date_order):
        prefix = body[max(0, date_range.char_start - 60) : date_range.char_start]
        closure = _EN_CLOSED_RANGE_PREFIX_RE.search(prefix)
        if closure and not _EN_NEGATION_PREFIX_RE.search(prefix[: closure.start()]):
            closed_windows.append(" ".join(f"{closure.group()}{date_range.span}".split()))
        else:
            ranges.append(date_range)
    deadlines = _extract_explicit_deadlines(body, anchor=anchor, date_order=date_order)
    for raw_start, raw_end in structured_ranges or []:
        s_date = _parse_published_date(raw_start, date_order) if raw_start else None
        e_date = _parse_published_date(raw_end, date_order) if raw_end else None
        if s_date is not None and e_date is not None and e_date >= s_date:
            ranges.append(
                _DateRangeMatch(
                    start=s_date,
                    end=e_date,
                    span=f"{s_date.isoformat()} ~ {e_date.isoformat()}",
                )
            )
        elif e_date is not None:
            deadlines.append(
                _SingleDateMatch(
                    date=e_date,
                    span=e_date.isoformat(),
                    char_start=0,
                    char_end=0,
                )
            )

    start_date: dt.date | None = None
    end_date: dt.date | None = None
    observed_span: str | None = None
    standalone_date: _SingleDateMatch | None = None

    basis = "publication" if pub_date else "unknown"
    labelled: list[tuple[int, _DateRangeMatch | _SingleDateMatch]] = [
        (r.char_start, r) for r in ranges if _is_application_labelled(body, r.char_start)
    ] + [
        (d.char_start, d) for d in deadlines if _is_application_labelled(body, d.char_start, d.span)
    ]
    if labelled:
        # The first labelled window in reading order is the page's own; later ones are
        # usually listings of other items.
        _, first = min(labelled, key=lambda item: item[0])
        if isinstance(first, _DateRangeMatch):
            basis = "range"
            start_date, end_date = first.start, first.end
        else:
            basis = "deadline"
            end_date = first.date
        observed_span = first.span
    elif ranges:
        basis = "range"
        # Prefer a range open today on multi-event pages; otherwise pick the latest end_date.
        active_ranges = [r for r in ranges if r.start <= ref_today <= r.end]
        pool = active_ranges or ranges
        best_range = max(pool, key=lambda r: (r.end, r.start))
        start_date = best_range.start
        end_date = best_range.end
        observed_span = best_range.span
    elif deadlines:
        basis = "deadline"
        best_deadline = max(deadlines, key=lambda d: d.date)
        end_date = best_deadline.date
        observed_span = best_deadline.span
    else:
        pub_spans = [(p.char_start, p.char_end) for p in pub_labeled]
        standalone = _extract_standalone_dates(
            body,
            anchor=anchor,
            date_order=date_order,
            exclude_spans=pub_spans,
        )
        if standalone:
            basis = "standalone"
            standalone_date = max(standalone, key=lambda d: d.date)

    strong_markers, weak_markers, closure_notes = _detect_closure_markers(
        body,
        today=ref_today,
        anchor=anchor,
        date_order=date_order,
    )

    closure_markers = strong_markers
    closure_hints = list(dict.fromkeys([*closed_windows, *weak_markers, *closure_notes]))

    status = classify_temporal_status(
        ref_today,
        start_date=start_date,
        end_date=end_date,
        published=pub_date,
        closed=bool(closure_markers),
        freshness_days=freshness_days,
    )

    pub_iso = (
        pub_date.isoformat()
        if pub_date is not None
        else (published_at.strip() if published_at else None)
    )
    clean_span = " ".join(observed_span.split()) if observed_span else None

    return TemporalFacts(
        date_basis=basis,
        published_at=pub_iso,
        start_date=start_date.isoformat() if start_date is not None else None,
        end_date=end_date.isoformat() if end_date is not None else None,
        observed_deadline_span=clean_span,
        observed_date=standalone_date.date.isoformat() if standalone_date else None,
        observed_date_span=" ".join(standalone_date.span.split()) if standalone_date else None,
        closure_markers=closure_markers,
        closure_hints=closure_hints,
        temporal_status=status,
    )
