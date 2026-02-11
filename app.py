"""
Article Reader - Inteligentny czytnik artykułów za paywallem
Streamlit app - działa lokalnie, na Streamlit Cloud lub dowolnym serwerze.

Metody (sprawdzone luty 2026):
1. Wayback Machine (archive.org) - API + bezpośredni dostęp do zarchiwizowanej strony
2. Archive.today (archive.ph) - sprawdzenie czy istnieje zarchiwizowana kopia
3. Google Translate proxy - omija soft-paywalle
4. Bezpośredni fetch z User-Agent crawlerów (Googlebot/Bingbot)
5. Fetch bez JavaScript (soft paywalle oparte na JS)
6. Google webcache (via webcache.googleusercontent.com - ograniczone ale warto spróbować)
"""

import streamlit as st
import requests
from bs4 import BeautifulSoup
from urllib.parse import quote_plus, urlparse, urljoin
import re
import time
import html
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Optional
import json

# ─── Konfiguracja strony ───
st.set_page_config(
    page_title="Article Reader",
    page_icon="📰",
    layout="wide",
    initial_sidebar_state="collapsed",
)

# ─── Style CSS ───
st.markdown("""
<style>
@import url('https://fonts.googleapis.com/css2?family=Newsreader:ital,opsz,wght@0,6..72,300;0,6..72,400;0,6..72,600;1,6..72,400&family=JetBrains+Mono:wght@400&display=swap');

/* Ukryj domyślne elementy Streamlit */
#MainMenu {visibility: hidden;}
header {visibility: hidden;}
footer {visibility: hidden;}

.main .block-container {
    max-width: 900px;
    padding-top: 2rem;
}

/* Artykuł */
.article-content {
    font-family: 'Newsreader', Georgia, serif;
    font-size: 1.15rem;
    line-height: 1.85;
    color: #1a1a1a;
    padding: 0 0.5rem;
}
.article-content h1 {
    font-size: 2.2rem;
    font-weight: 600;
    line-height: 1.25;
    margin: 1.5rem 0 1rem;
    color: #111;
}
.article-content h2 {
    font-size: 1.6rem;
    font-weight: 600;
    line-height: 1.3;
    margin: 1.8rem 0 0.8rem;
    color: #222;
}
.article-content h3 {
    font-size: 1.3rem;
    font-weight: 600;
    margin: 1.5rem 0 0.6rem;
    color: #333;
}
.article-content p {
    margin: 0 0 1.2rem;
}
.article-content blockquote {
    border-left: 3px solid #c0392b;
    padding-left: 1.2rem;
    margin: 1.5rem 0;
    font-style: italic;
    color: #444;
}
.article-content ul, .article-content ol {
    margin: 0.8rem 0 1.2rem 1.5rem;
}
.article-content li {
    margin-bottom: 0.4rem;
}
.article-content a {
    color: #2c3e50;
    text-decoration: underline;
    text-decoration-color: #bdc3c7;
    text-underline-offset: 3px;
}
.article-content a:hover {
    text-decoration-color: #c0392b;
}

/* Status boxy */
.method-status {
    font-family: 'JetBrains Mono', monospace;
    font-size: 0.8rem;
    padding: 0.4rem 0.8rem;
    border-radius: 4px;
    margin: 0.2rem 0;
}
.method-ok {
    background: #eafaf1;
    color: #1e8449;
    border-left: 3px solid #27ae60;
}
.method-fail {
    background: #fdf2f2;
    color: #922b21;
    border-left: 3px solid #e74c3c;
}
.method-try {
    background: #fef9e7;
    color: #7d6608;
    border-left: 3px solid #f1c40f;
}

/* Meta info */
.article-meta {
    font-family: 'JetBrains Mono', monospace;
    font-size: 0.75rem;
    color: #888;
    padding: 0.5rem 0;
    border-top: 1px solid #eee;
    margin-top: 2rem;
}
</style>
""", unsafe_allow_html=True)


# ─── Klasy i helpery ───

@dataclass
class ArticleResult:
    title: str
    content: str  # czysty HTML artykułu
    text_length: int  # długość czystego tekstu
    method: str
    source_url: str
    success: bool
    error: Optional[str] = None


HEADERS_NORMAL = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9,pl;q=0.8",
    "Accept-Encoding": "gzip, deflate",
    "DNT": "1",
    "Connection": "keep-alive",
    "Upgrade-Insecure-Requests": "1",
}

