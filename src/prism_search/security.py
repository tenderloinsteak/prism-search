"""SSRF guard, URL credential scrubbing, binary MIME filter, and wall/SPA classifier."""

from __future__ import annotations

import ipaddress
import re
import socket
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from prism_search.contracts import ErrorCode, PrismError

MAX_REDIRECTS = 5
MAX_RESPONSE_BYTES = 2 * 1024 * 1024

_ALLOWED_SCHEMES = frozenset({"http", "https"})

_SENSITIVE_QUERY_PARAMS = frozenset(
    {
        "api_key",
        "apikey",
        "api-key",
        "token",
        "access_token",
        "auth",
        "password",
        "passwd",
        "secret",
        "key",
        # OAuth / OIDC
        "client_secret",
        "refresh_token",
        "id_token",
        "oauth_token",
        "auth_token",
        "private_token",
        "jwt",
        # Signed-URL credentials (AWS SigV4, Google Cloud, Azure SAS, generic)
        "x-amz-signature",
        "x-amz-credential",
        "x-amz-security-token",
        "x-goog-signature",
        "x-goog-credential",
        "awsaccesskeyid",
        "signature",
        "sig",
        "access_key",
        "secret_key",
        # Session identifiers carried in URLs (a bare ``session`` is kept: it is often a page id)
        "sessionid",
        "session_id",
        "jsessionid",
        "phpsessid",
    }
)

# Tokens that live in the URL path rather than the query string.
_PATH_SECRET_RULES = (
    (re.compile(r"^hooks\.slack\.com$", re.I), re.compile(r"^(/services/).+$")),
    (re.compile(r"^api\.telegram\.org$", re.I), re.compile(r"^(/(?:file/)?bot)[^/]+")),
    (
        re.compile(r"^(?:www\.|ptb\.|canary\.)?discord(?:app)?\.com$", re.I),
        re.compile(r"^(/api/(?:v\d+/)?webhooks/\d+/)[^/?#]+"),
    ),
)
_JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")
_PATH_PARAM_SESSION_RE = re.compile(r";(?:jsessionid|phpsessid|sessionid)=[^/?#;]*", re.I)
_REDACTED = "REDACTED"

_BLOCKED_HOSTNAMES = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "ip6-localhost",
        "ip6-loopback",
        "metadata.google.internal",
        "metadata.goog",
        "metadata",
    }
)

_BLOCKED_IPV4_NETWORKS = (
    ipaddress.IPv4Network("0.0.0.0/8"),  # Unspecified / "this network"
    ipaddress.IPv4Network("10.0.0.0/8"),  # RFC1918 private
    ipaddress.IPv4Network("100.64.0.0/10"),  # CGNAT (RFC6598)
    ipaddress.IPv4Network("127.0.0.0/8"),  # Loopback
    ipaddress.IPv4Network("169.254.0.0/16"),  # Link-local / cloud metadata
    ipaddress.IPv4Network("172.16.0.0/12"),  # RFC1918 private
    ipaddress.IPv4Network("192.168.0.0/16"),  # RFC1918 private
    ipaddress.IPv4Network("224.0.0.0/4"),  # Multicast
    ipaddress.IPv4Network("240.0.0.0/4"),  # Reserved + broadcast
)

_BLOCKED_IPV6_NETWORKS = (
    ipaddress.IPv6Network("::/128"),  # Unspecified
    ipaddress.IPv6Network("::1/128"),  # Loopback
    ipaddress.IPv6Network("fc00::/7"),  # Unique Local Address (ULA)
    ipaddress.IPv6Network("fe80::/10"),  # Link-local
    ipaddress.IPv6Network("fec0::/10"),  # Deprecated site-local
    ipaddress.IPv6Network("ff00::/8"),  # Multicast
)

_NAT64_WELL_KNOWN = ipaddress.IPv6Network("64:ff9b::/96")

