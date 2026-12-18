import json
import os
import re
from datetime import datetime
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright
import tidalapi

BLEEP_URL = "https://bleep.com/weekly-roundup"
SESSION_FILE = "tidal_session.json"

EXCLUDED_GENRES = {
    "alternative", "indie", "post-rock", "post rock",
    "hip-hop", "hip hop", "rap", "r&b", "rnb", "soundtrack", "soundtracks"
}

EXCLUDED_KEYWORDS = [
    "reissue", "re-issue", "anniversary", "remaster",
    "remastered", "repress", "deluxe edition", "expanded edition"
]


def get_tidal_session():
    session = tidalapi.Session()
    if os.path.exists(SESSION_FILE):
        with open(SESSION_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        session.load_oauth_session(
            data["token_type"],
            data["access_token"],
            data["refresh_token"],
            datetime.fromisoformat(data["expiry_time"])
        )
        if session.check_login():
            print("TIDAL-Login erfolgreich geladen.")
            save_tidal_session(session)
            return session

    print("\n=== EINMALIGER TIDAL-LOGIN ERFORDERLICH ===")
    session.login_oauth_simple()
    save_tidal_session(session)
    print("TIDAL-Login erfolgreich gespeichert!")
    return session


def save_tidal_session(session):
    data = {
        "token_type": session.token_type,
        "access_token": session.access_token,
        "refresh_token": session.refresh_token,
        "expiry_time": session.expiry_time.isoformat()
    }
    with open(SESSION_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def get_page_html(page, retries=4):
    for attempt in range(retries):
        try:
            page.wait_for_load_state("load", timeout=15000)
            page.wait_for_timeout(2000)
            return page.content()
        except Exception as e:
            if attempt == retries - 1:
                raise e
            page.wait_for_timeout(3000)


def is_preorder(soup):
    # Prüft Buttons, Badges und Labels auf "Pre-order" / "Preorder"
    for el in soup.find_all(["button", "a", "span"]):
        text = el.get_text(" ", strip=True)
        if len(text) < 40 and re.search(r"\bpre-?order\b", text, re.IGNORECASE):
            return True
    return False


def fetch_bleep_releases():
    print(f"Lade Bleep Weekly Roundup von {BLEEP_URL} ...")
    filtered_releases = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        )
        page = context.new_page()
        page.goto(BLEEP_URL, wait_until="domcontentloaded", timeout=45000)

        try:
            page.wait_for_selector("a[href*='/release/']", timeout=15000)
        except Exception:
            pass

        html = get_page_html(page)
        soup = BeautifulSoup(html, "html.parser")

        release_urls = []
        for a in soup.find_all("a", href=True):
            href = a["href"]
            if "/release/" in href:
                if href.startswith("http"):
                    full_url = href.split("?")[0]
                else:
                    full_url = "https://bleep.com" + (href if href.startswith("/") else "/" + href).split("?")[0]
                if full_url not in release_urls:
                    release_urls.append(full_url)

        print(f"Seitentitel: {page.title()}")
        print(f"{len(release_urls)} Releases auf der Weekly-Roundup-Seite gefunden.")

        for url in release_urls[:50]:
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=25000)
                sub_html = get_page_html(page, retries=2)
                sub_soup = BeautifulSoup(sub_html, "html.parser")

                title_tag = sub_soup.find("h1")
                artist_tag = sub_soup.find("a", href=re.compile(r"/artist/"))

                if not title_tag or not artist_tag:
                    continue

                title = title_tag.get_text(strip=True)
                artist = artist_tag.get_text(strip=True)
                combined_text = f"{artist} {title}".lower()

                # 1. Ausschluss: Pre-orders
                if is_preorder(sub_soup):
                    print(f"Übersprungen (Pre-order): {artist} - {title}")
                    continue

                # 2. Ausschluss: Reissues / Anniversary / Remaster
                if any(kw in combined_text for kw in EXCLUDED_KEYWORDS):
                    print(f"Übersprungen (Sonderedition/Reissue): {artist} - {title}")
                    continue

                # 3. Ausschluss: Unerwünschte Genres
                genre_links = sub_soup.find_all("a", href=re.compile(r"/genre/|/stream/|/tag/"))
                genres = {g.get_text(strip=True).lower() for g in genre_links}
                if any(excl in g for g in genres for excl in EXCLUDED_GENRES):
                    print(f"Übersprungen (Genre): {artist} - {title} {genres}")
                    continue

                filtered_releases.append((artist, title))
                print(f"Übernommen: {artist} - {title}")

            except Exception as e:
                print(f"Fehler bei {url}: {e}")

        browser.close()

    return filtered_releases


def main():
    session = get_tidal_session()
    releases = fetch_bleep_releases()

    if not releases:
        print("Keine passenden Releases gefunden.")
        return

    today = datetime.now().strftime("%d.%m.%Y")
    playlist_name = f"Bleep Weekly {today}"
    playlist = session.user.create_playlist(
        playlist_name,
        "Automatisch erstellt aus dem Bleep.com Weekly Roundup."
    )
    print(f"\nNeue TIDAL-Playlist erstellt: {playlist_name}")

    track_ids = []
    for artist, title in releases:
        query = f"{artist} {title}"
        try:
            results = session.search(query, models=[tidalapi.album.Album], limit=3)
            albums = results.get("albums", [])
            if albums:
                album = albums[0]
                tracks = album.tracks()
                for t in tracks:
                    if t.id not in track_ids:
                        track_ids.append(t.id)
                print(f"Auf TIDAL gefunden: {album.artist.name} - {album.name} ({len(tracks)} Tracks)")
            else:
                print(f"Nicht auf TIDAL gefunden: {artist} - {title}")
        except Exception as e:
            print(f"TIDAL-Suchfehler bei '{query}': {e}")

    for i in range(0, len(track_ids), 50):
        playlist.add(track_ids[i:i + 50])

    print(f"\nFertig! {len(track_ids)} Tracks wurden zu '{playlist_name}' hinzugefügt.")


if __name__ == "__main__":
    main()