HEADERS_GOOGLEBOT = {
    "User-Agent": "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.5",
    "Accept-Encoding": "gzip, deflate",
}

HEADERS_FACEBOOKBOT = {
    "User-Agent": "facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

SESSION = requests.Session()
SESSION.headers.update(HEADERS_NORMAL)
TIMEOUT = 20


def clean_url(url: str) -> str:
    """Normalizuj URL."""
    url = url.strip()
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    return url


def extract_article_content(soup: BeautifulSoup, base_url: str = "") -> tuple[str, str]:
    """
    Wyciągnij treść artykułu z HTML. Zwraca (title, clean_html).
    Inteligentnie wyszukuje treść artykułu, pomijając nawigację, reklamy, komentarze, opisy obrazków.
    """
    # Usuń elementy, których na pewno nie chcemy
    for tag in soup.find_all([
        "script", "style", "noscript", "iframe", "svg", "nav", "header",
        "footer", "aside", "form", "button", "input", "select", "textarea",
        "video", "audio", "source", "picture", "canvas",
    ]):
        tag.decompose()

    # Usuń elementy po klasie/id - typowe śmieci
    junk_patterns = [
        r"comment", r"social", r"share", r"related", r"recommend",
        r"sidebar", r"widget", r"advert", r"promo", r"newsletter",
        r"subscribe", r"signup", r"sign-up", r"popup", r"modal",
        r"cookie", r"consent", r"paywall", r"meter", r"piano",
        r"gate", r"overlay", r"banner", r"sponsor", r"partner",
        r"trending", r"popular", r"more-from", r"also-read",
        r"read-more", r"read-next", r"outbrain", r"taboola",
        r"figcaption", r"caption", r"credit", r"photographer",
        r"image-desc", r"img-desc", r"photo-caption",
    ]
    junk_re = re.compile("|".join(junk_patterns), re.IGNORECASE)

    for tag in soup.find_all(True):
        cls = " ".join(tag.get("class", []))
        id_ = tag.get("id", "")
        if junk_re.search(cls) or junk_re.search(id_):
            tag.decompose()

    # Usuń obrazki i ich opisy (figcaption, caption itp.)
    for fig in soup.find_all("figure"):
        fig.decompose()
    for img in soup.find_all("img"):
        img.decompose()

    # Tytuł
    title = ""
    for selector in [
        ("meta", {"property": "og:title"}),
        ("meta", {"name": "title"}),
    ]:
        tag = soup.find(selector[0], selector[1])
        if tag and tag.get("content"):
            title = tag["content"].strip()
            break

    if not title:
        h1 = soup.find("h1")
        if h1:
            title = h1.get_text(strip=True)
        elif soup.title:
            title = soup.title.get_text(strip=True)

    # Znajdź artykuł - heurystyka
    article = None
    # 1. Szukaj <article>
    article_tag = soup.find("article")
    if article_tag:
        article = article_tag

    # 2. Szukaj po typowych klasach/atrybutach
    if not article:
        for selector in [
            {"class": re.compile(r"article.?body|article.?content|story.?body|story.?content|post.?body|post.?content|entry.?content", re.I)},
            {"itemprop": "articleBody"},
            {"role": "article"},
            {"class": re.compile(r"^content$|^main-content$|^article$", re.I)},
            {"id": re.compile(r"article|story|content|main", re.I)},
        ]:
            found = soup.find("div", selector) or soup.find("section", selector) or soup.find("main", selector)
            if found:
                article = found
                break

    # 3. Heurystyka - znajdź div z największą ilością <p>
    if not article:
        best_div = None
        best_p_count = 0
        for div in soup.find_all(["div", "section", "main"]):
            p_count = len(div.find_all("p", recursive=False))
            if p_count > best_p_count:
                best_p_count = p_count
                best_div = div
        if best_div and best_p_count >= 3:
            article = best_div

    # 4. Fallback - body
    if not article:
        article = soup.find("body") or soup

    # Zbuduj czysty HTML z zachowaniem struktury
    allowed_tags = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "ul", "ol", "li", "a", "em", "strong", "b", "i", "br", "pre", "code"}
    output_parts = []

    for elem in article.descendants:
        if elem.name == "p":
            text = elem.get_text(strip=True)
            if len(text) > 20:  # Ignoruj bardzo krótkie paragrafy (prawdopodobnie śmieci)
                # Zachowaj inline formatting
                inner = _clean_inline(elem)
                if inner.strip():
                    output_parts.append(f"<p>{inner}</p>")
        elif elem.name in ("h1", "h2", "h3", "h4", "h5", "h6"):
            text = elem.get_text(strip=True)
            if text and text != title:  # Nie duplikuj tytułu
                output_parts.append(f"<{elem.name}>{html.escape(text)}</{elem.name}>")
        elif elem.name == "blockquote":
            text = elem.get_text(strip=True)
            if text:
                output_parts.append(f"<blockquote><p>{html.escape(text)}</p></blockquote>")
        elif elem.name in ("ul", "ol"):
            items = []
            for li in elem.find_all("li", recursive=False):
                li_text = li.get_text(strip=True)
                if li_text:
                    items.append(f"<li>{html.escape(li_text)}</li>")
            if items:
                tag = elem.name
                output_parts.append(f"<{tag}>{''.join(items)}</{tag}>")

    # Deduplikacja - usuń powtórzenia (archiwizery czasem duplikują treść)
    seen = set()
    unique_parts = []
    for part in output_parts:
        # Normalizuj do porównania
        norm = re.sub(r'\s+', ' ', BeautifulSoup(part, "html.parser").get_text()).strip().lower()
        if len(norm) < 30:
            unique_parts.append(part)
            continue
        if norm not in seen:
            seen.add(norm)
            unique_parts.append(part)

    content_html = "\n".join(unique_parts)
    return title, content_html


