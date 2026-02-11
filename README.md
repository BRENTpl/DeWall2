# 📰 Article Reader

Inteligentny czytnik artykułów za paywallem. Próbuje kilka metod równocześnie, porównuje wyniki i automatycznie wybiera najlepszą wersję.

## Instalacja i uruchomienie

```bash
pip install streamlit requests beautifulsoup4
streamlit run app.py
```

Otworzy się przeglądarka na `http://localhost:8501`.

## Jak działa?

Aplikacja próbuje 7 metod równocześnie:

| Metoda | Jak działa | Skuteczność |
|--------|-----------|-------------|
| Bezpośredni fetch (bez JS) | Pobiera HTML bez renderowania JS — wiele soft paywalli jest opartych na JavaScript | ★★★☆ |
| Googlebot User-Agent | Strony często pokazują pełną treść crawlerom Google | ★★★☆ |
| Facebook crawler | Podobnie — strony chcą, by Facebook widział treść do podglądu linków | ★★★☆ |
| Wayback Machine | Szuka zarchiwizowanej kopii na archive.org (API + bezpośredni dostęp) | ★★★★ |
| Archive.today | Sprawdza archive.ph/newest/ | ★★★★ |
| Google Translate | Używa translatora jako proxy | ★★☆☆ |
| Google Cache | Legacy — Google wyłączyło cache w 2024, ale próbujemy | ★☆☆☆ |

Następnie:
1. Porównuje długość treści z każdego źródła
2. Jeśli archiwalna wersja ma >50% więcej tekstu niż bezpośrednia → wykrywa paywall
3. Automatycznie wybiera najdłuższą (najpełniejszą) wersję
4. Czyści HTML: usuwa nawigację, reklamy, opisy obrazków, komentarze, newslettery

## Ograniczenia

- **Twarde paywalle** (np. Financial Times, Patreon) — treść nie istnieje w HTML bez logowania, żadna metoda nie pomoże
- **Dynamiczna treść (SPA)** — strony renderowane w całości przez JavaScript mogą być puste bez przeglądarki headless
- **Niezarchiwizowane strony** — jeśli Wayback Machine i Archive.today nie mają kopii, te metody nie zadziałają
- **Limity** — Google Translate i archiwa mogą limitować liczbę zapytań

## Wersja statyczna (HTML)

Jeśli nie chcesz Streamlita, w repozytorium jest też `index.html` — statyczna wersja, która działa w przeglądarce i na Cloudflare Pages. Ze względu na CORS może korzystać tylko z otwierania linków do archiwów (bez bezpośredniego pobierania stron po stronie klienta).

## Licencja

Do użytku osobistego. Pamiętaj, że wydawcy polegają na subskrypcjach — jeśli regularnie czytasz daną gazetę, rozważ wykupienie abonamentu.
