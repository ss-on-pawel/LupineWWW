# Lupine AMS — zasady dla agentów

## Start na każdym komputerze
1. Przeczytaj w całości PROJECT_MEMORY.md, potem docs/development.md i dokumentację dotyczącą zadania.
2. Sprawdź `git status --short --branch`, `git log -1 --oneline` i wybraną gałąź. Nie nadpisuj zmian użytkownika. Nie zakładaj, że main zawiera wszystkie zmiany produktu.
3. Ten checkout jest źródłem kodu, nie dokumentacją aktualnej produkcji. Nie zakładaj dostępu do poprzedniego czatu ani lokalnej pamięci innego agenta.

## Zakres i bezpieczeństwo
- Zakres: AMS. Firmowa lupine.com.pl / www.lupine.com.pl poza zakresem bez wyraźnego zlecenia.
- Bez wyraźnego potwierdzenia nie łącz się przez SSH z produkcją, nie wdrażaj, nie restartuj usług, nie uruchamiaj migracji rzeczywistych baz ani push. Wykorzystana zgoda nie odnawia się po zmianie komputera. Zachowuj zakres wcześniej udzielonej, nadal obowiązującej zgody.
- Dane klientów, importy, eksporty, backupy, media, logi, konfiguracje instancji, dane dostępowe i sekrety nie mogą trafić do Git/GitHub, także prywatnego. Nie kopiuj katalogu wiedzy do repozytorium.
- Do rozwoju i testów używaj wyłącznie danych syntetycznych oraz odrębnej lokalnej bazy. Nie usuwaj danych klientów, backupów ani artefaktów bez osobnej decyzji. Nie mieszaj klientów.
- Zachowuj role, zakresy, edycje, profile etykiet i konfigurację. Uprawnienia, logowanie, tokeny i zależności wymagają uzgodnionego zakresu.
- Zadanie dotyczące instancji wymaga aktualnej prywatnej karty klienta i ograniczeń z bezpiecznego źródła. Gdy ich brak, pracuj tylko nad niezależną częścią produktu; nie odgaduj stanu produkcji ani zgód. Nie twórz ponownie istniejącej lub zamkniętej instancji.
- Przed dopuszczoną operacją produkcyjną: spójny backup, dry-run i właściwy restore; po niej właściwe kontrole usług, bazy i smoke. Rollback nie może nadpisać nowych danych starym backupem.

## Wiedza i przekazanie pracy
- AGENTS.md: trwałe instrukcje. PROJECT_MEMORY.md: krótki stan produktu i następny krok. docs/: szczegóły techniczne bez danych klientów. Prywatne karty i dowody operacyjne pozostają poza repozytorium.
- Po istotnej pracy aktualizuj pamięć i właściwy dokument. Podaj datę, gałąź/commit, wykonane i pozostałe, testy, lokalne zmiany i zakres zgody. Rozdzielaj main, gałąź produktu i wdrożenia.
- Przed commitem przejrzyj nazwy oraz treść całego diffu, również nowych plików. `.gitignore` nie usuwa już śledzonych danych ani historii. Nie używaj `git add .` bez uprzedniej kontroli.
- Stare plany i wpisy „czeka na zgodę” nie są nowym zadaniem. Nie publikuj zmian ani nie scalaj gałęzi automatycznie.
