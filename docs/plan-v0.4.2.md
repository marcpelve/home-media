# v0.4.2 plan: an Anime tab (2026-12-10)

Agreed with the user on 2026-12-09/10. Record of what was asked, decided and
built.

## The ask
"Sometimes you don't want to bloat TV shows with anime and sometimes you
want only anime." It applies everywhere titles are listed: Home, Search and
Library.

## Decisions
- **What counts as anime:** Animation + Japanese original language (or
  made in Japan): the rule `seasons.is_anime` already uses for season
  layouts and nyaa sources.
  - Solo Leveling (a Korean story) is a Japanese production with
    Japanese as its original language, so it counts.
  - Animation actually made in Korea or China (Lookism, Link Click) and
    western cartoons (Arcane) stay under TV. Revisit if the user watches
    those.
- **Tabs:** All · Movies · TV · Anime on Home, Search and Library.
  - Movies and TV leave anime out (anime movies live only under Anime);
    All has everything.
  - Inside Anime, a second row of tabs: All · Shows · Movies.
- **The Anime tab on Home has its own rows** (`GET /tmdb/anime`), because
  TMDB's Popular, Trending and Latest hold only a few anime:
  1. Continue Watching (anime only);
  2. Airing This Week: an episode between 7 days ago and 7 days ahead,
     shows only, cached 6 h;
  3. Popular Anime;
  4. New Anime: started or released in the last 90 days;
  5. Top Rated Anime: at least 300 votes.

  The second tabs filter each row by type; Airing is hidden under Movies.
  "Because You Watched" (Trakt) has no genre data and stays out of the
  Anime tab.
- **Each screen remembers its tab** (and Anime sub-tab) across launches.
- **Library:** anime from the TMDB details cached when the title's page was
  opened. A title downloaded without them cached isn't anime until its page
  is opened once.
- **Release:** 0.4.1 shipped first with the tested fixes. This is 0.4.2.

## As built
- **Backend:**
  - `TmdbClient.anime()` and `GET /tmdb/anime` return
    `{airing, popular: {movie, tv}, new: {movie, tv}, top: {movie, tv}}`,
    raw TMDB discover results with `with_genres=16` and
    `with_original_language=ja`.
  - `/watch` items and `/library` titles carry `anime`.
- **Frontend:** see the round's commits (Home, Search and Library tabs;
  `smoke_anime_tab.py`).
