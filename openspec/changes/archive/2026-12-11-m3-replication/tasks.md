# Tasks

- [x] 1. Лог і store з версіями та tombstone (TDD)
- [x] 2. Лідер: запис, push, W-кворум, recovery при старті
- [x] 3. Фоловер: `/internal/replicate`, gap 409, resync
- [x] 4. Coordinator: registry з репліками, liveness, lag
- [x] 5. Coordinator: читання R, round-robin, read repair
- [x] 6. W/R через env, `X-Kv-Quorum: weak`, `scripts/m3/set-quorum.sh`
- [x] 7. Docker compose (coordinator + 6 реплік) і `scripts/m3/demo-failover.sh`
- [x] 8. `infra/app.yaml`: 7 EC2, SG, volume `/data`
- [x] 9. Деплой у sandbox (сесія)
- [x] 10. Бенчмарк YCSB: W=2/R=2 (6 прогонів), W=1/R=3 і W=3/R=1 (`m2-a`, 8 потоків) (сесія)
- [x] 11. `docs/m3/{architecture,benchmark}.md`, README, ADR updates
- [x] 12. `docs/m3/ai-critique.md`
