"""
Article Reader v3 - Inteligentny czytnik artykułów za paywallem
- Obsługa linków archive.ph (wykrywa i pobiera bezpośrednio)
- 9 metod równocześnie
- Czyszczenie URL z parametrów UTM
- Naprawione bugi z NoneType
"""

import streamlit as st
import requests
from bs4 import BeautifulSoup, NavigableString, Tag
from urllib.parse import quote_plus, urlparse, urljoin, unquote, urlunparse, parse_qs, urlencode
import re
import time
import html
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Optional

st.set_page_config(page_title="Article Reader", page_icon="📰", layout="wide", initial_sidebar_state="collapsed")

st.markdown("""
<style>
@import url('https://fonts.googleapis.com/css2?family=Newsreader:ital,opsz,wght@0,6..72,300;0,6..72,400;0,6..72,600;1,6..72,400&family=JetBrains+Mono:wght@400&display=swap');
#MainMenu {visibility: hidden;} header {visibility: hidden;} footer {visibility: hidden;}
.main .block-container { max-width: 900px; padding-top: 2rem; }
.article-content { font-family: 'Newsreader', Georgia, serif; font-size: 1.15rem; line-height: 1.85; color: #1a1a1a; background: #fffdf9; padding: 2rem 2.5rem; border-radius: 12px; border: 1px solid #e8e4dd; margin: 0.5rem 0; }
.article-content h1 { font-size: 2.2rem; font-weight: 600; line-height: 1.25; margin: 1.5rem 0 1rem; color: #111; }
.article-content h2 { font-size: 1.6rem; font-weight: 600; margin: 1.8rem 0 0.8rem; color: #222; }
.article-content h3 { font-size: 1.3rem; font-weight: 600; margin: 1.5rem 0 0.6rem; color: #333; }
.article-content p { margin: 0 0 1.2rem; }
.article-content blockquote { border-left: 3px solid #c0392b; padding-left: 1.2rem; margin: 1.5rem 0; font-style: italic; color: #444; }
.article-content ul, .article-content ol { margin: 0.8rem 0 1.2rem 1.5rem; }
.article-content li { margin-bottom: 0.4rem; }
.article-content a { color: #2c3e50; text-decoration: underline; text-underline-offset: 3px; }
.method-status { font-family: 'JetBrains Mono', monospace; font-size: 0.8rem; padding: 0.4rem 0.8rem; border-radius: 4px; margin: 0.2rem 0; }
.method-ok { background: #eafaf1; color: #1e8449; border-left: 3px solid #27ae60; }
.method-fail { background: #fdf2f2; color: #922b21; border-left: 3px solid #e74c3c; }
.article-meta { font-family: 'JetBrains Mono', monospace; font-size: 0.75rem; color: #888; padding: 0.5rem 0; border-top: 1px solid #eee; margin-top: 2rem; }
</style>
""", unsafe_allow_html=True)


@dataclass
class ArticleResult:
    title: str
    content: str
    text_length: int
    method: str
    source_url: str
    success: bool
    error: Optional[str] = None


HEADERS_NORMAL = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9,pl;q=0.8",
    "DNT": "1", "Upgrade-Insecure-Requests": "1",
}
HEADERS_GOOGLEBOT = {"User-Agent": "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)", "Accept": "text/html"}
HEADERS_FACEBOOKBOT = {"User-Agent": "facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)", "Accept": "text/html"}
HEADERS_BINGBOT = {"User-Agent": "Mozilla/5.0 (compatible; bingbot/2.0; +http://www.bing.com/bingbot.htm)", "Accept": "text/html"}

TIMEOUT = 25
ARCHIVE_TODAY_DOMAINS = ["archive.ph", "archive.today", "archive.is", "archive.li", "archive.fo", "archive.md", "archive.vn"]
ARCHIVE_TODAY_HOSTS = {f"archive.{ext}" for ext in ["ph", "today", "is", "li", "fo", "md", "vn"]}

# Parametry UTM i tracking do usunięcia
UTM_PARAMS = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
              "fbclid", "gclid", "mc_cid", "mc_eid", "ref", "source", "srsltid"}


