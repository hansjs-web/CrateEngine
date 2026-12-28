# ◉ CrateEngine

**CrateEngine** is a local, privacy-first, multi-platform music recommendation studio and 24-D audio waveform analyzer for **macOS** and **Windows PC** (with optional home Wi-Fi access for **iPad** and **iPhone**).

Instead of trapping your musical taste inside one streaming subscription's black-box algorithm, CrateEngine unifies your favorite artists and listening history across **Apple Music**, **Spotify**, and **YouTube Music**, clusters your taste dynamically into custom **Sonic Lanes** across *any* genre of music, and analyzes actual 30-second audio waveforms (STFT Harmonic-Percussive Separation) on your own machine.

---

## ✨ Key Features

- **Play on Day 1 (60-Second Setup) + Drop-In History Anytime:**
  - Pick **5–15+ favorite artists** (and optional artists to avoid) across *any* musical genres to start discovering immediately—then layer in Apple Music, Spotify, or YouTube Music exports whenever you want without losing a single rating.
- **Dynamic, Genre-Agnostic Sonic Lanes:**
  - Automatically discovers **3–7 custom Sonic Lanes** tailored to your taste (Hip-Hop, Indie, R&B/Soul, Electronic, Country/Americana, Pop, Jazz, Latin/Global, Classic Rock, Metal, Classical) with automatic graph sub-splitting when you specialize deeply in one genre—plus a **Cross-Lane Purity Gate** so genres never bleed into each other.
- **24-D Audio Waveform & Vocal/Melody DSP:**
  - Extracts *Vocal Smoothness vs. Grit*, *12-Semitone Melodic Richness*, *Register Brightness*, *Tempo & Groove Pocket*, *Sonic Punch / Heaviness*, and *Dynamic Contrast* locally (`CoreAudio` on Mac; `miniaudio` / `ffmpeg` on Windows & Linux).
- **3-Tier Surgical Feedback (`👍 Like | +▾`, `🔄 Swap`, `👎 ▾`):**
  - **Explicit Reasons (`1.80x` targeted / `0.0x` incidental):** Disliking a vocalist touches `0` sonic traits; disliking *"Too Pop / Commercial"* never penalizes a track's strong melody; liking only *"Instrumentation / riffs"* gives `0` credit to incidental harsh vocals.
  - **General Votes (`0.55x` broad):** One-click likes/passes update the full 24-D sound profile.
  - **Zero-Penalty `🔄 Swap Song`:** Skips an unrepresentative intro, live cut, or off-vibe track with `0%` penalty and loads that artist's next best studio song in place.
- **Full-Song Hybrid Player + Analytics Lab:**
  - Streams full-length songs via official YouTube IFrame playback (with automatic 30s Apple/Deezer `.m4a`/`.mp3` fallback), tracks analytics-only listening duration, separates **Overall vs. Familiar vs. Unfamiliar Approval Rates**, and includes a 1-click **iPad / Home Wi-Fi QR Code** modal.

---

## 🚀 Quick Start — Pick Your Lane

> **Requirement:** Python **3.10+** installed ([macOS installer](https://www.python.org/downloads/macos/) · [Windows installer](https://www.python.org/downloads/windows/) — on Windows, check **"Add python.exe to PATH"** during installation).

### 🍎 Mac Lane
1. Clone or download & unzip this repository.
2. Double-click **`Start-Mac.command`**.
   - *(If macOS Gatekeeper asks to confirm opening a downloaded script, right-click `Start-Mac.command` → **Open**, or run `./Start-Mac.command` in Terminal.)*
3. On first launch it automatically creates `.venv`, installs dependencies, and opens **`http://127.0.0.1:8765`** in your browser.
4. **Importing Apple Music on Mac (Zero XML needed):** In **➕ Setup & Sources**, click **` Import Local Mac Apple Music`** and click **Allow** when macOS asks for permission to read `Music.app`.

### 🪟 Windows PC Lane
1. Clone or download & unzip this repository.
2. Double-click **`Start-Windows.bat`**.
3. On first launch it automatically creates `.venv`, installs dependencies (including `miniaudio` so **no manual `ffmpeg` install is needed**), and opens **`http://127.0.0.1:8765`** in your browser.
4. **Importing Apple Music / iTunes on Windows:**
   - Open **Apple Music** or **iTunes** on Windows → click **☰ Menu (or File) → Library → Export Library…** → save `Library.xml` → drag `Library.xml` directly into the Apple Music box in **➕ Setup & Sources**.

---

## 📥 Step-by-Step Streaming Import Guide (Optional — Combine Any or All)

You do **not** need to wait on streaming exports to use CrateEngine—start with **Option 1 (Instant Artist Setup)** or **Instant Public Spotify Playlists** right away, and drop in archives later!

### 1. Spotify (Instant Playlists *or* Full Archive)
- **Instant (10 seconds):** Open any **Public** playlist you love in Spotify → click **`•••` → Share → Copy link to playlist** → paste into the Spotify card in **➕ Setup & Sources**. Repeat for 2–5 favorite playlists.
- **Full Streaming History:**
  1. Go to [spotify.com/account/privacy](https://www.spotify.com/account/privacy/).
  2. Request **Account Data** (arrives in 1–3 days) or **Extended Streaming History**.
  3. When Spotify emails your download link, save the `.zip` file and **drag the `.zip` directly into CrateEngine** (no need to unzip).

### 2. YouTube & YouTube Music (Google Takeout)
1. Go to [takeout.google.com](https://takeout.google.com/) and click **Deselect all**.
2. Scroll to the bottom and check **YouTube and YouTube Music**.
3. Click **All YouTube data included** → uncheck **`videos`** (your own video uploads) so **only `history` and `playlists`** are selected (this keeps the download tiny and fast!).
4. Click **Next step → Create export**, download the `.zip` when ready, and **drag the `.zip` directly into CrateEngine**.

### 3. Using CrateEngine on Your iPad or iPhone (Home Wi-Fi)
CrateEngine is private to your computer until you say otherwise. While it is running on your Mac or PC, click **`📱 iPad / Wi-Fi`** in the top-right bar, choose **Turn on iPad access**, and scan the QR code with your iPad/iPhone camera. The code pairs that device, so you only scan once. **New code** signs every device out, and **Turn off access** closes the door completely. *(Windows may ask you to allow Python through the firewall the first time.)* In Safari, tap **Share → Add to Home Screen** for a full-screen touch app synced live to your computer.

---

## 🧪 Sharing Beta Feedback

After rating 20+ songs, open **`📊 Analytics & Lab`** and click **`⬇ Export Beta Feedback (.md)`**. This downloads a compact, privacy-safe summary of aggregate engine accuracy, chronological swap-rescue rate, listening-duration averages, and UI button usage (with **zero** raw song history or personal file paths) that you can share as feedback.

---

## 🔒 Privacy

100% of your database (`data/taste.db`), imported archives (`data/`), and audio waveform vectors stay locally on your computer and are ignored by `.gitignore` so personal listening data is never committed to Git.

To find music, CrateEngine sends artist names, song titles, and YouTube video IDs to Deezer, Apple, and YouTube. It never sends your play counts, ratings, or imported files.

iPad access is for a home network you trust: devices need your access code, but the connection itself is not encrypted.

---

## 🛠 Running the Tests

`./.venv/bin/python -m unittest` (Windows: `.venv\Scripts\python -m unittest`)
