# benchmark Specification

## Purpose
Фіксує базову лінію продуктивності шардованого сховища, з якою M3 і M5 порівнюватимуть свої результати.

## Requirements

### Requirement: YCSB runs against the REST API
Проєкт SHALL містити власний Java binding до YCSB, що виконує `insert`, `read`, `update`, `delete` через REST API coordinator, мапить ключ запису на таблицю та partition key і запускає workloads A (50% читання, 50% оновлення) і C (100% читання).

#### Scenario: Load and run complete
- **GIVEN** розгорнутий стек і створена таблиця для YCSB
- **WHEN** виконано фази load і run для workload A, потім для workload C
- **THEN** кожна фаза завершується без помилок операцій, а YCSB друкує підсумок із throughput і затримками

### Requirement: Numbers are stored with their conditions
Для кожного прогону проєкт SHALL зберігати сирий вивід YCSB і запис умов: workload, кількість записів і операцій, кількість потоків, тип і кількість інстансів, кількість шардів і реплік, значення W і R, кількість віртуальних вузлів, SHA коміту. Умови M3 SHALL збігатися з M2: workloads `m2-a`, `m2-c`, 100 000 записів, 200 000 операцій, потоки 1/8/32, t3.micro, клієнт t3.small, `scripts/run-bench.sh`. Headline: W=2/R=2, усі 6 прогонів. Порівняння W: W=1/R=3 і W=3/R=1, лише `m2-a`, 8 потоків. W/R між прогонами змінює `scripts/m3/set-quorum.sh`, що перезапускає лише контейнер coordinator; репліки й дані не чіпаються.

#### Scenario: Run is reproducible
- **GIVEN** запис умов прогону
- **WHEN** інший учасник повторює прогін з тих самих умов
- **THEN** він має всі параметри, потрібні для запуску, без звернення до автора

#### Scenario: Baseline is comparable later
- **GIVEN** збережена базова лінія M2
- **WHEN** в M3 запускають той самий workload з тими самими параметрами
- **THEN** `docs/m3/benchmark.md` має таблицю M2 vs M3 з p99 UPDATE і READ та поясненням різниці

#### Scenario: W comparison
- **GIVEN** `m2-a`, 8 потоків
- **WHEN** виконано прогони W=1/R=3, W=2/R=2, W=3/R=1
- **THEN** `conditions.txt` кожного містить свої W і R, а повторний load не потрібен

### Requirement: Workload choice is justified
Документ бенчмарка SHALL пояснювати, чому обрано workloads A і C як представницькі для key-value store, відповідаючи на контрольне питання 8.

#### Scenario: Justification is present
- **GIVEN** `docs/m2/benchmark.md`
- **WHEN** викладач читає секцію про вибір workload
- **THEN** вона пояснює частку читань і записів кожного workload і чому scan-workload не обрано
