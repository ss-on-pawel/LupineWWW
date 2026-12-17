# Rozwój na dowolnym komputerze

## Pobranie i kontekst

Wymagane: Git, Python obsługiwany przez wersję Django wskazaną w requirements oraz dostęp do repozytorium. Do aktualnego main z Django 5.2 użyj Python 3.12. GitHub nie synchronizuje niezatwierdzonych plików, lokalnych gałęzi, środowisk, czatów ani prywatnej dokumentacji.

```text
git clone --branch release/product-portable-20261217 https://github.com/ss-on-pawel/LupineWWW.git
cd LupineWWW
git status --short --branch
git log -1 --oneline
```

Gałąź przygotowania jest dostępna na GitHubie dopiero po osobno zatwierdzonym push. Przed nim powyższy clone nie zadziała. Uruchom agenta w katalogu repozytorium. Przeczytaj AGENTS.md i PROJECT_MEMORY.md. Nazwa pliku pamięci nie zapewnia automatycznego odczytu: polecenie odczytu znajduje się w AGENTS.md. Ścieżki dokumentów są względne, nie wymagają tego samego użytkownika Windows ani OneDrive.

Przed wybraniem gałęzi uzgodnij, czy zadanie dotyczy main, czy nowszej gałęzi produktu. Jeśli wskazana gałąź/commit nie istnieje na GitHubie, nie zastępuj jej po cichu main. Nie kopiuj całego starego checkoutu.

## Izolowane środowisko lokalne

Poniższe polecenia wykonuj tylko w nowym checkoutcie, z domyślnym config.settings, bez produkcyjnych zmiennych i konfiguracji. Nie używaj istniejącej bazy klienta. `config.settings` ma ustawienia deweloperskie i nie nadaje się do produkcji.

Windows PowerShell:

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe manage.py check --settings=config.settings
.venv\Scripts\python.exe manage.py migrate --settings=config.settings
.venv\Scripts\python.exe manage.py createsuperuser --settings=config.settings
.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8000 --settings=config.settings
```

macOS / Linux: utwórz środowisko przez `python3.12 -m venv .venv`, a zamiast `.venv\Scripts\python.exe` używaj `.venv/bin/python`. Nie jest potrzebna aktywacja środowiska. W nowej lokalnej bazie twórz wyłącznie dane syntetyczne. Stosuj istniejące migracje; `makemigrations` wykonuj tylko przy celowej zmianie modeli.

Weryfikacja zmian: `python manage.py check --settings=config.settings`. Do testów zainstaluj `requirements-dev.txt`, następnie uruchom `python manage.py test <moduł> --settings=config.development_test_settings` lub pomiń `<moduł>` dla całej regresji (używaj interpretera z .venv). Te ustawienia wymuszają syntetyczną bazę SQLite w pamięci, lokalny katalog mediów `.test-artifacts/` i backend poczty w pamięci, również jeśli w środowisku istnieją ustawienia SMTP. Testy blokad wymagające PostgreSQL są na SQLite pomijane. Testy wymagają odrębnej testowej bazy. Nie uruchamiaj ich z konfiguracją klienta. Dla samych zmian dokumentacji sprawdź odnośniki, polecenia i `git diff --check`.

## Granica prywatności

Repozytorium zawiera kod, syntetyczne testy i dokumentację produktu. Prywatna wiedza operacyjna, bazy, media, importy, raporty klientów, kopie oraz konfiguracja maszyn pozostają poza checkoutem. Dostęp do potrzebnej karty klienta organizuj osobnym zatwierdzonym kanałem, z ograniczeniem do zadania. Nie publikuj istniejącego katalogu Lupine AMS ani jego archiwum.

Nie synchronizuj sekretów przez Git. Nie kopiuj globalnej konfiguracji agenta, tokenów, historii czatu ani SSH z innej maszyny do repozytorium. Skonfiguruj uwierzytelnianie indywidualnie na nowym urządzeniu. Reguły ignorowania są pierwszą osłoną; nie wykrywają wszystkich danych w plikach o niewinnych nazwach i nie działają wstecz na historię.

## Przekazanie pracy

1. Sprawdź status i diff, w tym zawartość nowych plików. Dodawaj jawnie wskazane pliki. Nigdy nie publikuj prywatnej dokumentacji.
2. Zapisz w PROJECT_MEMORY.md cel, stan, walidację, pozostałe prace i identyfikator gałęzi/commitu. Szczegóły funkcji umieść w docs/.
3. Commit przechowuje stan lokalnie. Push wymaga wyraźnego potwierdzenia zgodnie z AGENTS.md; dopiero po nim drugi komputer otrzyma zmianę. Nie traktuj go jako zgody na deploy.
4. Na kolejnym urządzeniu sprawdź czystość checkoutu, pobierz uzgodnioną gałąź i potwierdź commit. Nie pracuj równocześnie na tej samej gałęzi na dwóch urządzeniach; dla niezależnych zadań używaj osobnych gałęzi.

Oficjalna dokumentacja Codex: https://developers.openai.com/codex/guides/agents-md . AGENTS.md służy trwałym instrukcjom; rozdzielenie pamięci i docs jest konwencją tego projektu, nie specjalnym mechanizmem synchronizacji Codex.

## Historia gałęzi publikacyjnej

`release/product-portable-20261217` jest osobnym snapshotem z czystą historią.
Nie dziedziczy historycznych baz i artefaktów z main. Nie stosuj automatycznego
scalenia z `--allow-unrelated-histories`; ta gałąź służy przenośnej pracy nad
produktem. Plan późniejszej integracji z main wymaga osobnego przeglądu.
Sama publikacja nowej gałęzi nie usuwa starszych obiektów z istniejącego repozytorium.
