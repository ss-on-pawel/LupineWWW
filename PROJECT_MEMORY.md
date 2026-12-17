# Lupine AMS — pamięć produktu

Kontrola lokalna: 2026-12-17. Repozytorium: ss-on-pawel/LupineWWW.

## Źródła
- AGENTS.md — obowiązujące zasady i bezpieczeństwo.
- docs/development.md — uruchomienie na nowym komputerze i przekazanie pracy.
- docs/ — szczegółowa dokumentacja funkcji; czytaj tylko właściwe pliki.
- Prywatna wiedza operacyjna jest osobna i nie jest częścią repozytorium. Jej brak nie blokuje niezależnej pracy nad kodem, ale blokuje wnioskowanie o klientach i produkcji.

## Stan kodu i następny krok
- Gałąź przygotowania: release/product-portable-20261217, z czystą historią (orphan), bez przodków z main. Instrukcje pochodzą z 05af5ea. Zawiera końcowy stan produktu z lokalnego b9ab678 jako jeden przeglądany zestaw zmian, bez przenoszenia 31 lokalnych commitów do historii tej gałęzi.
- Oryginalna gałąź feat/audit-hardening-20261125 pozostaje bez zmian. Nie wykonano push ani scalenia z main. Publikacja tej gałęzi wymaga wyraźnego potwierdzenia użytkownika.
- Zakres produktu: katalog, filie Enterprise, edycje, zaproszenia i ustawianie hasła, zabezpieczenia CSV i ACK skanów, autonomia i kolejka zmian, podział ilości/zestawów, serwis, kosmetyka spisu oraz opcjonalne profile etykiet.
- Istniejące funkcje serwisu są zachowane jako kod. Dalszy rozwój i wdrożenia serwisu pozostają wstrzymane do nowego wyraźnego zlecenia. Publikacja kodu nie jest zgodą na wdrożenie ani migracje.
- Szczegóły przeglądu i bieżącej walidacji: docs/publication-review.md. Nie wykonywano operacji produkcyjnych; ten dokument nie poświadcza żadnego aktualnego wdrożenia.

## Zasady produktu
- Edycje Lite–Standard–Enterprise; historyczny tryb full oznacza Standard. Role i zakresy są odrębne od edycji. Zmiana edycji tylko w instancji prezentacyjnej.
- Admin ma globalny zakres; kierownik zakres biznesowy bez kont; użytkownik przypisane poddrzewa. Staff sam nie daje globalnej roli biznesowej. Zachowuj autonomię kont i zasady kolejki tam, gdzie występują.
- Zachowuj stare kody, zera i znaki, źródła importów oraz historię. Nie renumeruj istniejących danych.
- Migawka spisu jest historyczna. Zamknięcie i naniesienie wyników są odrębne. Nie zmieniaj tych zasad bez zlecenia.
- Nie czyść kolejek offline ani IndexedDB terminali. Test przeglądarkowy nie dowodzi testu fizycznego urządzenia.

Nie zapisuj tutaj nazw klientów, hostów, identyfikatorów ich danych, stanów baz ani sekretów. Szczegóły decyzji technicznych opisuj w docs/, zamiast powiększać ten plik o kronikę.
