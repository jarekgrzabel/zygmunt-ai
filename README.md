# Zygmunt AI

Polski agent rozmowy do czatu i głosu w Home Assistant. Działa jako osobna integracja `conversation`. Prowadzi rozmowę w HA, a planowanie zleca modelowi Amazon Nova Pro przez własną bramkę Bedrock. Pierwsze uruchomienie umożliwia odczyty. Sterowanie jest domyślnie wyłączone.

## Wymagania

- Home Assistant Core 2026.12.3 lub nowszy. Sprawdź [wyniki testów zgodności](https://github.com/jarekgrzabel/zygmunt-ai/actions) przed aktualizacją.
- Działająca [bramka Amazon Bedrock](https://github.com/jarekgrzabel/home-assistant-amazon-bedrock) z końcówkami HTTPS `GET /v1/models` i `POST /v1/chat/completions`, autoryzacją Bearer, modelem `eu.amazon.nova-pro-v1:0` i obsługą wymuszonej funkcji `zygmunt_plan`. Do wyszukiwania potrzebny jest również moduł wiedzy bramki obsługujący protokół `ZYGMUNT_HOME_3`. Sprawdź funkcje wdrożonej wersji bramki. Sama zgodność z formatem OpenAI nie wystarczy do wyszukiwania.
- Do rozmów głosowych potrzebne są osobne usługi rozpoznawania i syntezy mowy w Assist. Czat działa bez mikrofonu.

Instalacja obejmuje agenta w HA. Nie tworzy zasobów w AWS, kont, automatyzacji ani profili. Użycie usług chmurowych może wiązać się z kosztami.

## Instalacja w Marketplace lub HACS

1. W **Ustawienia → Marketplace → Dodaj z linku** wpisz `https://github.com/jarekgrzabel/zygmunt-ai`. W interfejsie HACS użyj opcji dodania własnego repozytorium i wybierz typ **Integracja**.
2. Pobierz **Zygmunt AI**. Gdy Marketplace poprosi o restart, wykonaj go w dogodnym momencie.
3. Otwórz **Ustawienia → Urządzenia i usługi → Dodaj integrację → Zygmunt AI**.
4. Podaj adres HTTPS i klucz swojej bramki. Możesz też wybrać konkretny wpis Bedrock z Extended OpenAI Conversation. HA skopiuje jego adres i klucz wewnątrz instancji. Wybierz wyłącznie zaufany wpis. Przy kopiowaniu pozostaw adres i klucz puste. Późniejsze zmiany połączenia uzupełnij osobno.
5. Opcjonalnie wgraj prywatny plik JSON z mapą urządzeń. Możesz to również zrobić przy ponownej konfiguracji. Nie umieszczaj mapy w repozytorium ani w katalogu komponentu.
6. W **Ustawienia → Asystenci głosowi** utwórz oddzielnego asystenta z językiem polskim i agentem rozmowy **Zygmunt AI**. Zachowaj poprzedni profil do czasu zakończenia prób.

Zacznij od „Która godzina?”, następnie zapytaj o jeden udostępniony czujnik i w tym samym wątku poproś „Sprawdź ponownie”. Wyszukiwarkę można sprawdzić pytaniem „Sprawdź w internecie, co wydarzyło się w 1410 roku w Polsce?”.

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

- W wersjach 0.1.x **każda zmiana stanu wymaga potwierdzenia** w następnym zdaniu w tym samym wątku, w ciągu 90 sekund. Przed potwierdzeniem sprawdź wymienione cele i wartość. Krótszy czas sesji klienta może wcześniej zakończyć rozmowę.
- Przy ponownym odczycie agent sprawdza poprzedni zakres. Po pytaniu o aktywne lampy „zgaś je” dotyczy tylko wymienionych aktywnych lamp. Brak pełnego odczytu blokuje skrót.
- Można odczytać do 40 celów. Polecenia grupowe obejmują do ośmiu lamp albo żaluzji tego samego typu. Skrypty i sceny są tylko do odczytu. Bramy wymagają jednoznacznego stanu początkowego. Zakres kąta lameli to 0–90 stopni, wysokości 0–100 procent.
- Usługi HA działają pojedynczo. Po częściowym wykonaniu lub utracie odpowiedzi sprawdź stan. Agent nie ponawia wysłanych poleceń. Przyjęcie przez HA nie potwierdza fizycznego ruchu.
- Wspólny mikrofon nie uwierzytelnia mówcy. Ogranicz dostęp do wrażliwych urządzeń na współdzielonym koncie.

## Dane i działanie

Kontekst jest trzymany w pamięci, oddzielnie dla użytkownika, źródła i wątku HA. Identyfikator nowej rozmowy lub przeładowanie integracji odcina poprzednie polecenia. HA zarządza własnym dziennikiem rozmowy. Mapa i klucz pozostają w konfiguracji HA, dlatego zabezpiecz również kopie zapasowe.

Podczas planowania do skonfigurowanej bramki trafiają treść pytania, ograniczony kontekst i katalog dozwolonych nazw, kodów, pomieszczeń, aliasów i operacji. Odczyt stanu, porównanie czujników i zatwierdzenie czynności odbywają się lokalnie. Pytanie publiczne trafia do osobnej ścieżki bez katalogu urządzeń i historii narzędzi. Przy braku odpowiedzi możliwa jest jedna zmieniona próba wyszukiwania. Filtry prywatności mają ograniczenia. Nie podawaj sekretów ani danych osobowych w pytaniach. Zegar używa strefy Europe/Warsaw.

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