def _clean_inline(elem) -> str:
    """Zachowaj inline formatting (<em>, <strong>, <a>) w paragrafie."""
    parts = []
    for child in elem.children:
        if isinstance(child, str):
            parts.append(html.escape(child))
        elif child.name in ("em", "i"):
            parts.append(f"<em>{html.escape(child.get_text())}</em>")
        elif child.name in ("strong", "b"):
            parts.append(f"<strong>{html.escape(child.get_text())}</strong>")
        elif child.name == "a":
            href = child.get("href", "")
            text = child.get_text()
            parts.append(f"<a href=\"{html.escape(href)}\">{html.escape(text)}</a>")
        elif child.name == "br":
            parts.append("<br>")
        elif child.name:
            parts.append(html.escape(child.get_text()))
        else:
            parts.append(html.escape(str(child)))
    return "".join(parts)


def text_length(html_content: str) -> int:
    """Zwróć długość czystego tekstu z HTML."""
    if not html_content:
        return 0
    soup = BeautifulSoup(html_content, "html.parser")
    return len(soup.get_text(strip=True))


def is_likely_full_article(text_len: int) -> bool:
    """Czy tekst jest prawdopodobnie pełnym artykułem (nie tylko lead/fragment)?"""
    return text_len > 800


# ─── Metody pobierania ───

def method_direct_fetch(url: str) -> ArticleResult:
    """Bezpośredni fetch z nagłówkami przeglądarki (bez JS)."""
    try:
        resp = SESSION.get(url, headers=HEADERS_NORMAL, timeout=TIMEOUT, allow_redirects=True)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        title, content = extract_article_content(soup, url)
        tlen = text_length(content)
        return ArticleResult(
            title=title, content=content, text_length=tlen,
            method="Bezpośredni fetch (bez JS)",
            source_url=url, success=tlen > 200,
        )
    except Exception as e:
        return ArticleResult("", "", 0, "Bezpośredni fetch", url, False, str(e))


def method_googlebot(url: str) -> ArticleResult:
    """Fetch z User-Agent Googlebota."""
    try:
        resp = requests.get(url, headers=HEADERS_GOOGLEBOT, timeout=TIMEOUT, allow_redirects=True)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        title, content = extract_article_content(soup, url)
        tlen = text_length(content)
        return ArticleResult(
            title=title, content=content, text_length=tlen,
            method="Googlebot User-Agent",
            source_url=url, success=tlen > 200,
        )
    except Exception as e:
        return ArticleResult("", "", 0, "Googlebot UA", url, False, str(e))


def method_facebookbot(url: str) -> ArticleResult:
    """Fetch z User-Agent Facebook crawlera."""
    try:
        resp = requests.get(url, headers=HEADERS_FACEBOOKBOT, timeout=TIMEOUT, allow_redirects=True)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        title, content = extract_article_content(soup, url)
        tlen = text_length(content)
        return ArticleResult(
            title=title, content=content, text_length=tlen,
            method="Facebook crawler User-Agent",
            source_url=url, success=tlen > 200,
        )
    except Exception as e:
        return ArticleResult("", "", 0, "Facebook UA", url, False, str(e))


