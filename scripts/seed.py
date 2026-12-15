"""seed_demo_data (wave 8): a demo database for development - titles, episodes, songs, users and some activity.

    python scripts/seed.py data/dev.db
Nothing here talks to the network. Running it again adds nothing twice.
"""
import os
import random
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.db import DB  # noqa: E402

MOVIES = [("הנוקם האפל", "The Dark Knight", 2008, 9.0, [28, 80, 18]), ("התחלה", "Inception", 2010, 8.8, [28, 878]),
          ("כוכב בין כוכבים", "Interstellar", 2014, 8.7, [878, 18]), ("מלך האריות", "The Lion King", 1994, 8.5, [16, 10751]),
          ("הסנדק", "The Godfather", 1972, 9.2, [80, 18]), ("צעצוע של סיפור", "Toy Story", 1995, 8.3, [16, 35, 10751]),
          ("גברים בשחור", "Men in Black", 1997, 7.3, [28, 35, 878]), ("פרינסס בריד", "The Princess Bride", 1987, 8.0, [12, 10749])]
SERIES = [("שובר שורות", "Breaking Bad", 2008, 9.5, [18, 80], 2, 4), ("פאודה", "Fauda", 2015, 8.2, [28, 18], 1, 5)]
SONGS = [("עומר אדם", "תל אביב"), ("נועה קירל", "חתונה ממבט ראשון"), ("Queen", "Bohemian Rhapsody"), ("עידן רייכל", "ממעמקים")]


def main(path: str) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    db = DB(path)
    now = time.time()
    if db.one("SELECT 1 FROM movies WHERE key='seed:done'"):
        print("already seeded")
        return
    ids = []
    for he, en, y, r, gs in MOVIES:
        mid = db.x("INSERT INTO movies(key,type,title,title_en,year,rating,votes,n_sources,added) VALUES(?,?,?,?,?,?,500,1,?)",
                   (f"movie:{en.lower()}", "movie", he, en, y, r, now - random.randint(0, 30) * 86400))
        for g in gs:
            db.x("INSERT INTO movie_genres(movie_id,genre) VALUES(?,?)", (mid, g))
        db.x("INSERT INTO movie_sources(movie_id,ref,src,chat_id,msg_id,name,size,quality,ts) VALUES(?,?,'lib',0,0,?,?,?,?)",
             (mid, f"seed:{mid}", f"{en}.{y}.1080p.mkv", 2 * 2**30, "1080p", now))
        ids.append(mid)
    for he, en, y, r, gs, seasons, eps in SERIES:
        sid = db.x("INSERT INTO movies(key,type,title,title_en,year,rating,votes,n_sources,added) VALUES(?,?,?,?,?,?,500,?,?)",
                   (f"series:{en.lower()}", "series", he, en, y, r, seasons * eps, now))
        for g in gs:
            db.x("INSERT INTO movie_genres(movie_id,genre) VALUES(?,?)", (sid, g))
        for s in range(1, seasons + 1):
            for e in range(1, eps + 1):
                db.x("INSERT INTO movie_sources(movie_id,ref,src,chat_id,msg_id,name,size,season,episode,ts) VALUES(?,?,'lib',0,0,?,?,?,?,?)",
                     (sid, f"seed:{sid}:{s}:{e}", f"{en}.S{s:02d}E{e:02d}.mkv", 700 * 2**20, s, e, now))
    for artist, title in SONGS:
        db.x("INSERT INTO music_tracks(title,artist,status,added,key) VALUES(?,?,'ready',?,?)", (title, artist, now, f"{artist}|{title}".lower()))
    db.x("INSERT INTO movies(key,type,title,hidden,added) VALUES('seed:done','movie','(seed)',1,?)", (now,))
    print(f"seeded {len(MOVIES)} movies, {len(SERIES)} series, {len(SONGS)} songs into {path}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "data/dev.db")
