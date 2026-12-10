# Spec Delta: benchmark

## MODIFIED Requirements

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