def clean_url(url):
    """Normalizuj URL i usuń parametry śledzące."""
    url = url.strip()
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    # Usuń UTM i tracking params
    parsed = urlparse(url)
    if parsed.query:
        params = parse_qs(parsed.query, keep_blank_values=True)
        clean_params = {k: v for k, v in params.items() if k.lower() not in UTM_PARAMS}
        clean_query = urlencode(clean_params, doseq=True)
        url = urlunparse(parsed._replace(query=clean_query))
    # Usuń trailing ?
    if url.endswith("?"):
        url = url[:-1]
    return url


def detect_archive_url(url):
    """Wykryj link do archiwum. Zwraca (is_archive, original_url, archive_url)."""
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    if host in ARCHIVE_TODAY_HOSTS:
        path = parsed.path.lstrip("/")
        match = re.match(r"\d{14}/(.+)", path)
        if match:
            original = match.group(1)
            if not original.startswith("http"):
                original = "https://" + original
            return True, original, url
        if path and not path.startswith("newest/"):
            return True, "", url
    if "archive.org" in host and "/web/" in url:
        match = re.search(r"/web/\d+(id_)?/(.+)", url)
        if match:
            original = match.group(2)
            if not original.startswith("http"):
                original = "https://" + original
            return True, original, url
    return False, "", ""


def _safe_get_class(tag):
    """Bezpiecznie pobierz klasę tagu jako string."""
    try:
        cls = tag.get("class", [])
        if cls is None:
            return ""
        if isinstance(cls, list):
            return " ".join(str(c) for c in cls)
        return str(cls)
    except Exception:
        return ""


def _safe_get_id(tag):
    """Bezpiecznie pobierz ID tagu."""
    try:
        id_ = tag.get("id", "")
        return str(id_) if id_ else ""
    except Exception:
        return ""


def extract_article_content(soup, base_url=""):
    """Wyciągnij treść artykułu z HTML."""
    if soup is None:
        return "", ""

    # Usuń niechciane tagi
    for tag_name in ["script", "style", "noscript", "iframe", "svg", "nav",
                     "header", "footer", "aside", "form", "button", "input",
                     "select", "textarea", "video", "audio", "source",
                     "picture", "canvas", "figure", "img"]:
        for tag in soup.find_all(tag_name):
            tag.decompose()

    # Usuń śmieci po klasie/id
    junk_re = re.compile(
        r"comment|social|share|related|recommend|sidebar|widget|advert|promo|"
        r"newsletter|subscribe|signup|sign-up|popup|modal|cookie|consent|"
        r"paywall|meter|piano|gate|overlay|banner|sponsor|partner|trending|"
        r"popular|more-from|also-read|read-more|read-next|outbrain|taboola|"
        r"figcaption|caption|credit|photographer|image-desc|img-desc|"
        r"photo-caption|ad-slot|ad-container|ad-wrapper|rodo|gdpr|cmp-|piano-",
        re.IGNORECASE
    )

    tags_to_remove = []
    for tag in soup.find_all(True):
        if not isinstance(tag, Tag):
            continue
        cls = _safe_get_class(tag)
        id_ = _safe_get_id(tag)
        if junk_re.search(cls) or junk_re.search(id_):
            tags_to_remove.append(tag)
    for tag in tags_to_remove:
        try:
            tag.decompose()
        except Exception:
            pass

    # Tytuł
    title = ""
    for sel in [("meta", {"property": "og:title"}), ("meta", {"name": "title"})]:
        t = soup.find(sel[0], sel[1])
        if t and isinstance(t, Tag):
            c = t.get("content")
            if c:
                title = str(c).strip()
                break
    if not title:
        h1 = soup.find("h1")
        if h1 and isinstance(h1, Tag):
            title = h1.get_text(strip=True)
        elif soup.title:
            title = soup.title.get_text(strip=True)

    # Znajdź artykuł
    article = None
    a = soup.find("article")
    if a and isinstance(a, Tag):
        article = a

    if not article:
        for sel in [
            {"class": re.compile(r"article.?body|article.?content|story.?body|post.?content|entry.?content", re.I)},
            {"itemprop": "articleBody"},
            {"role": "article"},
            {"id": re.compile(r"article|story|content", re.I)},
        ]:
            for tag_name in ["div", "section", "main"]:
                found = soup.find(tag_name, sel)
                if found and isinstance(found, Tag):
                    article = found
                    break
            if article:
                break

    if not article:
        best_div, best_c = None, 0
        for div in soup.find_all(["div", "section", "main"]):
            if not isinstance(div, Tag):
                continue
            c = len(div.find_all("p", recursive=False))
            if c > best_c:
                best_c, best_div = c, div
        if best_div and best_c >= 3:
            article = best_div

    if not article:
        article = soup.find("body")
    if not article:
        article = soup

    # Zbierz treść
    parts = []
    seen = set()

    for elem in article.descendants:
        if not isinstance(elem, Tag):
            continue
        try:
            if elem.name == "p":
                text = elem.get_text(strip=True)
                if len(text) > 20:
                    inner = _clean_inline(elem)
                    # Usuń surowe tagi HTML które mogły się przedostać
                    inner = re.sub(r'&lt;/?[a-zA-Z][^&]*&gt;', '', inner)
                    inner = inner.strip()
                    if inner:
                        parts.append(f"<p>{inner}</p>")
            elif elem.name in ("h1", "h2", "h3", "h4", "h5", "h6"):
                text = elem.get_text(strip=True)
                if text and text != title:
                    parts.append(f"<{elem.name}>{html.escape(text)}</{elem.name}>")
            elif elem.name == "blockquote":
                text = elem.get_text(strip=True)
                if text:
                    parts.append(f"<blockquote><p>{html.escape(text)}</p></blockquote>")
            elif elem.name in ("ul", "ol"):
                items = []
                for li in elem.find_all("li", recursive=False):
                    li_text = li.get_text(strip=True)
                    if li_text:
                        items.append(f"<li>{html.escape(li_text)}</li>")
                if items:
                    parts.append(f"<{elem.name}>{''.join(items)}</{elem.name}>")
        except Exception:
            continue

    # Deduplikacja
    unique = []
    for p in parts:
        try:
            norm = re.sub(r'\s+', ' ', BeautifulSoup(p, "html.parser").get_text()).strip().lower()
        except Exception:
            unique.append(p)
            continue
        if len(norm) < 30 or norm not in seen:
            if len(norm) >= 30:
                seen.add(norm)
            unique.append(p)

    return title, "\n".join(unique)


