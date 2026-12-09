# Setup guide

You do these steps once. After that the bot posts by itself, 4 times a day.
Total cost: **$0**. The bot uses free GitHub hosting and the free Instagram API, and it writes captions using your Claude subscription.

> Meta changes its developer-site wording often. If a button name below doesn't match exactly, look for the closest equivalent.

---

## 1. Make the Instagram account a professional account

Instagram app → **Settings → Account type and tools → Switch to professional account**, then pick **Creator** or **Business**. It's free and takes a minute.

## 2. Get an Instagram access token

This uses **Instagram Login**: no Facebook Page, nothing linked to Facebook, and the bot only ever posts to Instagram.
The only Facebook-branded step is signing in to Meta's developer site to create the app.

1. Go to <https://developers.facebook.com/apps> → **Create App**.
2. Use case: **"Manage messaging & content on Instagram"** (or **Other** if you don't see it). App type: **Business**.
3. In the app dashboard open **Instagram → API setup with Instagram login**.
4. Under **Generate access tokens**, click **Add account** and log in with the Instagram account (it must be professional and public). Click **Save**.
5. Click **Generate token** next to the account and copy it. It starts with `IGAA…` and lasts 60 days. The weekly token workflow renews it automatically (see step 4, `GH_PAT`).
   Permissions needed: `instagram_business_basic` and `instagram_business_content_publish`. You don't need App Review to post to your own account.
6. Get the user ID by opening this in a browser:
   `https://graph.instagram.com/me?fields=user_id,username&access_token=YOUR_TOKEN`
   Copy the **`user_id`** value (not `id`). That is your `IG_USER_ID`.

## 3. Get the Claude token (uses your subscription, not the paid API)

On your computer, in a terminal:

```
claude setup-token
```

Log in when it asks, then copy the token it prints (valid for about a year). Each post uses one short Claude request, which counts toward your plan's usage.
If Claude ever fails (usage limit reached, token expired), the bot still posts, using a plain template caption instead.

## 4. Put the project on GitHub

1. Create a **public** repository on <https://github.com/new>, for example `akhbar`. Public is what makes GitHub Pages free. Your tokens stay hidden as secrets.
2. Push this folder to it:
   ```
   git init -b main
   git add .
   git commit -m "AKHBAR bot"
   git remote add origin https://github.com/YOUR_NAME/akhbar.git
   git push -u origin main
   ```
3. **Settings → Secrets and variables → Actions → New repository secret**, add:

   | Secret | Value |
   |---|---|
   | `IG_USER_ID` | Instagram user ID from step 2 |
   | `IG_ACCESS_TOKEN` | access token from step 2 |
   | `CLAUDE_CODE_OAUTH_TOKEN` | token from step 3 |
   | `GH_PAT` | *(Option A only)* a fine-grained GitHub token for this repo with **Secrets: Read and write**, made at <https://github.com/settings/personal-access-tokens>. It lets the weekly workflow save the renewed Instagram token. |

4. **Settings → Pages → Build and deployment → Source: GitHub Actions.**

## 5. Make it yours

Edit `config.yaml`:
- `brand.handle`: your Instagram handle (it's printed on every image)
- `brand.name`, `brand.colors`: name and colours
- `hashtags`, `news.feeds`, posting rules: change them if you like

To change the posting times, edit the `cron` lines at the top of `.github/workflows/post.yml`. Times are in UTC.

## 6. Test, then go live

1. **Actions → Post to Instagram → Run workflow**: choose slot `news`, keep **dry run** ticked. When it finishes, open the run and download the **post** artifact to see the image and `out/caption.txt`. Do the same for `fpl`.
2. **Actions → Instagram token check → Run workflow**. It should end with `token OK for @yourhandle`.
3. Run **Post to Instagram** again with **dry run unticked** and check the post appears on Instagram.

That's it. From then on the scheduled runs post automatically:

| UTC time | Post |
|---|---|
| 07:30 | News |
| 12:30 | News |
| 17:30 | News |
| 19:00 | FPL carousel. Within 48h of a deadline it's "Transfer Targets"; otherwise it rotates between fixture ticker, differentials and price watch |

## What happens when…

- **No new Premier League story:** that news slot is skipped. Nothing is posted rather than filler.
- **Between seasons or in a break with no upcoming gameweek:** the FPL slot is skipped.
- **Something fails:** the run fails and GitHub emails you. The next slot tries again as normal.
- **The repo goes quiet:** it never does. Every post commits `state/posted.json`, which also stops GitHub from pausing the schedule.

## Running locally (optional)

```
python -m venv .venv
.venv\Scripts\pip install -r requirements-dev.txt
.venv\Scripts\python -m playwright install chromium
set PYTHONPATH=src
.venv\Scripts\python -m akhbar build --slot news
.venv\Scripts\python -m akhbar build --slot fpl --force
.venv\Scripts\python -m pytest
```

Images go to `site/<run-id>/` and the caption to `out/caption.txt`. Set `AKHBAR_NO_AI=1` to skip Claude.