_BINARY_EXACT_MIMES = frozenset(
    {
        "application/octet-stream",
        "application/zip",
        "application/x-zip-compressed",
        "application/gzip",
        "application/x-gzip",
        "application/x-tar",
        "application/x-7z-compressed",
        "application/x-rar-compressed",
        "application/vnd.rar",
        "application/x-bzip2",
        "application/wasm",
        "application/msword",
        "application/vnd.ms-excel",
        "application/vnd.ms-powerpoint",
        "application/x-shockwave-flash",
        "application/x-executable",
        "application/x-mach-binary",
        "application/x-dosexec",
        "application/java-archive",
        "application/epub+zip",
    }
)

_BINARY_MIME_PREFIXES = (
    "image/",
    "audio/",
    "video/",
    "font/",
    "binary/",
    "application/vnd.openxmlformats-officedocument.",
    "application/vnd.oasis.opendocument.",
)

# Cloudflare / anti-bot / login-wall markers
_WALL_TITLE_PATTERNS = (
    re.compile(r"just a moment", re.IGNORECASE),
    re.compile(r"attention required!?\s*\|\s*cloudflare", re.IGNORECASE),
    re.compile(r"access denied\s*\|", re.IGNORECASE),
    re.compile(r"checking your browser", re.IGNORECASE),
    re.compile(r"ddos-guard", re.IGNORECASE),
    re.compile(r"verify you are human", re.IGNORECASE),
    re.compile(r"human verification", re.IGNORECASE),
    re.compile(r"are you a robot", re.IGNORECASE),
    re.compile(r"robot or human", re.IGNORECASE),
    re.compile(r"pardon our interruption", re.IGNORECASE),
    re.compile(r"security check", re.IGNORECASE),
    re.compile(r"^client challenge$", re.IGNORECASE),
    re.compile(r"access to this page has been denied", re.IGNORECASE),
)

_LOGIN_TITLE_RE = re.compile(
    r"^(?:sign\s*in|log\s*in|login|member\s+login|로그인|회원\s*로그인)(?:\s*[-|:·].*)?$",
    re.IGNORECASE,
)

_WALL_HTML_MARKERS = (
    "cf-browser-verification",
    "cf_chl_opt",
    "/cdn-cgi/challenge-platform",
    "challenge-running",
    'id="challenge-form"',
    "id='challenge-form'",
    "cf-turnstile",
    "captcha-delivery",
    "px-captcha",
    "datadome",
)

_WALL_TEXT_PHRASES = (
    "checking if the site connection is secure",
    "verify you are human",
    "complete the security check",
    "please verify you are a human",
    "enable javascript and cookies to continue",
    "please stand by, while we are checking your browser",
    "sign in to continue",
    "log in to continue",
    "sign in to view",
    "please log in to view",
    "please sign in to continue",
    "로그인 후 이용",
    "로그인이 필요합니다",
    "로그인 후 확인",
    "회원만 열람",
    "회원 전용 페이지",
)

# Tag scans use ``[^<>]{0,N}`` so each attempt stops at the next tag boundary. Unbounded
# ``[^>]*`` makes floods such as ``"<div " * n`` quadratic or cubic on a 2 MiB page.
_TAG_ATTRS = r"[^<>]{0,2048}"

_PASSWORD_INPUT_RE = re.compile(
    rf"""<input\b{_TAG_ATTRS}?\btype\s*=\s*["']?password["']?""",
    re.IGNORECASE,
)

_LOGIN_HINT_RE = re.compile(
    r"(?:\bsign\s*in\b|\blog\s*in\b|\blogin\b|\bpassword\b|로그인|비밀번호)",
    re.IGNORECASE,
)

# Empty SPA shell & JS-required patterns
_EMPTY_DIV_RE = re.compile(rf"<div\b({_TAG_ATTRS})>\s*</div>", re.IGNORECASE)
_SPA_ROOT_ID_RE = re.compile(
    r"""\bid\s*=\s*["'](?:root|__next|app|__nuxt|svelte|gatsby-focus-wrapper|ember-application)["']""",
    re.IGNORECASE,
)

_ANY_SPA_ROOT_RE = re.compile(
    rf"""(?:<div\b{_TAG_ATTRS}?\bid\s*=\s*["'](?:root|__next|app|__nuxt)["']|\bdata-reactroot\b|\bng-app\b)""",
    re.IGNORECASE,
)
_EXEC_SCRIPT_RE = re.compile(
    rf"<script(?!{_TAG_ATTRS}\btype\s*=\s*['\"]?application/(?:ld\+json|json)\b){_TAG_ATTRS}>",
    re.IGNORECASE,
)

