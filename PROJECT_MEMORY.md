# Lupine AMS — pamięć produktu

Kontrola lokalna: 2026-12-17. Repozytorium: ss-on-pawel/LupineWWW.

## Źródła
- AGENTS.md — obowiązujące zasady i bezpieczeństwo.
- docs/development.md — uruchomienie na nowym komputerze i przekazanie pracy.
- docs/ — szczegółowa dokumentacja funkcji; czytaj tylko właściwe pliki.
- Prywatna wiedza operacyjna jest osobna i nie jest częścią repozytorium. Jej brak nie blokuje niezależnej pracy nad kodem, ale blokuje wnioskowanie o klientach i produkcji.

## Stan kodu i następny krok
- Lokalny main przy rozpoczęciu przygotowania: 0de5493, czysty; origin/main jest lokalnym odnośnikiem, nie świeżym odczytem serwera.
- Istnieje osobna lokalna gałąź produktu feat/audit-hardening-20261125, HEAD b9ab678. Zawiera zmiany nieobecne w main; nie została w tym zadaniu scalona ani opublikowana. Nie zakładaj jej dostępności na innym komputerze.
- Przygotowano przenośne instrukcje i reguły wykluczania prywatnych plików na gałęzi docs/portable-agent-workflow-20261217. Użytkownik zatwierdził 17 XII commit i push wyłącznie pięciu plików dokumentacji/ignorowania, bez scalenia z main. Na nowym komputerze wybierz tę gałąź; publikacja nowszej gałęzi produktu nadal wymaga osobnego przeglądu i potwierdzenia.
- Nie wykonywano operacji produkcyjnych. Ten dokument nie poświadcza żadnego aktualnego wdrożenia.

## Zasady produktu
- Edycje Lite–Standard–Enterprise; historyczny tryb full oznacza Standard. Role i zakresy są odrębne od edycji. Zmiana edycji tylko w instancji prezentacyjnej.
- Admin ma globalny zakres; kierownik zakres biznesowy bez kont; użytkownik przypisane poddrzewa. Staff sam nie daje globalnej roli biznesowej. Zachowuj autonomię kont i zasady kolejki tam, gdzie występują.
- Zachowuj stare kody, zera i znaki, źródła importów oraz historię. Nie renumeruj istniejących danych.
- Migawka spisu jest historyczna. Zamknięcie i naniesienie wyników są odrębne. Nie zmieniaj tych zasad bez zlecenia.
- Nie czyść kolejek offline ani IndexedDB terminali. Test przeglądarkowy nie dowodzi testu fizycznego urządzenia.

Nie zapisuj tutaj nazw klientów, hostów, identyfikatorów ich danych, stanów baz ani sekretów. Szczegóły decyzji technicznych opisuj w docs/, zamiast powiększać ten plik o kronikę.
