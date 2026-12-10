# Tasks

- [ ] 1. Лог і store з версіями та tombstone (TDD)
- [ ] 2. Лідер: запис, push, W-кворум, recovery при старті
- [ ] 3. Фоловер: `/internal/replicate`, gap 409, resync
- [ ] 4. Coordinator: registry з репліками, liveness, lag
- [ ] 5. Coordinator: читання R, round-robin, read repair
- [ ] 6. W/R через env, `X-Kv-Quorum: weak`, `scripts/m3/set-quorum.sh`
- [ ] 7. Docker compose (coordinator + 6 реплік) і `scripts/m3/demo-failover.sh`
- [ ] 8. `infra/app.yaml`: 7 EC2, SG, volume `/data`
- [ ] 9. Деплой у sandbox (сесія)
- [ ] 10. Бенчмарк YCSB: W=2/R=2 (6 прогонів), W=1/R=3 і W=3/R=1 (`m2-a`, 8 потоків) (сесія)
- [ ] 11. `docs/m3/{architecture,benchmark,ai-critique}.md`, README
