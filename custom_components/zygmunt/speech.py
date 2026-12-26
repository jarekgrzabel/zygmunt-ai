"""Generate factual Polish responses from typed local readings."""

import math

_STATES = {
    "on": "włączone",
    "off": "wyłączone",
    "open": "otwarte",
    "closed": "zamknięte",
    "opening": "otwiera się",
    "closing": "zamyka się",
    "playing": "odtwarza",
    "idle": "bezczynne",
    "unavailable": "niedostępne",
    "unknown": "brak danych",
    "docked": "w stacji",
    "cleaning": "sprząta",
    "paused": "wstrzymane",
    "returning": "wraca",
    "heat": "ogrzewanie",
    "cool": "chłodzenie",
    "dry": "osuszanie",
    "fan_only": "nawiew",
    "sunny": "słonecznie",
    "cloudy": "pochmurno",
    "rainy": "deszcz",
    "partlycloudy": "częściowe zachmurzenie",
}
_ATTRS = {
    "temperatura": ("current_temperature", "°C"),
    "nastawa": ("temperature", "°C"),
    "wilgotnosc": ("current_humidity", "%"),
    "kat": ("current_tilt_position", "°"),
    "wysokosc": ("current_position", "%"),
    "glosnosc": ("volume_level", "%"),
    "jasnosc": ("brightness", "%"),
    "bateria": ("battery_level", "%"),
    "zrodlo": ("source", ""),
    "tryb": ("hvac_action", ""),
}
_OPERATIONS = {
    "wlacz": "włączyć",
    "wylacz": "wyłączyć",
    "otworz": "otworzyć",
    "zamknij": "zamknąć",
    "stop": "zatrzymać",
    "uruchom": "uruchomić",
    "pauza": "wstrzymać",
    "baza": "odesłać do stacji",
    "znajdz": "zlokalizować",
    "wycisz": "wyciszyć",
    "przywroc_dzwiek": "przywrócić dźwięk",
    "odtwarzaj": "wznowić odtwarzanie",
    "glosniej": "zwiększyć głośność",
    "ciszej": "zmniejszyć głośność",
    "nastepny": "przejść do następnego",
    "poprzedni": "przejść do poprzedniego",
    "kat": "ustawić kąt lameli",
    "wysokosc": "ustawić wysokość",
    "tilt_pct": "ustawić pochylenie",
    "jasnosc": "ustawić jasność",
    "barwa_kelwin": "ustawić barwę",
    "glosnosc": "ustawić głośność",
    "temperatura": "ustawić temperaturę",
    "tryb": "ustawić tryb",
    "wentylator": "ustawić nawiew",
    "zrodlo": "wybrać źródło",
}


def confirm(args, names):
    op = args["akcja"]
    extra = ""
    if "wartosc" in args:
        unit = {"kat": "°", "temperatura": "°C", "barwa_kelwin": " K"}.get(op, "%")
        extra = f" na {args['wartosc']}{unit}"
    if "opcja" in args:
        extra = " na " + args["opcja"]
    targets = " i ".join(names) if len(names) <= 2 else ", ".join(names)
    if op in {"wlacz", "wylacz", "otworz", "zamknij", "uruchom", "zatrzymaj"}:
        return f"Czy mam {_OPERATIONS[op]} {targets}?"
    return f"Czy mam {_OPERATIONS[op]}{extra} dla {targets}?"


def describe(row, spec, facet):
    value, unit, attrs = row["s"], row["u"], row["a"]
    if value in ("unknown", "unavailable"):
        return _STATES[value]
    if facet in _ATTRS and spec["d"] != "sensor":
        key, unit = _ATTRS[facet]
        if spec["d"] == "weather":
            key = {"temperatura": "temperature", "wilgotnosc": "humidity"}.get(
                facet, key
            )
        value = attrs.get(key)
        if value is None and facet in ("bateria", "tryb"):
            value = attrs.get("battery") if facet == "bateria" else row["s"]
        if value is None:
            return "brak odczytu"
        if facet in ("kat", "glosnosc", "jasnosc"):
            value = round(
                value * {"kat": 0.9, "glosnosc": 100, "jasnosc": 100 / 255}[facet]
            )
    return f"{_STATES.get(value, value)} {unit}".strip()


def comparison(rows, cat):
    """Compare only complete numeric readings with identical, nonempty units."""
    unit = rows[0]["u"]
    if (
        len(rows) < 2
        or not unit
        or any(r["u"] != unit or cat[r["k"]]["d"] != "sensor" for r in rows)
    ):
        raise ValueError
    values = [(float(r["s"]), r["k"]) for r in rows]
    if not all(math.isfinite(v) for v, _ in values):
        raise ValueError
    lo, low = min(values)
    hi, high = max(values)
    if hi == lo:
        return f"Wszystkie odczyty są równe i wynoszą {lo:g} {unit}.", ()
    return (
        f"Najwyższy odczyt ma {cat[high]['n']} – {hi:g} {unit}. "
        f"Najniższy ma {cat[low]['n']} – {lo:g} {unit}. "
        f"Różnica wynosi {hi - lo:g} {unit}.",
        (),
    )


def report(rows, cat, facet, active_only):
    known = all(row["s"] not in ("unknown", "unavailable") for row in rows)
    selected = rows
    if active_only:
        selected = [r for r in rows if r["s"] in ("on", "playing", "cleaning", "open")]
        if not selected and known:
            return "Żadne ze sprawdzonych urządzeń nie jest aktywne.", ()
    if len(selected) > 8:
        return (
            f"Wynik obejmuje {len(selected)} urządzeń. O które pomieszczenie chodzi?",
            (),
        )
    parts = [
        f"{cat[r['k']]['n']} – {describe(r, cat[r['k']], facet)}" for r in selected
    ]
    if not known and active_only:
        parts.append("Brakuje części odczytów")
    return ". ".join(parts) + ".", tuple(r["k"] for r in selected) if known else ()
