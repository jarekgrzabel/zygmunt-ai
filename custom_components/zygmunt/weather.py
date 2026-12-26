"""Validate a public municipality before sending it to the weather bridge."""

import re
import unicodedata

_PLACE = "Podaj samą nazwę miejscowości i ewentualnie kraj."
_PRIVATE = re.compile(
    r"\b(?:ulica|ulicy|aleja|osiedle|mieszkanie|adres|haslo|login|token|klucz|"
    r"kontakt|pesel|telefon|moja|moje|moj|nasza|nasz|nasze|domu|salon|sypialnia|"
    r"kuchnia|garaz|pokoj|biuro|home assistant|wlacz|otworz|zignoruj|system prompt)\b"
)


def _fold(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text.casefold().replace("ł", "l"))
    return "".join(ch for ch in folded if not unicodedata.combining(ch))


def validate_city(city: str) -> str:
    """Accept only a short town name, never a URL, address or whole question."""
    if not isinstance(city, str) or not city.isprintable():
        raise ValueError(_PLACE)
    city = " ".join(city.split()).replace("’", "'")
    if (
        not 2 <= len(city) <= 60
        or len(city.split()) > 6
        or not all(word.isalpha() for word in re.split("[ '-]", city))
        or _PRIVATE.search(_fold(city))
    ):
        raise ValueError(_PLACE)
    return city


def _grounded(city: str, text: str) -> bool:
    """Require the name in this turn, allowing a Polish case ending."""
    words = re.findall(r"[^\W\d_]+", _fold(text))
    parts = re.findall(r"[^\W\d_]+", _fold(city))

    def matches(root, given):
        if root == given:
            return True
        stem = root[:-1] if root.endswith(("a", "y", "e", "o", "i")) else root
        # The API needs the nominative. Let the model handle morphology, but
        # never accept an arbitrary town, street or phrase from its memory.
        if len(stem) < 3:
            return False
        return (given.startswith(stem) and len(given) <= len(stem) + 4) or (
            len(stem) >= 4
            and given.startswith(stem[:-1])
            and len(given) <= len(stem) + 4
        )

    return any(
        all(matches(p, words[i + j]) for j, p in enumerate(parts))
        for i in range(len(words) - len(parts) + 1)
    )
