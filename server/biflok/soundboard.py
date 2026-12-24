"""Find a bundled recording for a short request to hear an animal."""

import difflib
from functools import lru_cache
import json
import os
from pathlib import Path
import re

from .env_aliases import resolve_setting

ASSET_PATH = Path("assets/animal-sounds")
SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
ANIMAL = r"(?:an? |the |some |en |et )?(?P<animal>[a-zæøå][a-zæøå -]{0,55}?)"
QUESTIONS = (
    re.compile(rf"what (?:kind of )?(?:sounds?|noises?) (?:does|do) {ANIMAL} make"),
    re.compile(rf"what (?:does|do) {ANIMAL} (?:say|sound like)"),
    re.compile(rf"how (?:does|do) {ANIMAL} sound"),
    re.compile(rf"(?:play|make) (?:me )?{ANIMAL} (?:sounds?|noises?)"),
    re.compile(rf"(?:play|make) (?:me )?(?:the )?sounds? of {ANIMAL}"),
    re.compile(rf"(?:can|could) (?:i|we) hear (?:the sound of )?{ANIMAL}"),
    re.compile(rf"(?:hvordan lyder|hvad siger) {ANIMAL}"),
    re.compile(rf"afspil lyden af {ANIMAL}"),
    re.compile(rf"{ANIMAL} (?:sounds?|noises?)"),
    re.compile(rf"(?:the )?sounds? of {ANIMAL}"),
)
ALIASES = {
    "african gray parrot": "african-grey-parrot", "african grey parrot": "african-grey-parrot",
    "american robin": "robin", "ape": "chimpanzee", "bald eagle": "eagle", "bird": "songbird",
    "budgie": "budgerigar", "buffalo": "bison", "bull": "cow", "bumble bee": "bumblebee", "bunnies": "rabbit",
    "bunny": "rabbit", "canada goose": "goose", "canadian goose": "goose", "cattle": "cow", "chick": "chicken",
    "chime": "clock-chime", "cockerel": "rooster", "cock-a-doodle-doo": "rooster", "dial up": "dial-up-modem",
    "door bell": "doorbell", "dove": "pigeon", "duckling": "duck", "falcon": "peregrine-falcon",
    "fire truck": "fire-engine", "firetruck": "fire-engine", "gator": "alligator", "geese": "goose",
    "gibbon": "monkey", "gnu": "wildebeest", "grey seal": "gray-seal", "grizzly": "bear", "grizzly bear": "bear",
    "harbour porpoise": "harbor-porpoise", "hen": "chicken", "hippopotamus": "hippo", "hover board": "hoverboard",
    "howler": "howler-monkey", "humming bird": "hummingbird", "humpback": "whale", "humpback whale": "whale",
    "jet pack": "jetpack", "killer whale": "orca", "kitty": "cat", "kitten": "cat", "lamb": "sheep",
    "little pig": "pig", "loch ness monster": "sea-monster", "mice": "mouse", "modem": "dial-up-modem",
    "nessie": "sea-monster", "one up": "powerup", "1 up": "powerup", "panda": "bear", "panther": "jaguar",
    "parakeet": "budgerigar", "people": "human", "phone": "telephone", "piglet": "pig", "pony": "horse",
    "power up": "powerup", "puppies": "dog", "puppy": "dog", "ram": "sheep", "rattlesnake": "snake",
    "roe deer": "deer", "sasquatch": "bigfoot", "abominable snowman": "yeti", "sea gull": "seagull",
    "sea lion": "sea-lion", "space ship": "spaceship", "t rex": "dinosaur", "t-rex": "dinosaur", "trex": "dinosaur",
    "turtle": "tortoise", "tyrannosaurus": "dinosaur", "tyrannosaurus rex": "dinosaur", "ufo": "spaceship",
    "weasel": "otter", "wolverine": "otter", "wood pecker": "woodpecker", "wolves": "wolf",
    "and": "duck", "bi": "bee", "drage": "dragon", "elefant": "elephant", "enhjørning": "unicorn",
    "frø": "frog", "fugl": "songbird", "får": "sheep", "gris": "pig", "hane": "rooster",
    "hest": "horse", "hund": "dog", "høne": "chicken", "kat": "cat", "ko": "cow",
    "løve": "lion", "menneske": "human", "mus": "mouse", "næsehorn": "rhino", "robot": "robot",
    "spøgelse": "ghost", "tiger": "tiger", "trold": "troll", "ugle": "owl", "ulv": "wolf", "æsel": "donkey",
}
FILLER = re.compile(r"^(?:(?:hey|okay|ok) (?:nabu|biflok)[, ]+)?(?:(?:can|could) you )?(?:please )?")


@lru_cache(maxsize=2)
def available(root: Path) -> frozenset[str]:
    path = root / ASSET_PATH
    try:
        credits = json.loads((path / "credits.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return frozenset()
    return frozenset(slug for slug in credits if SLUG.fullmatch(slug) and (path / f"{slug}.mp3").is_file())


def _variants(name: str) -> tuple[str, ...]:
    singular = name.removesuffix("s")
    if name.endswith(("ches", "shes", "xes", "sses", "zzes")):
        singular = name[:-2]
    return (name, singular)


def _slug(name: str) -> str:
    return ALIASES.get(name, name.replace(" ", "-"))


def _resolve(name: str, clips: frozenset[str]) -> str | None:
    for variant in _variants(name):
        slug = _slug(variant)
        if slug in clips:
            return slug
    return None


@lru_cache(maxsize=2)
def _known_names(clips: frozenset[str]) -> tuple[str, ...]:
    return tuple(sorted(set(ALIASES) | {slug.replace("-", " ") for slug in clips}))


def asset_root() -> Path:
    root = Path(resolve_setting(os.environ, "WEB_ROOT", "/app/web") or ".")
    if (root / ASSET_PATH).is_dir():
        return root
    return Path(__file__).resolve().parents[2] / "web/public"


def intro_text(slug: str) -> str:
    """The spoken introduction the agent says before playing a clip."""
    name = slug.replace("-", " ")
    # "an" before a vowel *sound*, not just a vowel letter. Words starting with
    # "eu" or "uni" (european, unicorn) begin with a consonant "yoo" sound.
    yoo_sound = name.startswith(("eu", "uni"))
    article = "a" if yoo_sound or not name or name[0] not in "aeiou" else "an"
    return f"This is {article} {name}."


def find_clip(text: str) -> str | None:
    clips = available(asset_root())
    spoken = " ".join(text.casefold().strip().rstrip("?.!").split())
    spoken = FILLER.sub("", spoken).removesuffix(" please").removesuffix(" tak").rstrip(",")
    for question in QUESTIONS:
        if not (match := question.fullmatch(spoken)):
            continue
        animal = match["animal"].strip()
        if (slug := _resolve(animal, clips)) is not None:
            return slug
        # One tolerated typo, so "grizzley bear" still finds the bear.
        for guess in difflib.get_close_matches(animal, _known_names(clips), n=1, cutoff=0.86):
            if (slug := _resolve(guess, clips)) is not None:
                return slug
    return None