def _clean_inline(elem):
    """Zachowaj inline formatting w paragrafie."""
    parts = []
    try:
        for child in elem.children:
            if isinstance(child, NavigableString):
                parts.append(html.escape(str(child)))
            elif isinstance(child, Tag):
                if child.name in ("em", "i"):
                    parts.append(f"<em>{html.escape(child.get_text())}</em>")
                elif child.name in ("strong", "b"):
                    parts.append(f"<strong>{html.escape(child.get_text())}</strong>")
                elif child.name == "a":
                    href = child.get("href", "") or ""
                    parts.append(f'<a href="{html.escape(str(href))}">{html.escape(child.get_text())}</a>')
                elif child.name == "br":
                    parts.append("<br>")
                else:
                    parts.append(html.escape(child.get_text()))
    except Exception:
        # Fallback: po prostu wyciągnij tekst
        parts = [html.escape(elem.get_text())]
    return "".join(parts)


def text_length(h):
    if not h:
        return 0
    try:
        return len(BeautifulSoup(h, "html.parser").get_text(strip=True))
    except Exception:
        return 0


def _fetch_and_parse(url, headers, method_name):
    """Wspólny fetch + parse z obsługą błędów."""
    try:
        resp = requests.get(url, headers=headers, timeout=TIMEOUT, allow_redirects=True)
        resp.raise_for_status()

        # Upewnij się, że mamy tekst
        if not resp.text or len(resp.text) < 100:
            return ArticleResult("", "", 0, method_name, url, False, "Pusta odpowiedź")

        soup = BeautifulSoup(resp.text, "html.parser")
        title, content = extract_article_content(soup, url)
        tlen = text_length(content)
        return ArticleResult(title, content, tlen, method_name, url, tlen > 200)
    except requests.exceptions.HTTPError as e:
        code = e.response.status_code if e.response is not None else "?"
        return ArticleResult("", "", 0, method_name, url, False, f"HTTP {code}")
    except requests.exceptions.Timeout:
        return ArticleResult("", "", 0, method_name, url, False, "Timeout")
    except requests.exceptions.ConnectionError as e:
        return ArticleResult("", "", 0, method_name, url, False, "Brak połączenia")
    except Exception as e:
        return ArticleResult("", "", 0, method_name, url, False, str(e)[:100])