def method_wayback(url: str) -> ArticleResult:
    """Pobierz z Wayback Machine (archive.org)."""
    try:
        # Sprawdź dostępność via API
        api_url = f"https://archive.org/wayback/available?url={quote_plus(url)}"
        api_resp = requests.get(api_url, timeout=10)
        api_data = api_resp.json()

        snapshots = api_data.get("archived_snapshots", {})
        closest = snapshots.get("closest", {})

        if not closest.get("available"):
            return ArticleResult("", "", 0, "Wayback Machine", url, False, "Brak zarchiwizowanej kopii")

        archive_url = closest["url"]
        # Zamień na wersję "id_" (raw, bez toolbara Wayback)
        archive_url = re.sub(r"(web/\d+)/", r"\1id_/", archive_url)

        resp = requests.get(archive_url, headers=HEADERS_NORMAL, timeout=TIMEOUT, allow_redirects=True)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")

        # Usuń toolbar Wayback Machine
        for wb in soup.find_all(id=re.compile(r"wm-|wayback", re.I)):
            wb.decompose()

        title, content = extract_article_content(soup, archive_url)
        tlen = text_length(content)

        timestamp = closest.get("timestamp", "")
        date_str = ""
        if len(timestamp) >= 8:
            date_str = f" (snapshot: {timestamp[:4]}-{timestamp[4:6]}-{timestamp[6:8]})"

        return ArticleResult(
            title=title, content=content, text_length=tlen,
            method=f"Wayback Machine{date_str}",
            source_url=closest["url"], success=tlen > 200,
        )
    except Exception as e:
        return ArticleResult("", "", 0, "Wayback Machine", url, False, str(e))


def method_archive_today(url: str) -> ArticleResult:
    """Sprawdź archive.today/archive.ph."""
    try:
        # archive.today przechowuje strony pod /newest/URL
        check_url = f"https://archive.ph/newest/{url}"
        resp = requests.get(
            check_url,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            },
            timeout=TIMEOUT,
            allow_redirects=True,
        )

        if resp.status_code == 404 or "No results" in resp.text[:500]:
            return ArticleResult("", "", 0, "Archive.today", url, False, "Brak zarchiwizowanej kopii")

        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")

        # archive.ph umieszcza treść w #CONTENT lub wyświetla oryginalną stronę
        title, content = extract_article_content(soup, resp.url)
        tlen = text_length(content)
        return ArticleResult(
            title=title, content=content, text_length=tlen,
            method="Archive.today (archive.ph)",
            source_url=resp.url, success=tlen > 200,
        )
    except Exception as e:
        return ArticleResult("", "", 0, "Archive.today", url, False, str(e))


def method_google_translate(url: str) -> ArticleResult:
    """Użyj Google Translate jako proxy (tłumaczenie en->en lub en->pl)."""
    try:
        # Google Translate proxy - tłumaczy stronę i często omija paywall
        gt_url = f"https://translate.google.com/translate?sl=en&tl=pl&u={quote_plus(url)}"
        resp = requests.get(gt_url, headers=HEADERS_NORMAL, timeout=TIMEOUT, allow_redirects=True)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")

        # GT umieszcza treść w iframe - musimy wyciągnąć src iframe
        iframe = soup.find("iframe")
        if iframe and iframe.get("src"):
            iframe_url = iframe["src"]
            if not iframe_url.startswith("http"):
                iframe_url = "https://translate.google.com" + iframe_url
            resp2 = requests.get(iframe_url, headers=HEADERS_NORMAL, timeout=TIMEOUT, allow_redirects=True)
            resp2.raise_for_status()
            soup = BeautifulSoup(resp2.text, "html.parser")

        title, content = extract_article_content(soup, url)
        tlen = text_length(content)
        return ArticleResult(
            title=title, content=content, text_length=tlen,
            method="Google Translate proxy (pl)",
            source_url=gt_url, success=tlen > 200,
        )
    except Exception as e:
        return ArticleResult("", "", 0, "Google Translate", url, False, str(e))


