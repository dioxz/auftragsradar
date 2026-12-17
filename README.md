# Auftragsdienst Franken

Weekly digest of open public tenders per trade for Ober- und Mittelfranken.

- `digest/digest.py` reads the daily open-data exports of the German notice service (oeffentlichevergabe.de),
  keeps open tenders for one trade and region and writes `docs/digest/<trade>-<region>/latest.html`.
- `.github/workflows/digest.yml` runs it every Monday 04:23 UTC and commits the pages.
- GitHub Pages (Settings → Pages → Deploy from branch → main, /docs) serves them.

Run locally: `python3 digest/digest.py --trade elektro --region franken`