def method_direct(url):
    return _fetch_and_parse(url, HEADERS_NORMAL, "Bezpośredni fetch (bez JS)")

def method_googlebot(url):
    return _fetch_and_parse(url, HEADERS_GOOGLEBOT, "Googlebot User-Agent")

def method_facebookbot(url):
    return _fetch_and_parse(url, HEADERS_FACEBOOKBOT, "Facebook crawler")

def method_bingbot(url):
    return _fetch_and_parse(url, HEADERS_BINGBOT, "Bingbot User-Agent")


def method_wayback(url):
    """Pobierz z Wayback Machine."""
    try:
        api_resp = requests.get(
            f"https://archive.org/wayback/available?url={quote_plus(url)}",
            timeout=12
        )
        api_resp.raise_for_status()
        closest = api_resp.json().get("archived_snapshots", {}).get("closest", {})

        if not closest.get("available"):
            # Spróbuj też bez query string
            parsed = urlparse(url)
            base_url = urlunparse(parsed._replace(query="", fragment=""))
            if base_url != url:
                api_resp2 = requests.get(
                    f"https://archive.org/wayback/available?url={quote_plus(base_url)}",
                    timeout=12
                )
                closest = api_resp2.json().get("archived_snapshots", {}).get("closest", {})

        if not closest.get("available"):
            return ArticleResult("", "", 0, "Wayback Machine", url, False, "Brak kopii")

        aurl = re.sub(r"(web/\d+)/", r"\1id_/", closest["url"])
        resp = requests.get(aurl, headers=HEADERS_NORMAL, timeout=TIMEOUT, allow_redirects=True)
        resp.raise_for_status()

        soup = BeautifulSoup(resp.text, "html.parser")
        # Usuń toolbar Wayback
        for wb in soup.find_all(id=re.compile(r"wm-|wayback", re.I)):
            wb.decompose()

        title, content = extract_article_content(soup, aurl)
        tlen = text_length(content)
        ts = closest.get("timestamp", "")
        ds = f" ({ts[:4]}-{ts[4:6]}-{ts[6:8]})" if len(ts) >= 8 else ""
        return ArticleResult(title, content, tlen, f"Wayback Machine{ds}", closest["url"], tlen > 200)
    except Exception as e:
        return ArticleResult("", "", 0, "Wayback Machine", url, False, str(e)[:100])


def _at_headers():
    return {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "pl-PL,pl;q=0.9,en-US;q=0.8,en;q=0.7",
        "DNT": "1", "Upgrade-Insecure-Requests": "1",
        "Sec-Fetch-Dest": "document", "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "none", "Sec-Fetch-User": "?1",
    }


def method_archive_today(url):
    """Sprawdź archive.today — próbuj wiele domen z opóźnieniami."""
    headers = _at_headers()
    last_err = ""

    for i, domain in enumerate(ARCHIVE_TODAY_DOMAINS):
        try:
            if i > 0:
                time.sleep(1)  # Opóźnienie żeby nie dostać 429

            resp = requests.get(
                f"https://{domain}/newest/{url}",
                headers=headers, timeout=TIMEOUT, allow_redirects=True
            )

            if resp.status_code == 429:
                last_err = f"Rate limit ({domain})"
                continue
            if resp.status_code == 404:
                last_err = "Brak kopii"
                continue
            if resp.status_code != 200:
                last_err = f"HTTP {resp.status_code} ({domain})"
                continue

            low = resp.text[:3000].lower()
            if any(x in low for x in ("captcha", "challenge", "cf-browser", "cf-chl")):
                last_err = f"CAPTCHA ({domain})"
                continue
            if "no results" in low or "no archived" in low:
                last_err = "Brak kopii"
                continue

            soup = BeautifulSoup(resp.text, "html.parser")
            title, content = extract_article_content(soup, resp.url)
            tlen = text_length(content)
            if tlen > 200:
                return ArticleResult(title, content, tlen,
                                     f"Archive.today ({domain})", resp.url, True)
            last_err = f"Za mało treści ({domain}: {tlen} zn.)"

        except requests.exceptions.Timeout:
            last_err = f"Timeout ({domain})"
        except Exception as e:
            last_err = f"{domain}: {str(e)[:60]}"

    return ArticleResult("", "", 0, "Archive.today", url, False, last_err)