def method_google_webcache(url: str) -> ArticleResult:
    """Próba pobrania z Google Web Cache (ograniczone, ale warto spróbować)."""
    try:
        cache_url = f"https://webcache.googleusercontent.com/search?q=cache:{quote_plus(url)}"
        resp = requests.get(cache_url, headers=HEADERS_NORMAL, timeout=TIMEOUT, allow_redirects=True)
        if resp.status_code == 404 or resp.status_code == 403:
            return ArticleResult("", "", 0, "Google Cache", url, False, "Niedostępne (Google wycofało cache w 2024)")
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        title, content = extract_article_content(soup, url)
        tlen = text_length(content)
        return ArticleResult(
            title=title, content=content, text_length=tlen,
            method="Google Web Cache",
            source_url=cache_url, success=tlen > 200,
        )
    except Exception as e:
        return ArticleResult("", "", 0, "Google Cache", url, False, str(e))


# ─── Główna logika ───

ALL_METHODS = [
    ("📡 Bezpośredni fetch (bez JS)", method_direct_fetch),
    ("🤖 Googlebot User-Agent", method_googlebot),
    ("📘 Facebook crawler", method_facebookbot),
    ("🏛️ Wayback Machine", method_wayback),
    ("📦 Archive.today", method_archive_today),
    ("🌐 Google Translate proxy", method_google_translate),
    ("💾 Google Cache (legacy)", method_google_webcache),
]


def fetch_article(url: str, progress_callback=None) -> list[ArticleResult]:
    """Próbuj wszystkie metody równolegle i zwróć wyniki posortowane od najlepszego."""
    results = []

    # Uruchom metody równolegle dla szybkości
    with ThreadPoolExecutor(max_workers=5) as executor:
        futures = {}
        for name, func in ALL_METHODS:
            future = executor.submit(func, url)
            futures[future] = name

        for future in as_completed(futures):
            name = futures[future]
            try:
                result = future.result(timeout=30)
                results.append(result)
                if progress_callback:
                    progress_callback(name, result)
            except Exception as e:
                results.append(ArticleResult("", "", 0, name, url, False, str(e)))
                if progress_callback:
                    progress_callback(name, None)

    # Sortuj: sukces + najdłuższa treść na górze
    results.sort(key=lambda r: (r.success, r.text_length), reverse=True)
    return results


# ─── UI ───

st.markdown("# 📰 Article Reader")
st.markdown("*Inteligentny czytnik artykułów za paywallem*")

url_input = st.text_input(
    "Wklej link do artykułu:",
    placeholder="https://www.nytimes.com/2025/...",
    label_visibility="collapsed",
)

col1, col2 = st.columns([1, 4])
with col1:
    go_button = st.button("📖 Czytaj", type="primary", use_container_width=True)