_JS_REQUIRED_PHRASES = (
    "enable javascript",
    "javascript is required",
    "javascript is disabled",
    "requires javascript",
    "turn on javascript",
    "need javascript",
    "자바스크립트를 활성화",
    "자바스크립트가 필요",
    "javascriptを有効",
)

_NOSCRIPT_OPEN_RE = re.compile(rf"<noscript\b{_TAG_ATTRS}>", re.IGNORECASE)
_NOSCRIPT_CLOSE_RE = re.compile(r"</noscript>", re.IGNORECASE)
_NUMERIC_HOST_PART_RE = re.compile(r"^(?:0x[0-9a-f]+|0[0-7]+|\d+)$", re.IGNORECASE)


def scrub_url_credentials(url: str) -> str:
    """Strip userinfo and sensitive parameters, or drop a URL we cannot parse."""
    if not url:
        return url
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""

    netloc = parts.netloc
    netloc_changed = False
    if "@" in netloc:
        netloc = netloc.rsplit("@", 1)[-1]
        netloc_changed = True

    def scrub_parameters(value: str) -> str:
        pairs = parse_qsl(value, keep_blank_values=True)
        kept = [(k, v) for k, v in pairs if k.lower() not in _SENSITIVE_QUERY_PARAMS]
        return urlencode(kept, doseq=True) if len(kept) != len(pairs) else value

    query = scrub_parameters(parts.query)
    fragment = scrub_parameters(parts.fragment) if "=" in parts.fragment else parts.fragment
    path = _scrub_path(parts.hostname or "", parts.path)
    if (
        not netloc_changed
        and query == parts.query
        and fragment == parts.fragment
        and path == parts.path
    ):
        return url

    return urlunsplit((parts.scheme, netloc, path, query, fragment))


def _scrub_path(host: str, path: str) -> str:
    """Redact webhook and bot tokens, JWTs and session ids carried in a URL path."""
    if not path:
        return path
    for host_re, path_re in _PATH_SECRET_RULES:
        if host_re.match(host):
            path = path_re.sub(lambda m: m.group(1) + _REDACTED, path, count=1)
    path = _JWT_RE.sub(_REDACTED, path)
    return _PATH_PARAM_SESSION_RE.sub("", path)


def _is_blocked_ipv4(ip: ipaddress.IPv4Address) -> bool:
    if (
        ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_unspecified
        or ip.is_reserved
    ):
        return True
    return any(ip in net for net in _BLOCKED_IPV4_NETWORKS)


def _is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv4Address):
        return _is_blocked_ipv4(ip)

    # Unwrap IPv4-mapped IPv6 (e.g. ::ffff:127.0.0.1, ::ffff:169.254.169.254)
    if ip.ipv4_mapped is not None:
        return _is_blocked_ipv4(ip.ipv4_mapped)

    # Unwrap 6to4 / Teredo / NAT64 embedded IPv4 addresses
    if ip.sixtofour is not None and _is_blocked_ipv4(ip.sixtofour):
        return True
    if ip.teredo is not None and any(_is_blocked_ipv4(addr) for addr in ip.teredo):
        return True
    if ip in _NAT64_WELL_KNOWN:
        embedded_v4 = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        return _is_blocked_ipv4(embedded_v4)

    if (
        ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_unspecified
        or ip.is_reserved
    ):
        return True
    return any(ip in net for net in _BLOCKED_IPV6_NETWORKS)