def method_archive_today_direct(archive_url):
    """Pobierz z konkretnego linku archive.ph."""
    headers = _at_headers()
    parsed = urlparse(archive_url)
    path = parsed.path + ("?" + parsed.query if parsed.query else "")
    orig_domain = parsed.netloc
    domains = [orig_domain] + [d for d in ARCHIVE_TODAY_DOMAINS if d != orig_domain]
    last_err = ""

    for i, domain in enumerate(domains):
        try:
            if i > 0:
                time.sleep(1)

            resp = requests.get(
                f"https://{domain}{path}",
                headers=headers, timeout=TIMEOUT, allow_redirects=True
            )

            if resp.status_code == 429:
                last_err = f"Rate limit ({domain})"
                continue
            if resp.status_code != 200:
                last_err = f"HTTP {resp.status_code} ({domain})"
                continue

            low = resp.text[:3000].lower()
            if any(x in low for x in ("captcha", "challenge")):
                last_err = f"CAPTCHA ({domain})"
                continue

            soup = BeautifulSoup(resp.text, "html.parser")
            title, content = extract_article_content(soup, resp.url)
            tlen = text_length(content)
            if tlen > 200:
                return ArticleResult(title, content, tlen,
                                     f"Archive.today bezpośredni ({domain})",
                                     resp.url, True)
            last_err = f"Za mało treści ({domain}: {tlen} zn.)"

        except requests.exceptions.Timeout:
            last_err = f"Timeout ({domain})"
        except Exception as e:
            last_err = f"{domain}: {str(e)[:60]}"

    return ArticleResult("", "", 0, "Archive.today (bezpośredni)",
                         archive_url, False, last_err)


def method_google_translate(url):
    """Google Translate jako proxy."""
    try:
        is_pl = urlparse(url).netloc.endswith(".pl")
        sl, tl = ("pl", "en") if is_pl else ("en", "pl")
        gt = f"https://translate.google.com/translate?sl={sl}&tl={tl}&u={quote_plus(url)}"
        resp = requests.get(gt, headers=HEADERS_NORMAL, timeout=TIMEOUT, allow_redirects=True)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")

        iframe = soup.find("iframe")
        if iframe and isinstance(iframe, Tag) and iframe.get("src"):
            iu = str(iframe["src"])
            if not iu.startswith("http"):
                iu = "https://translate.google.com" + iu
            resp2 = requests.get(iu, headers=HEADERS_NORMAL, timeout=TIMEOUT, allow_redirects=True)
            resp2.raise_for_status()
            soup = BeautifulSoup(resp2.text, "html.parser")

        title, content = extract_article_content(soup, url)
        tlen = text_length(content)
        note = " ⚠️przetłumaczony" if tlen > 200 else ""
        return ArticleResult(title, content, tlen, f"Google Translate{note}", gt, tlen > 200)
    except Exception as e:
        return ArticleResult("", "", 0, "Google Translate", url, False, str(e)[:100])


def method_removepaywall(url):
    """RemovePaywall.com — agregator archiwów."""
    try:
        rp = f"https://www.removepaywall.com/search?url={quote_plus(url)}"
        resp = requests.get(rp, headers=HEADERS_NORMAL, timeout=TIMEOUT, allow_redirects=True)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        title, content = extract_article_content(soup, resp.url)
        tlen = text_length(content)
        return ArticleResult(title, content, tlen, "RemovePaywall.com", resp.url, tlen > 200)
    except Exception as e:
        return ArticleResult("", "", 0, "RemovePaywall.com", url, False, str(e)[:100])