if go_button and url_input:
    url = clean_url(url_input)
    parsed = urlparse(url)

    if not parsed.netloc:
        st.error("❌ Nieprawidłowy URL")
        st.stop()

    st.markdown(f"**Źródło:** `{parsed.netloc}`")

    # Progress
    status_container = st.container()
    progress_bar = st.progress(0)
    method_statuses = {}

    total_methods = len(ALL_METHODS)
    completed = [0]

    def on_progress(name, result):
        completed[0] += 1
        progress_bar.progress(completed[0] / total_methods)

    with st.spinner("🔍 Szukam pełnej treści artykułu..."):
        results = fetch_article(url, on_progress)

    progress_bar.empty()

    # Pokaż statusy metod
    with st.expander("📊 Status metod", expanded=False):
        for result in sorted(results, key=lambda r: r.method):
            if result.success:
                chars = result.text_length
                full = "✅ PEŁNY" if is_likely_full_article(chars) else "⚠️ FRAGMENT"
                st.markdown(
                    f'<div class="method-status method-ok">{result.method}: {full} — {chars:,} znaków</div>',
                    unsafe_allow_html=True,
                )
            else:
                err = result.error or "brak treści"
                st.markdown(
                    f'<div class="method-status method-fail">{result.method}: ❌ {err}</div>',
                    unsafe_allow_html=True,
                )

    # Znajdź najlepszy wynik
    successful = [r for r in results if r.success]

    if not successful:
        st.error("😔 Nie udało się pobrać treści artykułu żadną metodą.")
        st.markdown("""
        **Możliwe przyczyny:**
        - Strona używa twardego paywalla (treść nie istnieje w HTML bez logowania)
        - Strona blokuje wszystkie crawlery
        - Artykuł nie został jeszcze zarchiwizowany

        **Spróbuj ręcznie:**
        - [Wayback Machine](https://web.archive.org/web/{url})
        - [Archive.today](https://archive.ph/newest/{url})
        - [RemovePaywall.com](https://www.removepaywall.com/search?url={url})
        """.format(url=quote_plus(url)))
        st.stop()

    # Inteligentny wybór najlepszego wyniku
    # Preferuj: najdłuższa treść (najprawdopodobniej pełna), ale z archiwum jeśli jest znacząco dłuższa
    best = successful[0]  # Już posortowane malejąco wg text_length

    # Sprawdź czy bezpośredni wynik jest krótki, a archiwalny długi (= paywall na żywo)
    direct_results = [r for r in successful if "Bezpośredni" in r.method or "Googlebot" in r.method or "Facebook" in r.method]
    archive_results = [r for r in successful if "Wayback" in r.method or "Archive" in r.method or "Translate" in r.method]

    if direct_results and archive_results:
        best_direct = max(direct_results, key=lambda r: r.text_length)
        best_archive = max(archive_results, key=lambda r: r.text_length)

        # Jeśli archiwalny ma >50% więcej tekstu, paywall prawdopodobnie obcina treść
        if best_archive.text_length > best_direct.text_length * 1.5 and best_archive.text_length > 800:
            best = best_archive
            st.info(f"ℹ️ Wykryto prawdopodobny paywall — treść z archiwum jest {best_archive.text_length - best_direct.text_length:,} znaków dłuższa.")

    # Pokaż info o źródle
    quality = "🟢 Pełny artykuł" if is_likely_full_article(best.text_length) else "🟡 Możliwy fragment"
    st.markdown(f"**{quality}** · {best.text_length:,} znaków · źródło: **{best.method}**")

    if best.source_url != url:
        st.markdown(f"🔗 [Otwórz źródło]({best.source_url})")

    st.divider()

    # Wyświetl artykuł
    article_html = ""
    if best.title:
        article_html += f"<h1>{html.escape(best.title)}</h1>\n"
    article_html += best.content

    st.markdown(f'<div class="article-content">{article_html}</div>', unsafe_allow_html=True)

    # Meta
    st.markdown(
        f'<div class="article-meta">Źródło: {best.method} · {best.text_length:,} znaków · URL: {url}</div>',
        unsafe_allow_html=True,
    )

    # Jeśli jest więcej wyników, pozwól użytkownikowi wybrać
    if len(successful) > 1:
        st.divider()
        with st.expander("🔄 Inne dostępne wersje"):
            for r in successful:
                if r is best:
                    continue
                full_mark = "✅" if is_likely_full_article(r.text_length) else "⚠️"
                if st.button(f"{full_mark} {r.method} — {r.text_length:,} znaków", key=f"alt_{r.method}"):
                    alt_html = ""
                    if r.title:
                        alt_html += f"<h1>{html.escape(r.title)}</h1>\n"
                    alt_html += r.content
                    st.markdown(f'<div class="article-content">{alt_html}</div>', unsafe_allow_html=True)

elif not url_input:
    # Pusta strona startowa
    st.markdown("""
    ---

    **Jak to działa?**

    Aplikacja próbuje pobrać pełną treść artykułu kilkoma metodami równocześnie:

    1. **Bezpośredni fetch** — pobiera stronę bez JavaScript (omija soft paywalle oparte na JS)
    2. **Googlebot / Facebook crawler** — wiele stron pokazuje pełną treść crawlerom wyszukiwarek
    3. **Wayback Machine** — szuka zarchiwizowanej kopii na archive.org
    4. **Archive.today** — sprawdza archive.ph
    5. **Google Translate** — używa tłumacza jako proxy

    Następnie porównuje długość treści z każdego źródła i wybiera najlepsze,
    wykrywając czy paywall obcina artykuł.

    ---

    **Instalacja lokalna:**
    ```
    pip install streamlit requests beautifulsoup4
    streamlit run app.py
    ```

    **Ograniczenia:**
    - Nie działa z "twardymi" paywallami (treść nie istnieje w HTML bez logowania, np. Patreon, Netflix)
    - Wymaga, by strona była zarchiwizowana (Wayback/Archive.today)
    - Nie renderuje JavaScript — zawartość ładowana dynamicznie może być niedostępna
    """)
