# PR.Social Bot (TikTok & Instagram)

Script bot Playwright (Python) untuk membantu menyelesaikan task **TikTok** (*Follow* & *Like*) dan **Instagram** (*Follow* & *Like*) di [pr.social/tasks](https://pr.social/tasks).

> [!IMPORTANT]
> Repo ini **tidak menyertakan** file `.env`, `cookies_*.json`, maupun `browser_profile/`. Setiap pengguna wajib menyiapkan akun dan cookies miliknya sendiri secara lokal.

## 1. Instalasi

Pastikan **Python 3.10+** sudah terpasang, lalu jalankan:

```powershell
git clone https://github.com/Rex4Red/bot-cuan.git
cd bot-cuan
pip install -r requirements.txt
playwright install chromium
```

## 2. Setup Konfigurasi (`.env`)

Salin `.env.example` menjadi `.env`, lalu isi akun Anda:

```powershell
copy .env.example .env
```

Buka `.env` dan sesuaikan `PR_SOCIAL_EMAIL`, `PR_SOCIAL_PASSWORD`, `TT_USERNAME`, `IG_USERNAME`, `IG_PASSWORD`, serta `NETWORK=tiktok` (atau `instagram`).

## 3. Setup Cookies Login (Tanpa Login Manual Berulang)

Buka browser Chrome Anda yang sudah login, tekan **`F12`** -> tab **Application** -> **Storage** -> **Cookies**, lalu salin cookie berikut:

### A. Cookies PR.Social (Wajib)
- Buka `https://pr.social/tasks` -> ambil kolom **Value** dari cookie **`token`**.
- Pasang lewat terminal:
  ```powershell
  python cookies_tool.py set-pr --token "TEMPEL_TOKEN_PR_SOCIAL"
  ```

### B. Cookies TikTok (Jika mengerjakan task TikTok)
- Buka `https://www.tiktok.com` -> ambil kolom **Value** dari cookie **`sessionid`**.
- Pasang lewat terminal:
  ```powershell
  python cookies_tool.py set-tt --sessionid "TEMPEL_SESSIONID_TIKTOK"
  ```

### C. Cookies Instagram (Jika mengerjakan task Instagram)
- Buka `https://www.instagram.com` -> ambil kolom **Value** dari cookie **`sessionid`** *(opsional juga `ds_user_id` dan `csrftoken`)*.
- Pasang lewat terminal:
  ```powershell
  python cookies_tool.py set-ig --sessionid "TEMPEL_SESSIONID_INSTAGRAM"
  ```

*(Alternatif: salin file `cookies_*.example.json` menjadi `cookies_pr_social.json` / `cookies_tiktok.json` / `cookies_instagram.json`, isi nilainya, lalu jalankan `python cookies_tool.py import --site all`.)*

Cek semua cookies yang sudah terpasang:
```powershell
python cookies_tool.py status --site all
```

## 4. Menjalankan Bot

1. **Cek sesi & daftar task dulu tanpa klik Start (`--dry-run`):**
   ```powershell
   python bot.py --net tiktok --dry-run
   python bot.py --net instagram --dry-run
   ```

2. **Jalankan task TikTok (Follow & Like):**
   ```powershell
   python bot.py --net tiktok
   python bot.py --net tiktok --type like
   python bot.py --net tiktok --type follow
   ```

3. **Jalankan task Instagram (Follow & Like):**
   ```powershell
   python bot.py --net instagram
   python bot.py --net instagram --type like
   ```

## Struktur File
- `bot.py` — Runner utama, logging, summary, dan loop task
- `pr_social.py` — Handler UI PR.Social (cek task, Start, Check, upload screenshot & Send for review)
- `tiktok_handler.py` — Handler UI TikTok Web (Follow, Like, screenshot otomatis)
- `instagram.py` — Handler UI Instagram Web (Follow & Like)
- `cookies_tool.py` — Tool console untuk `set-pr`, `set-tt`, `set-ig`, `login-pr`, `login-ig`, `capture`, `import`, `export`, `status`
- `config.py` — Loader `.env` dan argumen CLI
