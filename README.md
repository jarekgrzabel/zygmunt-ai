# Zygmunt AI

Polski agent rozmowy do czatu i głosu w Home Assistant. Działa jako osobna integracja `conversation`. Prowadzi rozmowę w HA, a planowanie zleca modelowi Amazon Nova Pro przez własną bramkę Bedrock. Pierwsze uruchomienie umożliwia odczyty. Sterowanie jest domyślnie wyłączone.

## Wymagania

- Home Assistant Core 2026.12.3 lub nowszy. Sprawdź [wyniki testów zgodności](https://github.com/jarekgrzabel/zygmunt-ai/actions) przed aktualizacją.
- Własna bramka Amazon Bedrock obsługująca protokół `zygmunt_v2` przez HTTPS, `GET /v1/models` i `POST /v1/chat/completions`, autoryzację Bearer oraz model `eu.amazon.nova-pro-v1:0`. Zwykła bramka OpenAI i starszy wariant `ZYGMUNT_HOME_3` nie zapewniają tej zgodności. Przed aktualizacją z 0.1.x zaktualizuj bramkę. Samo sprawdzenie listy modeli potwierdza jedynie połączenie.
- Do rozmów głosowych potrzebne są osobne usługi rozpoznawania i syntezy mowy w Assist. Czat działa bez mikrofonu.

Instalacja obejmuje agenta w HA. Nie tworzy zasobów w AWS, kont, automatyzacji ani profili. Użycie usług chmurowych może wiązać się z kosztami.

## Instalacja w Marketplace lub HACS

1. W **Ustawienia → Marketplace → Dodaj z linku** wpisz `https://github.com/jarekgrzabel/zygmunt-ai`. W interfejsie HACS użyj opcji dodania własnego repozytorium i wybierz typ **Integracja**.
2. Pobierz **Zygmunt AI**. Gdy Marketplace poprosi o restart, wykonaj go w dogodnym momencie.
3. Otwórz **Ustawienia → Urządzenia i usługi → Dodaj integrację → Zygmunt AI**.
4. Podaj adres HTTPS i klucz swojej bramki. Możesz też wybrać konkretny wpis Bedrock z Extended OpenAI Conversation. HA skopiuje jego adres i klucz wewnątrz instancji. Wybierz wyłącznie zaufany wpis. Przy kopiowaniu pozostaw adres i klucz puste. Późniejsze zmiany połączenia uzupełnij osobno.
5. Wpisz domyślną miejscowość bez ulicy i numeru. Możesz ją zmienić w dowolnym momencie w ponownej konfiguracji. Opcjonalnie wgraj prywatny plik JSON z mapą urządzeń. Możesz to również zrobić przy ponownej konfiguracji. Nie umieszczaj mapy w repozytorium ani w katalogu komponentu.
6. W **Ustawienia → Asystenci głosowi** utwórz oddzielnego asystenta z językiem polskim i agentem rozmowy **Zygmunt AI**. Zachowaj poprzedni profil do czasu zakończenia prób.

Zacznij od „Która godzina?”, następnie zapytaj o jeden udostępniony czujnik i w tym samym wątku poproś „Sprawdź ponownie”. Wyszukiwarkę można sprawdzić pytaniem „Sprawdź w internecie, co wydarzyło się w 1410 roku w Polsce?”.

## Rozmowa i pogoda

Na powitanie i w luźnej rozmowie Nova Pro może odpowiedzieć bez narzędzi. W jednym wątku można pytać o prognozę na jutro, następnie o wiatr i o inną miejscowość. Zygmunt zachowuje datę i parametr. Sprawdź, czy podana miejscowość i dzień są właściwe. W razie niejednoznaczności podaj nazwę w mianowniku i kraj. Pierwszeństwo mają polskie miejscowości. Dla śniegu sprawdzana jest suma opadu śniegu, a dla deszczu suma deszczu i opadów przelotnych.

Bramka wysyła nazwę miejscowości i opcjonalnie kod kraju do [geokodera Open-Meteo](https://open-meteo.com/en/docs/geocoding-api). Pytanie o prognozę dotyczy współrzędnych centrum miejscowości. Dane i prognozy pochodzą z [Open-Meteo](https://open-meteo.com/) na [licencji CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Integracja przelicza i zaokrągla wartości do krótkich polskich wypowiedzi. Prognoza modelowa może różnić się od pomiaru lokalnego czujnika.

## Prywatna mapa i uprawnienia

Bez pliku Zygmunt rozpoznaje obsługiwane urządzenia poprzez nazwy, aliasy i pomieszczenia z HA. Odczyt wymaga aktywnego użytkownika, dostępu do encji i włączonego udostępnienia w Assist. Grupy urządzeń, nieobsługiwane typy i niektóre odczyty tekstowe są pomijane. Nowe urządzenia pozostają tylko do odczytu do czasu wpisania ich do mapy.

Przykład pliku z fikcyjną lampą. Zastąp identyfikator wpisem ze swojego HA.

```json
{
  "test_lamp": {
    "e": "light.test_bulb",
    "d": "light",
    "g": "lights",
    "n": "lampka testowa",
    "ops": ["wlacz", "wylacz"],
    "risk": false
  }
}
```

Klucz wpisu jest stałym kodem. Pola `e`, `d`, `g` i `n` oznaczają identyfikator encji, domenę, grupę funkcjonalną i nazwę mówioną. `ops` ogranicza dozwolone czynności. `risk` oznacza czynność wrażliwą. Zobacz [walidację typów i czynności](custom_components/zygmunt/catalog.py) oraz [dodatkowe warunki wykonania](custom_components/zygmunt/actions.py). Plik JSON ma limit 256 KiB. Nowy plik zastępuje całą mapę w konfiguracji integracji.

### Włączanie sterowania

W menu wpisu Zygmunt AI wybierz ponowną konfigurację. Wgraj mapę, jeśli nie była jeszcze wgrana. Włącz opcję sterowania. Zmiana dotyczy tylko Zygmunta. Zachowane zostają ograniczenia użytkownika i Assist.

- **Każda zmiana stanu wymaga potwierdzenia** w następnym zdaniu w tym samym wątku, w ciągu 90 sekund. Przed potwierdzeniem sprawdź wymienione cele i wartość. Krótszy czas sesji klienta może wcześniej zakończyć rozmowę.
- Przy ponownym odczycie agent sprawdza poprzedni zakres. Po pytaniu o aktywne lampy „zgaś je” dotyczy tylko wymienionych aktywnych lamp. Brak pełnego odczytu blokuje skrót.
- Można odczytać do 40 celów. Polecenia grupowe obejmują do ośmiu lamp albo żaluzji tego samego typu. Skrypty i sceny są tylko do odczytu. Bramy wymagają jednoznacznego stanu początkowego. Zakres kąta lameli to 0–90 stopni, wysokości 0–100 procent.
- Usługi HA działają pojedynczo. Po częściowym wykonaniu lub utracie odpowiedzi sprawdź stan. Agent nie ponawia wysłanych poleceń. Przyjęcie przez HA nie potwierdza fizycznego ruchu.
- Wspólny mikrofon nie uwierzytelnia mówcy. Ogranicz dostęp do wrażliwych urządzeń na współdzielonym koncie.

## Dane i działanie

Agent pamięta do ośmiu wymian w pamięci HA. Pięć minut bezczynności, nowy wątek, zmiana źródła lub użytkownika i przeładowanie integracji odcinają poprzedni kontekst. HA zarządza własnym dziennikiem rozmowy. Mapa, domyślna miejscowość i klucz są w konfiguracji HA. Zabezpiecz kopie zapasowe.

Podczas planowania bramka otrzymuje pytanie, ograniczony kontekst i w razie potrzeby katalog nazw, kodów, pomieszczeń, aliasów i operacji. Po odczycie domowym agent zachowuje zakres odczytu i oznacza konieczność ponownego sprawdzenia. Odczyty stanów i zatwierdzenie czynności pozostają lokalne. Wyszukiwanie odbywa się w odrębnym kontekście pytań i odpowiedzi publicznych. Do samej wyszukiwarki trafia pojedyncze, przeformułowane pytanie. Jeśli wynik jest niewystarczający, następuje najwyżej jedna próba z innym sformułowaniem. Filtry prywatności mają ograniczenia. Nie podawaj sekretów ani danych osobowych. Zegar używa strefy Europe/Warsaw.

### Wymagania protokołu bramki

Każdy POST zawiera `model` i `zygmunt_v2`. Operacja `turn` przyjmuje wiadomości tekstowe, temperaturę, limit tokenów i opcjonalne natywne narzędzie `zygmunt_plan` z wyborem automatycznym lub wymuszonym. Operacja `forecast` wymaga pól `city`, `country`, `day` (data ISO lub `now`) i `metric`. Operacja `search` przyjmuje `query`. Dwie ostatnie operacje nie otrzymują historii ani definicji narzędzi. Odpowiedź ma format Chat Completions z dodatkowymi polami `zygmunt_v2` i `ok`. Zobacz [klienta i walidację](custom_components/zygmunt/gateway.py) oraz [przykłady protokołu](tests/test_gateway.py).

## Aktualizacje i powrót

Marketplace aktualizuje katalog `custom_components/zygmunt`. Integracja nie zmienia plików HA Core, konfiguracji YAML ani innych komponentów. Zgodność z przyszłymi wydaniami wymaga testów. Workflow uruchamia testy dla minimalnej i najnowszej wersji HA po zmianach oraz raz w tygodniu.

W razie problemu wybierz poprzedniego asystenta i zacznij nową rozmowę. Aby wycofać integrację, usuń jej wpis w Urządzeniach i usługach, a następnie odinstaluj ją w Marketplace. Nie ponawiaj oczekujących poleceń po zmianie profilu.

## Testy lokalne

W czystym środowisku Python 3.14 z zainstalowanym pip wykonaj poniższe polecenia. Testy używają fikcyjnych urządzeń, tymczasowej instancji HA i atrap połączeń z chmurą.

```sh
python -m pip install homeassistant==2026.12.3 pytest pytest-asyncio ruff
python tests/install_conversation_deps.py
python -m pytest -q
ruff check custom_components tests
```
