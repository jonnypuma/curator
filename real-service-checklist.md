# Checks against the real services

The test suite and the sandbox run without Kodi, Emby, Jellyfin, Plex, Radarr, Sonarr, Lidarr, TMDB or TheTVDB, and
on one disk. Run this list once after a rebuild that touches the area named. Each line says what to do and what
should happen. About 20 minutes for all of it.

Before you start: `docker compose up -d --build curator`, then check About shows the new version.

## Players

1. **Tools, Player health.** Every player you use says Well. A player you do not use says Not set up.
2. **Stop the database Kodi uses** (the MariaDB or MySQL container), then press Ask again. Kodi says Problem and the
   text names the library database.
3. **With that database still stopped, right-click a show, Update player library, Kodi.** Settings, Automation shows
   the update as failed with "Not sent, and kept for a retry". One alert appears, not one per update.
4. **Start the database again and wait two minutes.** The held update runs by itself and the log says Kodi can read
   its library again.
5. **Right-click a movie, Update player library, pick two players.** Follow imports shows both players side by side
   and both turn green.

## Show folders (needs one show in two library folders, ideally on two disks)

6. **Duplicate pill of that show, Merge into this folder… on the bigger folder.** The window lists how many files
   move and says when the folders are on different disks.
7. **Merge.** The Jobs panel shows the job. Afterwards the old folder is in the recycle bin, the show has all
   episodes, and the episodes that moved kept their status (not NEW again) and watched marks.
8. **A show where both folders hold the same episode file name.** The window shows a table of those videos with the
   better copy marked. With "Keep the better copy" chosen, the worse file is in the recycle bin afterwards.
9. **Tools, Merge show folders.** Every split show is listed with the folder that stays. Untick one, merge the rest,
   and the unticked show is untouched.
10. **Kodi after a merge.** The show appears once, with the right episode count.

## Scans and scrapes

11. **Drop a file ending in `-trailer.mkv` into a movie folder and scan movies.** No new movie appears.
12. **Drop a two minute video into the movies folder and scan.** It is not added, and Tools, Left out files lists it.
13. **Scrape a show with a season that is still airing.** The season has a year, and its episode list has the
    newest aired episodes without a library reload.
14. **Fix Match on a movie with a locked title, to a different film.** Title, plot and artwork all change.
15. **Right-click any row, Why?…** The window says why it is NEW or Duplicate and lists what was sent to the players.

## Music

16. **An album whose discs sit in folders with free names** (not CD1, Disc 2) but with disc number tags. After one
    scan the discs are one album.
17. **Folders named D1 and D2 inside an album folder.** They are discs 1 and 2 of one album.
18. **Delete one copy in the Duplicate albums window.** No Lidarr timeout message.
19. **Open the Upgrade window on a large library.** It opens at once and the Lidarr labels fill in after.

## Imports (needs Radarr or Sonarr)

20. **Import one movie or episode.** Follow imports shows webhook, scan, scrape, file jobs, then the players. Kodi
    shows the media info of the new item straight away.

Write down any line that did not behave as described, with the time, and copy the log with the Copy log button.
