"""Public city names accepted by the weather bridge."""

import pytest

from custom_components.zygmunt.weather import validate_city


@pytest.mark.parametrize(
    ("name", "normalized"),
    [
        ("  Zielona  Góra  ", "Zielona Góra"),
        ("Bielsko-Biała", "Bielsko-Biała"),
        ("ŁÓDŹ", "ŁÓDŹ"),
        ("L’Aquila", "L'Aquila"),
        ("Rio de Janeiro", "Rio de Janeiro"),
        ("Ås", "Ås"),
    ],
)
def test_city_name(name, normalized):
    assert validate_city(name) == normalized


@pytest.mark.parametrize(
    "name",
    [
        None,
        {},
        5,
        "  ",
        "A",
        "A" * 61,
        "ulica Polna",
        "Salon",
        "mój adres",
        "Łódź 20",
        "Wrocław, PL",
        "Warszawa?name=2",
        "https://example.org",
        "moje hasło",
        "Kraków\n",
        "Rzeszów\x00",
        "Otwórz bramę",
        "tutaj jest teraz dużo więcej słów niż trzeba",
    ],
)
def test_reject_unsafe_name(name):
    with pytest.raises(ValueError):
        validate_city(name)
