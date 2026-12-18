import json
import os
import re
from datetime import datetime
from difflib import SequenceMatcher
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright
import tidalapi

BLEEP_URL = "https://bleep.com/weekly-roundup"
SESSION_FILE = "tidal_session.json"
MAX_ALBUM_AGE_DAYS = 90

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
            page.wait_for_timeout(1500)
            return page.content()
        except Exception as e:
            if attempt == retries - 1:
                raise e
            page.wait_for_timeout(3000)


def clean_text(text):
    text = re.sub(r"[\.\|\-–]?\s*Bleep\.?\s*$", "", text, flags=re.IGNORECASE)
    return text.strip(" .|-–")


def extract_artist_and_title(soup):
    og_title = soup.find("meta", property="og:title")
    if og_title and og_title.get("content"):
        raw = clean_text(og_title["content"])
        if " - " in raw:
            artist, title = raw.split(" - ", 1)
            return clean_text(artist), clean_text(title)

    artist_tag = soup.find("a", href=re.compile(r"/artist/"))
    artist = clean_text(artist_tag.get_text(strip=True)) if artist_tag else ""

    title = ""
    for tag in soup.find_all(["h1", "h2"]):
        txt = clean_text(tag.get_text(strip=True))
        if txt and txt.lower() != "bleep" and txt.lower() != artist.lower():
            title = txt
            break

    return artist, title


def is_preorder(soup):
    main = soup.find("main") or soup
    buttons = main.find_all("button")
    button_texts = [b.get_text(" ", strip=True).lower() for b in buttons]

    has_preorder_btn = any("pre-order" in t or "preorder" in t for t in button_texts)
    has_buy_btn = any(
        ("add to cart" in t or "buy" in t) and "pre-order" not in t and "preorder" not in t
        for t in button_texts
    )
    return has_preorder_btn and not has_buy_btn


def normalize(text):
    return re.sub(r"[^a-z0-9]", "", text.lower())


def clean_album_title(title):
    cleaned = re.sub(r"\b(lp|ep)\b", "", title, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", cleaned).strip()


def numbers_match(bleep_title, tidal_title):
    bleep_nums = re.findall(r"\d+", bleep_title)
    if not bleep_nums:
        return True
    tidal_nums = re.findall(r"\d+", tidal_title)
    return all(n in tidal_nums for n in bleep_nums)


def is_recent_release(tidal_album, max_age_days=MAX_ALBUM_AGE_DAYS):
    rel_date = getattr(tidal_album, "release_date", None) or getattr(tidal_album, "tidal_release_date", None)
    if not rel_date:
        return True
    if isinstance(rel_date, str):
        try:
            rel_date = datetime.fromisoformat(rel_date.replace("Z", "+00:00"))
        except ValueError:
            return True
    if hasattr(rel_date, "tzinfo") and rel_date.tzinfo is not None:
        rel_date = rel_date.replace(tzinfo=None)
    age_days = (datetime.now() - rel_date).days
    return age_days <= max_age_days


def artist_matches(bleep_artist, tidal_album):
    tidal_artists = []
    if tidal_album.artist and tidal_album.artist.name:
        tidal_artists.append(tidal_album.artist.name)
    if hasattr(tidal_album, "artists") and tidal_album.artists:
        tidal_artists.extend(a.name for a in tidal_album.artists if a.name)

    if "various" in bleep_artist.lower():
        return any("various" in ta.lower() for ta in tidal_artists)

    norm_bleep = normalize(bleep_artist)
    for ta in tidal_artists:
        norm_ta = normalize(ta)
        if norm_ta and (norm_ta in norm_bleep or norm_bleep in norm_ta):
            return True
    return False


def title_matches(bleep_title, tidal_title):
    if not numbers_match(bleep_title, tidal_title):
        return False

    norm_bleep = normalize(clean_album_title(bleep_title))
    norm_tidal = normalize(clean_album_title(tidal_title))

    if not norm_bleep or not norm_tidal:
        return False

    if norm_bleep == norm_tidal:
        return True

    shorter = min(len(norm_bleep), len(norm_tidal))
    if shorter >= 6 and (norm_bleep in norm_tidal or norm_tidal in norm_bleep):
        return True

    ratio = SequenceMatcher(None, norm_bleep, norm_tidal).ratio()
    return ratio >= 0.78


def find_album_on_tidal(session, artist, title):
    clean_title = clean_album_title(title)
    queries = []

    if "various" in artist.lower():
        queries.append(clean_title)
        if clean_title != title:
            queries.append(title)
        queries.append(f"{artist} {clean_title}")
    else:
        queries.append(f"{artist} {clean_title}")
        if clean_title != title:
            queries.append(f"{artist} {title}")

    for query in queries:
        results = session.search(query, models=[tidalapi.album.Album], limit=10)
        albums = results.get("albums", [])
        for album in albums:
            if (
                artist_matches(artist, album)
                and title_matches(title, album.name)
                and is_recent_release(album)
            ):
                return album
    return None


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

        for _ in range(8):
            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            page.wait_for_timeout(1500)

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

        print(f"{len(release_urls)} Releases auf der Weekly-Roundup-Seite gefunden.")

        for url in release_urls[:60]:
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=25000)
                sub_html = get_page_html(page, retries=2)
                sub_soup = BeautifulSoup(sub_html, "html.parser")

                artist, title = extract_artist_and_title(sub_soup)
                if not artist or not title:
                    continue

                combined_text = f"{artist} {title}".lower()

                # 1. Ausschluss: Pre-orders
                if is_preorder(sub_soup):
                    print(f"Übersprungen (Pre-order): {artist} - {title}")
                    continue

                # 2. Ausschluss: Reissues / Anniversary / Remaster
                if any(re.search(rf"\b{re.escape(kw)}\b", combined_text) for kw in EXCLUDED_KEYWORDS):
                    print(f"Übersprungen (Sonderedition/Reissue): {artist} - {title}")
                    continue

                # 3. Ausschluss: Unerwünschte Genres
                main_area = sub_soup.find("main") or sub_soup
                genre_links = main_area.find_all("a", href=re.compile(r"/genre/|/stream/|/tag/"))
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
        try:
            album = find_album_on_tidal(session, artist, title)
            if album:
                tracks = album.tracks()
                for t in tracks:
                    if t.id not in track_ids:
                        track_ids.append(t.id)
                print(f"Auf TIDAL gefunden: {album.artist.name} - {album.name} ({len(tracks)} Tracks)")
            else:
                print(f"Nicht auf TIDAL gefunden: {artist} - {title}")
        except Exception as e:
            print(f"TIDAL-Suchfehler bei '{artist} - {title}': {e}")

    for i in range(0, len(track_ids), 50):
        playlist.add(track_ids[i:i + 50])

    print(f"\nFertig! {len(track_ids)} Tracks wurden zu '{playlist_name}' hinzugefügt.")


if __name__ == "__main__":
    main()
