# Przegląd przygotowania publikacji — 2026-12-17

## Zakres

Gałąź `release/product-portable-20261217` jest odrębnym snapshotem kodu produktu
z lokalnego `b9ab678` oraz instrukcji pracy z `05af5ea`. Zastępuje przenoszenie
31 lokalnych commitów jednym korzeniem historii. Nie ma wspólnego przodka z main.
Oryginalna gałąź produktu, main i wdrożenia nie zostały zmienione.
Push wymaga osobnego potwierdzenia użytkownika; przygotowanie nie jest zgodą na
scalenie, migracje, wdrożenie ani uruchomienie harmonogramów.

## Dlaczego osobna historia

Przegląd objął 224 commity i 1232 unikalne bloby osiągalne z lokalnego produktu.
W starej historii main znajdują się pliki SQLite oraz skompilowane pliki Python.
Nie przeniesiono ich do historii nowej gałęzi. Nowa gałąź nie usuwa ich z innych
gałęzi, tagów ani istniejących kopii repozytorium. Czyszczenie dotychczasowej
historii i ewentualna ocena dawnych danych dostępowych stanowią osobne zadanie.
Nie używaj automatycznego `--allow-unrelated-histories` do integracji z main.

## Granica publikacji

Do snapshotu trafiają wyłącznie jawnie wybrane pliki kodu, migracji, syntetycznych
testów i dokumentacji produktu. Bazy, media, kopie, importy, eksporty, prywatne
karty i raporty, konfiguracje instancji, sesje oraz konfiguracje maszyn nie są
częścią tej gałęzi. Nie kopiowano nieśledzonych plików źródłowego checkoutu.

Nowe testy domen i etykiet używają fikcyjnych organizacji i domen example.test.
Starsze nazwy techniczne komend oraz prefiksy zgodności importerów zachowano,
aby nie zmieniać interfejsów i doboru rekordów. Nie zawierają źródłowych rekordów
klientów. Hasła w testach i klucze w ustawieniach deweloperskich są syntetycznymi
wartościami testowymi, nie konfiguracją produkcyjną.

Skan snapshotu 318 plików: bez binariów, baz i prywatnych ścieżek; brak dopasowań kluczy prywatnych, rozpoznawalnych tokenów i URL z hasłami. Skan lokalny sprawdzał nazwy i typy plików, klucze prywatne, rozpoznawalne tokeny
dostawców, adresy URL z hasłami, dosłowne dane uwierzytelniające, domeny i ścieżki.
Potencjalne dopasowania oceniono w kontekście. To przegląd ukierunkowany na
publikację i prywatność, nie pełny audyt bezpieczeństwa wszystkich funkcji.

## Walidacja

- Python 3.14.4, Django 5.2.19; zależności instalowane w osobnym środowisku testowym.
- Django check: PASS; makemigrations --check --dry-run: PASS.
- SQLite: 1246 testów, OK; 23 testy zależne od PostgreSQL pominięte.
- PostgreSQL 16.14: 1246 testów, OK, bez pominięć; 111,054 s. Świeży klaster syntetyczny został zatrzymany.
- Bez testów fizycznego terminala i drukarki, bez nowej próby przeglądarkowej.
- Brak zmian reguł biznesowych aplikacji względem źródła: anonimizacja dotyczy
  danych syntetycznych i instrukcji; dodano osobną konfigurację testową oraz usunięto końcowe puste linie w trzech plikach.

`requirements-dev.txt` dodaje lokalne zależności testów. Ustawienia
`config.development_test_settings` wymuszają SQLite w pamięci, lokalny katalog
testowych mediów i pocztę w pamięci. Testy blokad wymagają oddzielnego,
świeżo utworzonego PostgreSQL i nie mogą wskazywać bazy klienta.

## Ograniczenia i następny krok

Kod zawiera istniejący moduł Serwis; jego dalszy rozwój i wszelkie kolejne
wdrożenia pozostają wstrzymane do nowego wyraźnego zlecenia. Ten snapshot nie
wyrównuje wersji instancji i nie zmienia ich konfiguracji, ról ani edycji.

Po zatwierdzeniu publikacji wypchnij wyłącznie tę gałąź, bez tagów i bez `--all`,
`--mirror` lub force push. Na drugim komputerze wybierz tę gałąź i przeczytaj
AGENTS.md → PROJECT_MEMORY.md → docs/development.md. Pełny clone istniejącego
repozytorium może pobrać także jego starszą historię; do pracy wyłącznie nad
snapshotem użyj `git clone --single-branch --branch release/product-portable-20261217
https://github.com/ss-on-pawel/LupineWWW.git` (jedna linia).
