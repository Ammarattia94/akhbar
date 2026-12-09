# AKHBAR

An Instagram bot that posts 4 times a day, fully automatically and for free:

- **3 × Premier League news:** picks the most widely reported new story from BBC Sport, Sky Sports and ESPN, has Claude summarise it from those reports only, and renders a branded card.
- **1 × FPL analysis:** pulls the official Fantasy Premier League data and projects points over the next 4 gameweeks from form, xGI, minutes, availability and fixture difficulty. It posts a carousel: transfers in, players to sell, differentials, fixture ticker and price-change watch.

It runs on GitHub Actions and serves the images from GitHub Pages. It posts through the official Instagram Graph API and writes captions with Claude Code on your Claude subscription.

**Setup:** see [docs/SETUP.md](docs/SETUP.md).

```
src/akhbar/
  news/      fetch RSS feeds, pick and de-duplicate stories
  fpl/       FPL API + projection model + slide data
  writer.py  Claude Code (headless) captions, with template fallback
  render/    HTML templates -> 1080x1350 JPEG via Chromium
  publish/   Instagram Graph API (single image + carousel)
config.yaml  brand, hashtags, feeds, FPL settings
state/       memory of what has been posted (committed by the bot)
```
