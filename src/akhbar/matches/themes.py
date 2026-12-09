"""One look per competition. Colours only: no official competition logos."""

THEMES = {
    # La Liga: the original look. Night navy, red breaking-news banner.
    "esp.1": {
        "label": "La Liga",
        "bg": "#0b0f1c", "accent": "#e10600", "accent_ink": "#ffffff", "tag_bg": "#ffffff", "tag_ink": "#e10600",
        "chip_edge": "#e10600", "comp_bg": "#ffffff", "comp_ink": "#0b0f1c",
        "num_bg": "#0b0f1c", "dash": "#e10600", "pattern": "",
        "home_bar": "#e10600", "away_bar": "#ffffff",
    },
    # Premier League: deep purple, neon green banner, hot pink details.
    "eng.1": {
        "label": "Premier League",
        "bg": "#24002a", "accent": "#00ff85", "accent_ink": "#24002a", "tag_bg": "#24002a", "tag_ink": "#00ff85",
        "chip_edge": "#ff2882", "comp_bg": "#00ff85", "comp_ink": "#24002a",
        "num_bg": "#24002a", "dash": "#ff2882", "pattern": "stripes",
        "home_bar": "#00ff85", "away_bar": "#ff2882",
    },
    # Champions League: midnight navy and silver, star field.
    "uefa.champions": {
        "label": "Champions League",
        "bg": "#020a2b", "accent": "#e8ecf5", "accent_ink": "#020a2b", "tag_bg": "#1f5bff", "tag_ink": "#ffffff",
        "chip_edge": "#7fa6ff", "comp_bg": "#020a2b", "comp_ink": "#e8ecf5",
        "num_bg": "#020a2b", "dash": "#7fa6ff", "pattern": "stars",
        "home_bar": "#3d7bff", "away_bar": "#e8ecf5",
    },
}


# FPL cards: the same night-navy look, green for buy and red for sell.
FPL = {
    "label": "Fantasy Premier League",
    "bg": "#0b0f1c", "buy": "#00e08a", "buy_ink": "#062014", "sell": "#ff3b5c", "sell_ink": "#ffffff",
    "comp_bg": "#ffffff", "comp_ink": "#0b0f1c", "chip_edge": "#00e08a",
}


def theme_for(league: str) -> dict:
    return THEMES.get(league, THEMES["esp.1"])
