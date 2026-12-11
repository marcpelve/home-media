# v0.4.3 plan: recommendations from TMDB, and the review fixes (2026-12-10)

Agreed with the user on 2026-12-10. This records what was asked, what was
decided and what was built.

## The ask
- Bundle the quit fix (review 2026-12-10 §1) with the other open items.
- "We probably need to start moving away from Trakt recommendations
  because the project has moved away from using it as the sync source."
  The app stopped sending anything to Trakt when sync moved to Drive, so
  Trakt's picks only reflect what was watched before then.

## Decisions
- **Recommendations come from TMDB,** built from the local watch history:
  no account, no other tracking site, and nothing sent anywhere. TMDB's
  `/{type}/{id}/recommendations` ("people who liked this also liked") is
  asked about recently watched titles, through the TMDB key and cache the
  app already has.
- **Two rows, at the bottom of Home** (the user's choice, "both", from the
  three options: a row per title, one merged row, or both):
  1. **Recommended for You:** picks from about the last 10 titles watched,
     ranked by how many of them recommend it.
  2. **Because You Watched X:** the most recently watched title's picks.
     This row is last.
  - Watched and hidden titles are left out, and a title shows in only one
    of the two rows.
  - The tabs filter these rows like any other row. TMDB's results carry
    genre and language, so anime is sorted out the same way as everywhere
    else.
- **Trakt is import-only:** the top-bar Trakt dot and the Trakt
  recommendations go. Sign-in and Settings -> Import from Trakt stay.
- **Also in this build:**
  - review 2026-12-10 §1: quitting gets its own short Drive budget, so
    the app is never closed in the middle of saving a title;
  - the 5-minute sync reads only the Drive docs that changed;
  - review 2026-12-10 §2: one failed TMDB call no longer empties the
    Anime tab;
  - review 2026-12-10 §5: the Library's offline lookup finds shows'
    cached details;
  - the backend answers only requests addressed to a local host
    (DNS-rebinding hardening from the 2026-11-28 review).
- Review 2026-12-10 §3 ("Because You Watched" ignored the tabs) is
  replaced by the TMDB rows, which carry the data the tabs need.

## As built
On branch `v0.4.3/round-1`; details in PLAN.md S20.
- `GET /tmdb/recommendations` (`app/recommendations.py`): 10 seeds,
  For You up to 20 items, Because You Watched minus For You's picks
  (repeats kept when fewer than 4 would remain), TMDB lists cached a day.
- Trakt: sign-in and Import only; the dot, its dismiss setting and the
  recommendations endpoint are removed.
- Quitting: 13 s in all with 3 s Drive requests and no retry; a title's
  replace isn't started without time for it to finish. The shutdown flush
  gets 4 s.
- Sync: reads only docs whose Drive version changed since this PC merged
  them (`remote_seen`), per HomeMedia folder.
- Tests: 617 backend, 15 browser (new: `test_recommendations.py`,
  `test_quit_budget.py`, `test_sync_changed_only.py`,
  `test_host_check.py`, `smoke_recommendations.py`).
