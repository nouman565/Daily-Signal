# The Daily Signal — Free Pakistan & Global Daily Briefing PWA

A zero-noise, 100% free daily newsfeed PWA covering **Pakistan (English)**, **World**, **Economy**, **Science**, and your personal beat (**AI, Startups, Finance, Big Innovations, and Unique Ideas**).

## Features
- **Two-Layer Briefing:**
  - **Main News:** Pakistan, World & Geopolitics, Economy & Markets, Science & Climate.
  - **My Beat:** AI & Agents, Startups & Venture, Finance & Fintech, Big Innovations & Future, Unique Ideas & Builders.
- **60-Second Executive Brief** + **Idea & Innovation Spotlight** at the top of each edition.
- **Detailed Short Summaries:** Uses the free **Gemini API** (when `GEMINI_API_KEY` is set) for factual, detail-rich summaries, with automatic fallback to cleaned RSS excerpts.
- **Story Clustering:** Groups duplicate stories across multiple outlets into one card (`Covered by N sources`).
- **Personalization:** Toggle sectors, add watchlist keywords (highlighted with `★`), mute unwanted keywords, bookmark stories, and track your daily reading progress.
- **Installable Offline PWA:** Works on Android, iOS, and desktop with dark/light mode.

## Run Locally
```bash
python scripts/fetch_news.py
python -m http.server 8000
```
Then open `http://localhost:8000` in your browser.

## Free Hosting Setup (Netlify + `news.increify.com` + Twice-Daily Auto-Updates)
1. Push this folder to a **GitHub** repository (e.g., `daily-signal`) on branch `main`.
2. In **Netlify**, click **Add new site → Import an existing project → GitHub**, select your repo, and deploy (`netlify.toml` is already configured with `publish = "."` and zero build command).
3. In Netlify **Site configuration → Domain management → Add a domain**, enter `news.increify.com`. Since `increify.com` is already on Netlify, Netlify will configure the DNS and free HTTPS automatically.
4. *(Optional, for AI summaries)* Get a free API key from **Google AI Studio**, then in your GitHub repo go to **Settings → Secrets and variables → Actions → New repository secret**, name it `GEMINI_API_KEY`, and paste your key.
5. In GitHub, go to **Actions → Daily Briefing Update → Run workflow** to test the updater. Every time it commits a fresh `data/edition.json` (at **7:00 AM** and **7:00 PM PKT**), Netlify automatically deploys the new edition in seconds.
6. Open `https://news.increify.com` on your phone and tap **"Add to Home Screen"** to install it as an app.

## Customize Feeds
Edit `config/feeds.json` to add or remove RSS feeds, change `maxItems`, or add new sectors.
