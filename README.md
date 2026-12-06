# MN Sales Tax Lookup

A small, fast phone app for field technicians. Type a Minnesota ZIP code (or ZIP+4) and get the combined **general sales and use tax rate** for that service location, with a one-tap **Copy** button for pasting into Jobber and a breakdown of the state, county, city, transit and other local taxes.

- Free to host on Netlify or GitHub Pages. No accounts, ads, paid APIs or manual uploads.
- Installs to the home screen on iPhone, iPad and Android, and works offline.
- Checks Minnesota for new tax data every week and switches to new rates automatically on their effective date.

> **The app ships with no tax data.** It shows "No official tax data has been loaded yet" until the automatic updater has downloaded and validated Minnesota's official files (step 2 below). It never shows sample or made-up rates.

---

## Where the rates come from

All rates and boundaries come from the **Minnesota Department of Revenue's official rate and boundary files**. The department links them from its [Local Sales Tax Information](https://www.revenue.state.mn.us/local-sales-tax-information) page ("Rates and Boundaries Files"), and they are hosted on the Streamlined Sales Tax site:

| File | What it holds |
|---|---|
| `MNR<year>Q<n><date>.zip` (rate file) | Every Minnesota taxing jurisdiction with its general rate and begin/end dates |
| `MNB<year>Q<n><date>.zip` (boundary file) | Which jurisdictions apply to each 5-digit ZIP, ZIP+4 range and (where provided) address, with begin/end dates |
| U.S. Census 2020 ZIP-to-county-subdivision file | Used only for the **names of every city and township** in each ZIP, so a split ZIP can offer a full "choose the city or township" list. Each town is matched to one of the state's rate areas; if no single rate fits, the app asks for the ZIP+4 instead of guessing. |
| `tax-type-codes-*.xlsx` (Tax Type Codes) | Used only for jurisdiction **names** in the breakdown. If it can't be read, the app falls back to county/city names and codes. |

**Why these files rather than the "Sales Tax Rate Spreadsheet"?** The spreadsheet is designed for people to search one ZIP+4 by hand, and its layout isn't published. The rate and boundary files follow a published record layout (Streamlined Sales Tax Technology Guide, Chapter 5), carry an effective date on every record, and include jurisdiction codes for tax reporting, which makes them safer to process automatically. To check what the spreadsheet contains, run `python scripts/inspect_spreadsheet.py`.

### Lookup rules

- **By city or town:** switch to "City or town" and start typing. Pick the city if the job is inside city limits, or the township if it's rural. If the rate is the same everywhere in that town, the app shows it. If it differs by ZIP, the app lists each ZIP so you can narrow it down.

