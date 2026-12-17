# Enterprise: filie i zgodność edycji

Etap 1 dodaje profile filii powiązane z istniejącymi korzeniami lokalizacji. Nie tworzy osobnych baz ani kopii kartotek. Przypisanie środka wynika z `location_fk` i drzewa; filtrowanie, zestawy, wyszukiwanie i CSV korzystają z tego samego zakresu serwerowego.

## Konfiguracja

`LUPINE_EDITION`: `lite`, `standard`, `enterprise`; historyczne `full` jest aliasem Standard. Brak ustawienia zachowuje Standard. Niepoprawna wartość zgłasza `locations.E001` w `manage.py check`, a aplikacja nie przyznaje Enterprise. Wartość profilu `full` pozostaje zgodna i oznacza Standard. Dostęp konta ma trzy opcje: Lite, Standard, Enterprise, zawsze ograniczone edycją instancji. Filie wymagają efektywnego widoku Enterprise. Role i lokalizacje nadal ograniczają dostęp.

Nagłówek ma jeden kolorowy kafelek „Widok Lite / Standard / Enterprise”. Domyślnie komercyjna instancja pokazuje go jako nieklikalną etykietę wyliczoną z profilu konta; stara wartość sesji i endpoint przełączania nie mogą zwiększyć praw. Enterprise przypisuje administrator przez formularz konta. Migracja `accounts.0005` dodaje trzecią opcję, nie zmienia istniejących przypisań.

Wyłącznie prezentacyjny APP może mieć jawne `LUPINE_PRESENTATION_MODE = True`. Wówczas administratorzy uprawnieni do prezentowania interfejsu przełączają kafelek cyklicznie Lite → Standard → Enterprise → Lite (z ograniczeniem do zainstalowanej edycji). Nowa sesja demonstratora zaczyna od maksymalnego wariantu instancji; zmiana dotyczy tylko jego sesji, nigdy zapisanych kont, ról lub zakresów. Zwykłe konta również na APP nie otrzymują prawa do podniesienia dostępu. Sam Host/URL ani wartość z przeglądarki nie włącza trybu prezentacyjnego. Każde przełączenie to POST z CSRF i ponowną autoryzacją.

Migracje: `accounts.0004_alter_userprofile_interface_mode` (etykieta) oraz `locations.0004_branchprofile_branchrevision` (nowe tabele). Brak automatycznego oznaczania korzeni jako filii lub zmiany edycji klientów. Profile tworzy administrator aplikacji w Filie → Oznacz lokalizację jako filię. Nowy profil i zmiany metadanych zapisują autora oraz wartości przed/po.

## Ekrany

- `/filie/`: kafelki/tabela, wyszukiwanie, kraj, aktywność i paginacja 24 elementy.
- `/filie/<id>/kartoteka/`: istniejący silnik katalogu z twardym zakresem filii.
- `/filie/<id>/api/`, `/filie/<id>/eksport/`: ten sam zakres, sprawdzany przy każdym żądaniu.
- `/filie/<id>/lokalizacje/`, `/filie/<id>/informacje/`: dostępne lokalizacje i metadane; dane kontaktowe całej filii tylko przy pełnym dostępie.

Filtry katalogu są w URL. Powrót z karty środka zachowuje zakres i filtry. Eksport ma ochronę tekstu CSV przed interpretacją jako formuła. Rodzic zestawu spoza filii nie jest dociągany jako kontekst ani źródło numeru w kartotece filii.

Znaczniki `Inwentaryzacja w toku`, `Spis częściowy`, `Bez aktywnego spisu` wynikają z istniejących spisów i ich zakresów. Nie oznaczają blokady wszystkich zapisów. Etap ten nie dodaje pełnej blokady filii, heartbeat, operatorów skanów ani live monitoringu. Wymagają odrębnych, rzeczywiście egzekwowanych mechanizmów; makieta zawiera docelowe stany kolejnych etapów.

## Lokalny podgląd i testy

Użyj środowiska z zależnościami projektu; testy PDF dodatkowo korzystają z `pypdf` w środowisku testowym (bez zmiany wymagań produkcyjnych).

```powershell
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test locations.test_branches assets.test_catalog accounts.tests --noinput
python manage.py migrate --settings=config.enterprise_preview_settings --noinput
python manage.py seed_enterprise_preview --settings=config.enterprise_preview_settings
python manage.py runserver 127.0.0.1:8765 --noreload --settings=config.enterprise_preview_settings
```

Preview to jawnie wybrane ustawienia i syntetyczna baza SQLite poza checkoutem, w sąsiednim `enterprise-stage-1/local-preview.sqlite3`. Seeder sprawdza dokładną ścieżkę, silnik i znacznik podglądu; odmawia pracy na zwykłych ustawieniach. Nie nadaje publicznego hasła kontu testowemu. Nie stosować tych ustawień do produkcji.

`tools/enterprise_browser_smoke.cjs` sprawdza lokalny preview w osobnym headless Chrome (Windows, Node 22+). Wymaga lokalnej testowej sesji w `../enterprise-stage-1/.preview-session`; nie zapisuje jej wartości w raportach. Sprawdza nawigację, zakres katalogu, filtry, powrót ze środka i układ 320 px. Zrzuty oraz wynik zapisuje obok syntetycznej bazy. Profil przeglądarki jest osobny, bez dostępu do osobistego profilu użytkownika.

Wdrożenie wymaga potwierdzenia operacji produkcyjnych, kopii i próby migracji. Zakres i kolejność ustala użytkownik na podstawie aktualnej prywatnej dokumentacji. Nie zmieniaj automatycznie edycji ani nie twórz instancji. Cofnięcie kodu/edycji nie jest zgodą na usunięcie profili ani odtworzenie starego dumpa nad nowymi danymi.