def method_webcache(url):
    """Google Web Cache (legacy)."""
    try:
        cu = f"https://webcache.googleusercontent.com/search?q=cache:{quote_plus(url)}"
        resp = requests.get(cu, headers=HEADERS_NORMAL, timeout=TIMEOUT, allow_redirects=True)
        if resp.status_code in (404, 403):
            return ArticleResult("", "", 0, "Google Cache", url, False, "Niedostępne")
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        title, content = extract_article_content(soup, url)
        tlen = text_length(content)
        return ArticleResult(title, content, tlen, "Google Cache", cu, tlen > 200)
    except Exception as e:
        return ArticleResult("", "", 0, "Google Cache", url, False, str(e)[:100])


# ─── Główna logika ───

STANDARD_METHODS = [
    ("📡 Bezpośredni fetch", method_direct),
    ("🤖 Googlebot", method_googlebot),
    ("📘 Facebook crawler", method_facebookbot),
    ("🔍 Bingbot", method_bingbot),
    ("🏛️ Wayback Machine", method_wayback),
    ("📦 Archive.today", method_archive_today),
    ("🌐 Google Translate", method_google_translate),
    ("🗑️ RemovePaywall", method_removepaywall),
    ("💾 Google Cache", method_webcache),
]


def fetch_article(url, progress_cb=None):
    """Pobierz artykuł wszystkimi metodami."""
    is_archive, original_url, archive_url = detect_archive_url(url)

    if is_archive:
        methods = [
            ("📦 Archive (bezpośredni)", lambda _u: method_archive_today_direct(archive_url)),
        ]
        if original_url:
            # Wyczyść oryginalny URL z UTM
            clean_orig = clean_url(original_url)
            methods += [
                (name, lambda _u, f=func, ou=clean_orig: f(ou))
                for name, func in STANDARD_METHODS
            ]
    else:
        methods = STANDARD_METHODS

    total = len(methods)
    results = []

    with ThreadPoolExecutor(max_workers=6) as ex:
        futures = {ex.submit(func, url): name for name, func in methods}
        for f in as_completed(futures):
            try:
                results.append(f.result(timeout=40))
            except Exception as e:
                results.append(ArticleResult("", "", 0, futures[f], url, False, str(e)[:100]))
            if progress_cb:
                progress_cb(total)

    results.sort(key=lambda r: (r.success, r.text_length), reverse=True)
    return results


# ─── UI ───

st.markdown("# 📰 Article Reader")
st.markdown("*Inteligentny czytnik artykułów za paywallem*")

url_input = st.text_input(
    "Wklej link do artykułu (lub link do archive.ph):",
    placeholder="https://newsweek.pl/...  lub  https://archive.ph/20260210.../https://...",
    label_visibility="collapsed",
)

col1, col2 = st.columns([1, 4])
with col1:
    go = st.button("📖 Czytaj", type="primary", use_container_width=True)