def _parse_ip_literal(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Parse standard IPv4/IPv6 literals as well as obfuscated numeric IPv4 shorthands."""
    clean = host.split("%", 1)[0]
    try:
        return ipaddress.ip_address(clean)
    except ValueError:
        pass

    # Detect obfuscated numeric IPv4 forms (e.g., 2130706433, 0x7f000001, 127.1, 0177.0.0.1)
    parts = clean.split(".")
    if 1 <= len(parts) <= 4 and all(_NUMERIC_HOST_PART_RE.match(p) for p in parts):
        try:
            packed = socket.inet_aton(clean)
            return ipaddress.IPv4Address(packed)
        except OSError:
            return None
    return None


def public_destination(url: str, *, resolve_dns: bool = True) -> tuple[str, str | None]:
    """Validate every DNS answer and select a public address for the actual connection."""
    if not isinstance(url, str):
        raise PrismError(ErrorCode.BAD_INPUT, "URL must be a string.")
    stripped = url.strip()
    if not stripped or any(ch in stripped for ch in ("\r", "\n", "\x00", "\t")):
        raise PrismError(ErrorCode.BAD_INPUT, "Malformed or empty URL.")

    try:
        parts = urlsplit(stripped)
    except ValueError as exc:
        raise PrismError(ErrorCode.BAD_INPUT, "Malformed URL.") from exc

    scheme = parts.scheme.lower()
    if not scheme:
        raise PrismError(ErrorCode.BAD_INPUT, "URL is missing scheme.")
    if scheme not in _ALLOWED_SCHEMES:
        raise PrismError(
            ErrorCode.SSRF_BLOCKED,
            f"Blocked non-HTTP(S) scheme '{scheme}' in URL.",
            hint="Only http:// and https:// URLs are permitted.",
        )

    # Validate port syntax if present
    try:
        port = parts.port
    except ValueError as exc:
        raise PrismError(ErrorCode.BAD_INPUT, "Invalid port in URL.") from exc

    host = parts.hostname
    if not host:
        raise PrismError(ErrorCode.BAD_INPUT, "URL is missing hostname.")

    host_norm = host.rstrip(".").lower()
    if not host_norm or " " in host_norm:
        raise PrismError(ErrorCode.BAD_INPUT, f"Malformed hostname in URL: {host!r}")

    if host_norm in _BLOCKED_HOSTNAMES or host_norm.endswith(".localhost"):
        raise PrismError(
            ErrorCode.SSRF_BLOCKED,
            f"Blocked local or metadata hostname: {host_norm}",
            hint="Private, loopback, and cloud metadata hosts cannot be fetched.",
        )

    ip_literal = _parse_ip_literal(host_norm)
    if ip_literal is not None:
        if _is_blocked_ip(ip_literal):
            raise PrismError(
                ErrorCode.SSRF_BLOCKED,
                f"Blocked non-public IP address: {ip_literal}",
                hint="Loopback, RFC1918, link-local, CGNAT, ULA, and reserved IPs are blocked.",
            )
        return stripped, str(ip_literal)

    if resolve_dns:
        lookup_port = port or (443 if scheme == "https" else 80)
        try:
            infos = socket.getaddrinfo(host_norm, lookup_port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise PrismError(
                ErrorCode.UPSTREAM_BROKEN,
                f"DNS resolution failed for host '{host_norm}': {exc}",
            ) from exc

        if not infos:
            raise PrismError(
                ErrorCode.UPSTREAM_BROKEN,
                f"DNS returned no addresses for host '{host_norm}'.",
            )

        addresses = []
        for info in infos:
            sockaddr = info[4]
            raw_ip = str(sockaddr[0]).split("%", 1)[0]
            try:
                resolved_ip = ipaddress.ip_address(raw_ip)
            except ValueError as exc:
                raise PrismError(
                    ErrorCode.SSRF_BLOCKED,
                    f"Unparseable resolved IP '{raw_ip}' for host '{host_norm}'.",
                ) from exc
            if _is_blocked_ip(resolved_ip):
                raise PrismError(
                    ErrorCode.SSRF_BLOCKED,
                    f"Host '{host_norm}' resolved to blocked non-public IP {resolved_ip}.",
                    hint="DNS rebinding or private network targets are blocked by SSRF guard.",
                )
            addresses.append(resolved_ip)
        return stripped, str(min(addresses, key=lambda ip: ip.version))

    return stripped, None


def validate_public_url(url: str, *, resolve_dns: bool = True) -> str:
    """Validate that a URL uses http/https and resolves only to public routable IPs."""
    return public_destination(url, resolve_dns=resolve_dns)[0]


def is_pdf_content_type(content_type: str | None) -> bool:
    """Return True when HTTP Content-Type indicates a PDF document."""
    if not content_type:
        return False
    mime = content_type.split(";", 1)[0].strip().lower()
    return mime in {"application/pdf", "application/x-pdf"}


def is_binary_content_type(content_type: str | None) -> bool:
    """Return True when HTTP Content-Type indicates a non-textual binary payload."""
    if not content_type:
        return False
    mime = content_type.split(";", 1)[0].strip().lower()
    if not mime:
        return False
    if mime in _BINARY_EXACT_MIMES:
        return True
    return mime.startswith(_BINARY_MIME_PREFIXES)


def _noscript_bodies(html: str):
    """Yield ``<noscript>`` bodies in one linear pass (non-overlapping, like a lazy regex)."""
    pos = 0
    while (opening := _NOSCRIPT_OPEN_RE.search(html, pos)) is not None:
        closing = _NOSCRIPT_CLOSE_RE.search(html, opening.end())
        if closing is None:
            return
        yield html[opening.end() : closing.start()]
        pos = closing.end()


def classify_wall_or_spa(html: str, text: str, title: str = "") -> ErrorCode | None:
    """Classify Cloudflare/captcha/login walls (LOGIN_WALL) or empty JS SPA shells (JS_REQUIRED)."""
    html_str = html or ""
    html_l = html_str.lower()
    text_clean = (text or "").strip()
    text_l = text_clean.lower()
    title_clean = (title or "").strip()
    text_len = len(text_clean)

    # 1. Check Cloudflare / anti-bot / login walls first (walls often also contain <noscript>)
    if text_len < 1200:
        if title_clean and any(pat.search(title_clean) for pat in _WALL_TITLE_PATTERNS):
            return ErrorCode.LOGIN_WALL

        if any(marker in html_l for marker in _WALL_HTML_MARKERS):
            return ErrorCode.LOGIN_WALL

        if text_len < 800 and (
            "g-recaptcha" in html_l or "h-captcha" in html_l or "recaptcha/api.js" in html_l
        ):
            return ErrorCode.LOGIN_WALL

    if text_len < 600:
        if title_clean.casefold() == "javascript is disabled" and "javascript" in text_l:
            return ErrorCode.JS_REQUIRED
        if text_len < 80 and title_clean.casefold() == "redirecting":
            return ErrorCode.JS_REQUIRED
        if title_clean and _LOGIN_TITLE_RE.match(title_clean):
            return ErrorCode.LOGIN_WALL

        if any(phrase in text_l for phrase in _WALL_TEXT_PHRASES):
            return ErrorCode.LOGIN_WALL

        if (
            text_len < 400
            and _PASSWORD_INPUT_RE.search(html_str)
            and (_LOGIN_HINT_RE.search(text_clean) or _LOGIN_HINT_RE.search(title_clean))
        ):
            return ErrorCode.LOGIN_WALL

    # 2. Check empty JS SPA shells (< 120 chars of extracted text)
    if text_len < 120:
        if any(_SPA_ROOT_ID_RE.search(m.group(1)) for m in _EMPTY_DIV_RE.finditer(html_str)):
            return ErrorCode.JS_REQUIRED

        if any(phrase in text_l for phrase in _JS_REQUIRED_PHRASES):
            return ErrorCode.JS_REQUIRED

        for ns_body in _noscript_bodies(html_str):
            ns_body = ns_body.lower()
            if any(phrase in ns_body for phrase in _JS_REQUIRED_PHRASES) or (
                "javascript" in ns_body or "자바스크립트" in ns_body
            ):
                return ErrorCode.JS_REQUIRED

        if text_len < 40 and "<script" in html_l and _ANY_SPA_ROOT_RE.search(html_str):
            return ErrorCode.JS_REQUIRED

    if (
        len(html_str) >= 2048
        and text_len < 80
        and (text_len / len(html_str)) < 0.015
        and _EXEC_SCRIPT_RE.search(html_str)
    ):
        return ErrorCode.JS_REQUIRED

    if "<script" in html_l and (
        (len(html_str) >= 100_000 and text_len < 200)
        or (len(html_str) >= 400_000 and text_len < 600)
    ):
        return ErrorCode.JS_REQUIRED

    return None
