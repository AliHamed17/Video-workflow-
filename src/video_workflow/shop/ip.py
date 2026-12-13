"""A fast local screen for trademark / copyright trouble before anything is designed or listed.

It is deliberately blunt: a word on this list never reaches a product. The AI reviewer (agents/merch.py)
catches subtler risks (a lyric, a slogan someone owns); this list catches the obvious ones for free.
Print-on-demand shops and marketplaces suspend accounts for repeat IP takedowns, so this errs on the side
of blocking.
"""

from __future__ import annotations

import re

# Brands, franchises, characters, leagues and agencies whose names / logos are actively enforced on merch.
BLOCKLIST: tuple[str, ...] = (
    # entertainment franchises and characters
    "disney", "pixar", "marvel", "avengers", "spider-man", "spiderman", "batman", "superman", "dc comics",
    "star wars", "jedi", "sith", "mandalorian", "yoda", "harry potter", "hogwarts", "pokemon", "pokémon",
    "pikachu", "nintendo", "super mario", "zelda", "sonic the hedgehog", "minecraft", "fortnite", "roblox", "barbie",
    "hello kitty", "sanrio", "snoopy", "looney tunes", "bugs bunny", "scooby", "simpsons",
    "spongebob", "paw patrol", "peppa pig", "bluey", "disney frozen", "mickey mouse", "minnie mouse",
    "winnie the pooh",
    "lord of the rings", "hobbit", "game of thrones", "stranger things", "friends tv", "the office",
    "grinch", "dr seuss", "dr. seuss", "rudolph", "sesame street", "muppets", "transformers", "lego",
    "hot wheels", "care bears", "my little pony", "teenage mutant", "ninja turtles", "power rangers",
    "studio ghibli", "totoro", "naruto", "one piece", "dragon ball", "attack on titan", "jujutsu",
    "demon slayer", "anime logo", "star trek", "doctor who", "jurassic park", "ghostbusters", "hunger games",
    "twilight saga", "squid game", "wednesday addams", "addams family", "taylor swift", "swiftie", "eras tour",
    # sports leagues and teams' marks
    "nfl", "nba", "mlb", "nhl", "fifa", "uefa", "olympic", "olympics", "super bowl", "world cup",
    "premier league", "la liga", "march madness", "final four", "wimbledon", "ncaa",
    # brands
    "nike", "just do it", "adidas", "puma", "under armour", "supreme", "gucci", "louis vuitton", "chanel",
    "prada", "versace", "balenciaga", "coca-cola", "coca cola", "pepsi", "starbucks", "mcdonald", "apple inc",
    "iphone", "ipad", "macbook", "google", "youtube", "tiktok", "instagram", "facebook", "meta platforms",
    "whatsapp", "tesla", "spacex", "ferrari", "lamborghini", "porsche", "bmw", "mercedes-benz",
    "harley-davidson", "jeep", "red bull", "monster energy", "playstation", "xbox", "netflix", "spotify", "amazon prime",
    "chatgpt", "openai", "nasa", "nasa logo", "esa logo", "jeopardy", "monopoly", "rubik",
    # protected phrases that get listings removed
    "keep calm and carry on", "this girl can", "let's go brandon", "lets go brandon", "make america great",
)

# Never on a product, whatever the trend says.
UNSAFE: tuple[str, ...] = (
    "nazi", "swastika", "kkk", "white power", "isis", "terrorist", "kill all", "rape", "pedo", "nsfw", "porn",
    "cocaine", "heroin", "meth", "suicide", "self harm", "cure cancer", "covid cure", "vaccine kills",
)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s'&.-]", " ", text.lower())).strip()


def screen(*texts: str, extra: list[str] | None = None) -> list[str]:
    """The protected or unsafe terms found in any of the texts (whole words / phrases), [] when clean."""
    blob = f" {_norm(' '.join(t for t in texts if t))} "
    found: list[str] = []
    for term in (*BLOCKLIST, *UNSAFE, *(t.lower() for t in (extra or []) if t.strip())):
        needle = _norm(term)
        if needle and re.search(rf"(?<![\w]){re.escape(needle)}(?![\w])", blob) and term not in found:
            found.append(term)
    return found


def idea_texts(idea) -> list[str]:
    """Every customer-facing string of a TeeIdea / PrintIdea."""
    parts = [idea.title, idea.description, *idea.tags]
    for attr in ("slogan", "subline", "text"):
        if getattr(idea, attr, None):
            parts.append(getattr(idea, attr))
    return parts