- **5-digit ZIP:** the app gathers every record in that ZIP that is in effect on the transaction date. If all of them produce the same rate *and* the same jurisdiction breakdown, it shows the result right away. If not, it asks for the full ZIP+4 and links to the [USPS ZIP code lookup](https://tools.usps.com/zip-code-lookup.htm?byaddress). It never averages rates or picks the most common one.
- **ZIP+4:** the app uses the matching ZIP+4 record. If that ZIP+4 is split by address-level boundaries or has no record (in a ZIP that has more than one rate), the app sends you to the [official address-based calculator](https://www.revenue.state.mn.us/sales-tax-rate-calculator).
- **Dates:** every record keeps its official begin and end dates. Rates published early are never used before their effective date. The transaction date defaults to today in Central time. You can pick an earlier date under "Transaction date".
- **Math:** rates are added as exact integers, so there is no rounding drift. 6.875 + 0.5 + 0.5 shows as exactly 7.875.

Results are **general** sales and use tax rates. Special local taxes (lodging, food and beverage, entertainment, liquor, rental vehicles and similar) are not included.

---

## Deploy it (about 15 minutes, one time)

You need two free accounts: **GitHub**, which stores the app and runs the weekly data check, and **Netlify**, which hosts the website. Nothing needs to be installed on your computer.

### 1. Put the files on GitHub

1. Sign in at [github.com](https://github.com), click **+ → New repository**, name it `mn-sales-tax-lookup`, set it to **Public**, and click **Create repository**.
2. Unzip `mn-sales-tax-lookup.zip`. Click **uploading an existing file**, drag in **everything inside** the unzipped folder (not the folder itself), and click **Commit changes**.
3. **Check that the `.github` folder uploaded.** Folders whose names start with a dot are hidden on Mac and Windows and often get skipped. If you don't see `.github/workflows` in the repository:
   - Click **Add file → Create new file** and type the name `.github/workflows/update-and-deploy.yml`.
   - Paste in the contents of that file from the unzipped folder, then click **Commit changes**.
   - Repeat for `.github/workflows/tests.yml`.
   - On a Mac, press **Cmd + Shift + .** in Finder to show hidden files.
4. Go to **Settings → Actions → General**. Under **Workflow permissions**, choose **Read and write permissions** and click **Save**.

### 2. Run the first data check

1. Open the **Actions** tab. If GitHub asks, click **I understand my workflows, go ahead and enable them**.
2. Click **Weekly tax data update → Run workflow → Run workflow**.
3. Wait about 2–5 minutes for a green check. The run downloads Minnesota's official files, validates them, and saves the processed data in the `data/` folder.

If the run shows a red ✗, open it and read the **Check Minnesota for new tax data** step. See Troubleshooting below.

### 3. Connect Netlify

1. In Netlify, click **Add new project → Import an existing project → GitHub**, and pick `mn-sales-tax-lookup`.
2. Leave the build settings as Netlify fills them in. The included `netlify.toml` already sets them.
3. Click **Deploy**. Your app's address appears at the top of the project page, for example `https://your-name.netlify.app`.

From now on, the weekly check commits once a week, and Netlify publishes each commit automatically. That's about 4–5 deploys a month, well inside Netlify's free plan.

> **Prefer GitHub Pages instead of Netlify?** Skip step 3. In GitHub, go to **Settings → Secrets and variables → Actions → Variables**, add a variable named `DEPLOY_TO_GITHUB_PAGES` with the value `true`, set **Settings → Pages → Source** to **GitHub Actions**, then run the workflow again. The app will be at `https://<your-username>.github.io/mn-sales-tax-lookup/`.

### 4. Add it to phones

- **iPhone / iPad (Safari):** open the link, tap **Share → Add to Home Screen**.
- **Android (Chrome):** open the link, tap **⋮ → Add to Home screen** (or **Install app**).

Open it once while online so the data saves to the device for offline use.

### 5. Verify against the official calculator (recommended before first use)

Check a handful of locations against the [MN Sales Tax Rate Calculator](https://www.revenue.state.mn.us/sales-tax-rate-calculator) by looking up the same address in both. Include:

- A Minneapolis downtown address (city + county + metro taxes)
- An address in a regional center with a city tax (for example Rochester, Duluth, St. Cloud or Mankato)
- A rural township address with no city tax
- An address near a city limit, where one 5-digit ZIP holds more than one rate. The app should ask for ZIP+4, and the ZIP+4 result should match the calculator.

Repeat this check briefly after each quarterly change (January 1, April 1, July 1, October 1).

---

## How automatic updates work

Every Monday morning, the workflow in `.github/workflows/update-and-deploy.yml`:

1. Runs the automated tests.
2. Looks for Minnesota's newest rate and boundary files and downloads any new quarter's files. Minnesota posts them about a month before they take effect, so a weekly check catches them in plenty of time.
3. Parses and validates them (state rate present and plausible, all rates in range, enough Minnesota ZIP codes, valid dates, no conflicting overlaps). **If anything fails, the new files are rejected and the last validated data stays in place.**
4. Saves the converted data under `data/datasets/<quarter>-<posted date>/` and keeps the last 8 quarters for historical lookups.
5. Records the check in `data/status.json` and commits, which publishes the site.

New rates switch on by themselves on their effective date (for example January 1). No deploy is needed that day, because the app reads the date of every record.

The app shows a warning banner when:

- the last check failed,
- data hasn't been verified for more than 9 days (the weekly job missed a run),
- no data file for the current quarter has been loaded, or
- the device is offline (it then uses the data saved on the device).

You can run a check any time from **Actions → Weekly tax data update → Run workflow**.

## Files

```
index.html, styles.css, app.js   App screen and behavior
lookup.js                        Lookup rules (shared with the tests)
sw.js                            Service worker (offline support)
manifest.webmanifest, icons/     Home-screen install
scripts/update_data.py           Weekly download → validate → convert
scripts/mntax.py                 Official file parser, validator, converter
scripts/inspect_spreadsheet.py   Optional: print the MN spreadsheet's structure
tests/                           Automated tests (fictional fixture data only)
netlify.toml                     Netlify build and caching settings
data/                            Generated data (written by the workflow)
.github/workflows/               Weekly update, and test runs
```

### Run locally (optional)

```bash
pip install openpyxl
python3 -m unittest discover -s tests        # pipeline tests
node --test tests/lookup.test.mjs            # lookup tests
python3 scripts/update_data.py               # fetch real data into data/
python3 -m http.server 8000                  # open http://localhost:8000
```

To process files you downloaded yourself:
`python3 scripts/update_data.py --boundary MNB2027Q1NOV20.zip --rate MNR2027Q1NOV20.zip`

The test fixtures in `tests/` are clearly fictional (for example, a made-up 5% state rate and jurisdiction "Testville") and are never published.

---

## Troubleshooting

| Problem | Fix |
|---|---|
| App says "No official tax data has been loaded yet" | Run step 2, then check the workflow log. |
| Workflow fails at **Save new data** with a permission error | Settings → Actions → General → **Read and write permissions**. |
| Site didn't update after a check | In Netlify, open **Deploys** and confirm the latest commit deployed. On GitHub Pages, Settings → Pages → Source must be **GitHub Actions**. |
| "Latest automatic check failed" banner | Open the latest run on the Actions tab. If Minnesota changed its file format, the log says which check failed. The app keeps serving the last good data in the meantime. |
| Phone shows an old version | Close and reopen the app. It always tries the network first. |

## Limits

- ZIP codes are a mail-delivery convenience, not tax boundaries. When a ZIP or ZIP+4 can't be resolved reliably, the app sends you to the official address calculator instead of guessing.
- Only general sales and use taxes are shown. Special taxes are excluded.
- This tool helps you look up published rates. It isn't tax advice. The Minnesota Department of Revenue's calculator is the final word for a specific address.
