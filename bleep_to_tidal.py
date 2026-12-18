import json
import os
import re
import time
from datetime import datetime
import requests
from bs4 import BeautifulSoup
import tidalapi

BLEEP_URL = "https://bleep.com/stream/new-releases"
SESSION_FILE = "tidal_session.json"

EXCLUDED_GENRES = {
    "alternative", "indie", "post-rock", "post rock",
    "hip-hop", "hip hop", "rap", "r&b", "rnb", "soundtrack", "soundtracks"
}

EXCLUDED_KEYWORDS = [
    "reissue", "re-issue", "anniversary", "remaster",
    "remastered", "repress", "deluxe edition", "expanded edition"
]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
}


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
    print("Bitte öffne den folgenden Link im Browser und bestätige den Zugang:\n")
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


def fetch_bleep_releases():
    print(f"Lade Bleep Neuheiten von {BLEEP_URL} ...")
    resp = requests.get(BLEEP_URL, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    release_urls = []
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if re.match(r"^/release/\d+", href):
            full_url = "https://bleep.com" + href.split("?")[0]
            if full_url not in release_urls:
                release_urls.append(full_url)

    print(f"{len(release_urls)} Releases auf der Übersichtsseite gefunden.")
    filtered_releases = []

    for url in release_urls[:40]:
        try:
            time.sleep(0.5)
            r = requests.get(url, headers=HEADERS, timeout=20)
            r.raise_for_status()
            page = BeautifulSoup(r.text, "html.parser")

            title_tag = page.find("h1")
            artist_tag = page.find("a", href=re.compile(r"^/artist/"))

            if not title_tag or not artist_tag:
                continue

            title = title_tag.get_text(strip=True)
            artist = artist_tag.get_text(strip=True)
            combined_text = f"{artist} {title}".lower()

            # 1. Ausschluss: Reissues / Anniversary / Remaster
            if any(kw in combined_text for kw in EXCLUDED_KEYWORDS):
                print(f"Übersprungen (Sonderedition/Reissue): {artist} - {title}")
                continue

            # 2. Ausschluss: Unerwünschte Genres
            genre_links = page.find_all("a", href=re.compile(r"/genre/|/stream/"))
            genres = {g.get_text(strip=True).lower() for g in genre_links}
            if any(excl in g for g in genres for excl in EXCLUDED_GENRES):
                print(f"Übersprungen (Genre): {artist} - {title} {genres}")
                continue

            filtered_releases.append((artist, title))
            print(f"Übernommen: {artist} - {title}")

        except Exception as e:
            print(f"Fehler bei {url}: {e}")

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
        "Automatisch erstellt aus den wöchentlichen Bleep.com Neuheiten."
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

    # Tracks in 50er-Blöcken zur Playlist hinzufügen
    for i in range(0, len(track_ids), 50):
        playlist.add(track_ids[i:i + 50])

    print(f"\nFertig! {len(track_ids)} Tracks wurden zu '{playlist_name}' hinzugefügt.")


if __name__ == "__main__":
    main()