if go and url_input:
    url = clean_url(url_input)
    parsed = urlparse(url)
    if not parsed.netloc:
        st.error("❌ Nieprawidłowy URL")
        st.stop()

    # Pokaż wyczyszczony URL jeśli się zmienił
    if url != url_input.strip():
        st.caption(f"🧹 Wyczyszczono URL: usunięto parametry śledzące")

    is_archive, original_url, archive_url = detect_archive_url(url)
    if is_archive:
        st.markdown("🔗 **Wykryto link do archiwum** — pobieram treść bezpośrednio")
        if original_url:
            st.markdown(f"Oryginalny artykuł: `{urlparse(original_url).netloc}`")
    else:
        st.markdown(f"**Źródło:** `{parsed.netloc}`")

    pbar = st.progress(0)
    done = [0]

    def on_prog(total):
        done[0] += 1
        pbar.progress(min(done[0] / max(total, 1), 1.0))

    with st.spinner("🔍 Szukam pełnej treści..."):
        results = fetch_article(url, on_prog)
    pbar.empty()

    # Statusy metod
    with st.expander("📊 Status metod", expanded=False):
        for r in sorted(results, key=lambda x: x.method):
            if r.success:
                full = "✅ PEŁNY" if r.text_length > 800 else "⚠️ FRAGMENT"
                st.markdown(
                    f'<div class="method-status method-ok">'
                    f'{r.method}: {full} — {r.text_length:,} zn.</div>',
                    unsafe_allow_html=True,
                )
            else:
                st.markdown(
                    f'<div class="method-status method-fail">'
                    f'{r.method}: ❌ {r.error or "brak"}</div>',
                    unsafe_allow_html=True,
                )

    ok = [r for r in results if r.success]

    if not ok:
        st.error("😔 Nie udało się pobrać treści żadną metodą.")
        target = original_url or url
        enc = quote_plus(target)
        st.markdown(f"""
**Możliwe przyczyny:**
- Twardy paywall (treść nie istnieje w HTML bez logowania)
- Archive.today wymaga CAPTCHA od serwerów cloud
- Strona nie jest zarchiwizowana w Wayback Machine

**Spróbuj ręcznie:**
- [Archive.today](https://archive.ph/newest/{target}) — otwórz w przeglądarce, rozwiąż CAPTCHA, wklej link snapshotu tutaj
- [Wayback Machine](https://web.archive.org/web/{target})
- [RemovePaywall.com](https://www.removepaywall.com/search?url={enc})
- [SMRY.ai](https://smry.ai/{target})

💡 **Tip:** Otwórz link archive.ph w przeglądarce → rozwiąż CAPTCHA → skopiuj URL snapshotu → wklej tutaj.
        """)
        st.stop()

    # Wybór najlepszego wyniku
    best = ok[0]
    direct_kw = ("Bezpośredni", "Googlebot", "Facebook", "Bingbot")
    archive_kw = ("Wayback", "Archive", "Translate", "RemovePaywall", "Cache")
    direct_r = [r for r in ok if any(k in r.method for k in direct_kw)]
    archive_r = [r for r in ok if any(k in r.method for k in archive_kw)]
    pw = False

    if direct_r and archive_r:
        bd = max(direct_r, key=lambda r: r.text_length)
        ba = max(archive_r, key=lambda r: r.text_length)
        if ba.text_length > bd.text_length * 1.5 and ba.text_length > 800:
            best = ba
            pw = True

    if pw:
        st.info(f"ℹ️ Wykryto paywall — wybieram: **{best.method}**")

    q = "🟢 Pełny artykuł" if best.text_length > 800 else "🟡 Możliwy fragment"
    st.markdown(f"**{q}** · {best.text_length:,} znaków · źródło: **{best.method}**")
    if best.source_url != url:
        st.markdown(f"🔗 [Otwórz źródło]({best.source_url})")
    st.divider()

    ah = ""
    if best.title:
        ah += f"<h1>{html.escape(best.title)}</h1>\n"
    ah += best.content
    st.markdown(f'<div class="article-content">{ah}</div>', unsafe_allow_html=True)
    st.markdown(
        f'<div class="article-meta">Źródło: {best.method} · '
        f'{best.text_length:,} zn. · {url}</div>',
        unsafe_allow_html=True,
    )

    if len(ok) > 1:
        st.divider()
        with st.expander("🔄 Inne wersje"):
            for r in ok:
                if r is best:
                    continue
                m = "✅" if r.text_length > 800 else "⚠️"
                if st.button(f"{m} {r.method} — {r.text_length:,} zn.",
                             key=f"a_{r.method}"):
                    xh = ""
                    if r.title:
                        xh += f"<h1>{html.escape(r.title)}</h1>\n"
                    xh += r.content
                    st.markdown(
                        f'<div class="article-content">{xh}</div>',
                        unsafe_allow_html=True,
                    )

elif not url_input:
    st.markdown("""
---

**Jak to działa?** Wklej link do artykułu **lub bezpośrednio link do archive.ph**.

**9 metod równocześnie:** bezpośredni fetch, Googlebot, Facebook crawler, Bingbot,
Wayback Machine, Archive.today (7 domen), Google Translate, RemovePaywall.com, Google Cache.

**Automatyczne czyszczenie URL:** parametry śledzące (utm_source, fbclid itp.) są usuwane,
co zwiększa szansę znalezienia kopii w archiwach.

**Obsługa linków do archiwów:** Wklej `archive.ph/20260210.../https://...`
— aplikacja wykryje go i pobierze treść + spróbuje oryginał.

💡 **Tip:** Jeśli archive.ph wymaga CAPTCHA — otwórz link w przeglądarce,
skopiuj URL snapshotu i wklej go tutaj.

---
**Instalacja:** `pip install streamlit requests beautifulsoup4` → `streamlit run app.py`
    """)
