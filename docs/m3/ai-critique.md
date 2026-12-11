# AI architecture critique (M3)

Source: a separate AI session with read-only access to the repository, 2026-12-11. Input: `docs/adr/0008`, `0010`–`0013`, `src/kv/shard/`, `src/kv/coordinator/`, `src/kv/http.py`, `infra/app.yaml`, `docs/m3/benchmark.md`, the M3 assignment. The transcript below is verbatim.

## Моя позиція

- **Пункт 2 (offset може повторитися, read repair «підсаджує» запис, якого немає в жодному логу) — приймаю.** Перевірено в `src/kv/shard/replica.py` (repair пише лише у store) і `src/kv/shard/leader.py` (`recover` бере хвіст лише з логів фоловерів).
  - Сценарій вузький: непідтверджений запис + read repair на фоловера + крах хоста лідера без fsync до того, як запис потрапив у лог фоловера. Але тоді дві різні версії мають той самий номер, і це тихо.
  - План (M4, разом з HLC): версія = `(epoch лідера, hlc)`, epoch зберігається і росте при кожному старті лідера; read repair іде через лог, а не прямо у store.
- **Пункт 4, частина про catch-up у циклі heartbeat — приймаю.** `src/kv/shard/heartbeat.py` чекає `on_tick` перед наступним heartbeat, тож довгий catch-up (> 6 с) робить здоровий фоловер «мертвим». План (M4): catch-up окремою задачею, heartbeat не блокується.
- **Пункт 6 (методологія бенчмарку) — приймаю частково.**
  - Не згоден, що висновки не підтримуються: `benchmark.md` прямо каже «1 прогін на клітинку, різниця < 15 % throughput / < 50 % p99 — шум», образ вказано в кожному рядку, а повтор A t8 у двох сесіях якраз і виміряв цей шум.
  - Згоден щодо «C повільніший за A на t8»: різниця 10 % — у межах нашого ж правила шуму. Формулювання пом'якшено в M4-ревізії бенчмарку.
- **Пункт 1 (durability) — відхиляю частково.** Знищення дисків при деплої — задекларована не-ціль M3 (spec §3). Друга копія в тій самій AZ — свідомий компроміс заради затримки; втрата обох page cache потребує одночасного краху двох хостів.

---

# M3 replication: independent architecture critique

Scope: ADR-0010..0013, `src/kv/shard/`, `src/kv/coordinator/`, `src/kv/http.py`, `infra/app.yaml`, `docs/m3/benchmark.md`. Ordered by severity. Paths are relative to the repo root.

## 1. "W=2 gives durability" is overstated: two page caches in one AZ, and deploys wipe the disks

- **Claim:** ADR-0012:31 turns fsync off because "an acknowledged write already sits on W=2 replicas". ADR-0010:35 builds the R=2 guarantee on top of that.
- **Evidence:**
  - `log.py:100-102` only calls `flush()`. The bytes reach the OS page cache, not the disk.
  - The leader and r2 share `PublicSubnet1Id` (`infra/app.yaml`, Shard1R1/R2 and Shard2R1/R2). The first follower ack (`leader.py:104-111`, first W-1 to finish) will almost always come from same-AZ r2, not cross-AZ r3.
  - So a typical acked write exists in two volatile page caches in one AZ.
  - ADR-0012:40 and ADR-0009 step 4: every deploy replaces the instances, and the `kvdata` volume dies with them.
- **Why it matters (durability):** the assignment asks for W replicas that "*durably* ack" (Task 4).
  - A correlated failure loses acked writes: AZ-a power or host event, or a simultaneous reboot of r1 and r2.
  - An ordinary deploy loses everything.
  - The W=1/R=3 cell that was benchmarked acks from one page cache.
- **Change:**
  - Group-commit fsync: one `fsync` per `FollowerLink` batch on followers and per write batch on the leader, run off the event loop.
  - Or make the ack AZ-aware: at least one ack must come from the other AZ.
  - Move `/data` to an EBS volume whose lifecycle is separate from the instance.
  - Restate the guarantee honestly: "survives a process crash; does not survive host or AZ loss; does not survive a deploy".

## 2. Correctness bug: versions (offsets) can be reused, and read repair plants writes that exist in no log

- **Claim:** `version = offset` is unique and totally ordered (ADR-0012:18-19, 29).
- **Evidence:**
  1. The leader applies the entry and makes it readable before the quorum answers (`replica.py:58-62`, "visible locally before the quorum answers").
  2. A concurrent R=2 read that includes the leader returns that value. `replicated.py:123-125` then read-repairs it into the follower's store only (`replica.py:45-47`, "the log stays a pure copy").
  3. The leader host crashes with fsync off before the entry reaches any follower's log.
  4. `recover()` (`leader.py:148-162`) rebuilds the tail only from the followers' logs, so offset V is issued again for a different key or value.
  5. Two distinct entries now carry version V. The follower holds a phantom `k@V` that no log contains.
  6. The phantom survives until that follower restarts (the store is rebuilt from the log). Until then, replicas disagree with no way to detect it. There is no anti-entropy (Task 5 was skipped).
  7. With W=1 the same path applies to writes that were *acknowledged*, not only to 503'd ones.
- **Why it matters (correctness):**
  - Max-version conflict resolution is only sound if versions are unique.
  - Reused offsets also break the follower idempotency rule. A follower that already holds an "old" offset V skips the new entry V (`replica.py:37`), so its log silently diverges from the leader's.
- **Change:**
  - Version = `(leader_epoch, offset)`, with the epoch persisted and bumped on every leader start.
  - Followers reject entries from an older epoch, and truncate and refetch on an epoch mismatch.
  - Track a commit index (highest offset acked by W). Serve reads and read repair only up to it, or perform repair by pushing log entries, never by writing directly to the store.

## 3. Consistency claims are stronger than the protocol: not linearizable, no monotonic reads, wrong R=1 staleness bound, retries are not idempotent

- **Claims:**
  - ADR-0011:38: "R=2 never returns a version older than the last 2xx write"; R=1 is at most `KV_MAX_LAG` (100) records + 2 s behind.
  - ADR-0011:37: "a repeated PUT is idempotent".
- **Evidence:**
  - Uncommitted values are visible on the leader (`replica.py:58`), and read repair is fire-and-forget (`replicated.py:125`, `_spawn`). During an in-flight or 503'd write, read A on {r1,r2} returns v2, then a later read B on {r2,r3} returns v1. That is a new-then-old inversion. Quorum intersection only covers *completed* writes, so the guarantee is at most a "regular register", not linearizability. The ABD algorithm fixes this by finishing repair before the read returns.
  - R=1 bound: lag comes from `follower_acks` that the leader ships on its 2 s heartbeat, and the leader counts as "alive" for 6 s after its last heartbeat (`registry.py:129, 146-167`). During that window the coordinator compares against a stale `leader.last_offset`. The real bound is about `MAX_LAG + throughput x (heartbeat + dead_after)`. At ~300 ops/s that is roughly 2 500 records, not 100 + 2 s.
  - A retry after a 503 creates a new entry with a new offset (`replica.py:61`). If another client wrote in between, the retry overwrites it: a lost update. Repeating a PUT gives the same value, but it is not idempotent.
  - `is_new` (201 vs 200) is computed from leader state that includes uncommitted writes (`replica.py:60, 65`), so status codes are wrong under concurrency.
- **Why it matters (correctness, contract):** control questions 2 and 6 are answered with guarantees the code does not provide.
- **Change:**
  - Either make read repair blocking (write back to R before returning), or gate reads at the commit index.
  - Recompute and document the R=1 bound from the real formula.
  - Add a client request id or `If-Match: <version>` for safe retries.

## 4. Leader failure: no automatic path, a manual path that destroys data, and recovery stricter than the quorum

- **Claim:** "one replica can die with no errors to the client, for reads and writes" (ADR-0010:34). "Leader died = 503 until M4" is presented as an acceptable CP choice (ADR-0011:39, ADR-0013:25).
- **Evidence:**
  - Replicas are plain `AWS::EC2::Instance` resources (`infra/app.yaml`, `Shard1R1` onward) with no ASG and no EC2 auto-recovery. `docker --restart=always` (`app.yaml:176`) covers only a process crash.
  - When a host dies, the shard's writes return 503 indefinitely. The only redeploy path replaces every instance and erases every log (ADR-0012:40).
  - `recover()` requires *all* followers alive: `if len(followers) < n - 1: return False` (`leader.py:157`). A leader restart while one follower is down means a write outage, even though leader + 1 follower satisfies W=2. Quorum intersection only needs W-1 followers to recover committed entries.
  - `recover()` and the follower's `catch_up()` run *inside* the heartbeat loop (`heartbeat.py:44`, `app.py:77-84`). A catch-up longer than `dead_after_s`=6 s stops heartbeats, and the coordinator marks a healthy, recovering node dead. Followers then lose their leader (`membership.leader()` is None), which leads to flapping.
  - Benchmark §5 bug #4: R=2 reads return 503 for up to 6 s after *any* replica dies. That directly contradicts ADR-0010:34.
- **Why it matters (availability, operability):** the most likely failure (one EC2 host) has no RTO and no runbook. The documented recovery path loses data.
- **Change:**
  - Recover from any W-1 reachable followers.
  - Move catch-up and recovery out of the heartbeat task (a separate `asyncio.Task`, with heartbeats kept running).
  - Add an EC2 auto-recovery alarm per replica.
  - Write a tested manual-promotion runbook (flip `KV_REPLICA_ROLE`, fence the old leader by epoch, see point 2).
  - Add a read fallback to a third replica when one of R fails, rather than deferring it to M4.

## 5. The single coordinator is a SPOF for both data and control plane, sits in the "bad" AZ, and is the measured bottleneck

- **Claim (ADR-0013:26):** losing AZ-b is survivable; losing AZ-a leaves 1 replica, so only R=1 reads work.
- **Evidence:**
  - The coordinator is also in `PublicSubnet1Id` (`app.yaml:87`). Losing AZ-a takes down the coordinator, both leaders and both r2's. That is a *total* outage, not "R=1 reads only".
  - Replicas learn their followers and their leader only from the coordinator's heartbeat reply (`heartbeat.py:41-43`). Push replication therefore depends on the control plane.
  - If the leader cannot reach the coordinator at boot, `membership` stays empty. `replicate()` then has no sends, so every write returns 503 even though the followers are reachable (`leader.py:96-114`).
  - The registry is in memory (`registry.py:42`). A coordinator restart gives an empty ring and partial read sets, so reads and writes return 503 until every replica has heartbeated.
  - Benchmark §4: one uvicorn process at ~100% of one core in every loaded run. Throughput drops 33-60%.
  - More uvicorn workers would not fix it as is: each worker would hold its own registry, and heartbeats would land on only one of them.
- **Why it matters (availability, performance):** the replication's availability gain is capped by a single, unreplicated t3.micro. Most of the M3 latency regression is coordinator CPU, not replication.
- **Change:**
  - Run at least 2 stateless coordinators behind an NLB, in different AZs.
  - Have replicas heartbeat to all of them; registry state is already rebuildable from heartbeats.
  - Or let replicas discover peers from static config, so the data plane works without the coordinator.
  - Correct ADR-0013's AZ-failure table.

## 6. Benchmark methodology cannot support several of its conclusions

- **Evidence:**
  - Single run per cell (`benchmark.md:3`). §1 mixes two images (`e1c1ad8`, `2c1a146`) and two sessions in one table. The M2 baseline comes from a different deployment and day.
  - By the author's own rule, differences under ~15% throughput or ~50% p99 are noise. The measured session-to-session drift on the same A t8 cell is −14% / p99 +45% (line 48), right at that threshold.
  - Yet "C is now slower than A at t8" (line 47) rests on 230 vs 256 ops/s (lines 16, 20), a 10% gap inside the stated noise.
  - Several "p99 +20-78% at t8" claims are also under the 50% p99 floor.
  - The quorum table (§2) is one session, one thread count, one run.
  - The "calls per op, not ack waits" explanation is labelled a hypothesis but was not tested, though it is cheap to test (coordinator CPU-seconds per op, or `py-spy`).
  - `docs/m3/evidence/bench/` holds four session folders (`20261210T183838Z`, `20261210T222318Z-conntrack-test` besides the two cited). Uncited runs with no stated exclusion reason look like selection.
  - Because the coordinator saturates at t8/t32, the M2-to-M3 comparison mostly measures coordinator CPU, not replication cost (control question 8).
  - No run measures behaviour during a replica kill, which is the whole point of M3.
- **Change:**
  - Run 3+ interleaved runs per cell in one session on one image, re-running M2 in the same session. Report median and min/max.
  - Add one configuration with an unsaturated coordinator (bigger instance) to isolate replication cost.
  - Add a "kill r2 mid-run" scenario reporting error count and p99.
  - State why the uncited sessions were excluded.

## 7. Replication-path implementation risks

- **Evidence:**
  - Synchronous file I/O on the event loop:
    - `log.append` (`log.py:93-102`) runs inside the async write handler (`replica.py:62`).
    - `read_after` opens the file and seeks on every call (`log.py:109`), including every `/internal/log` page and every gap resend.
    - With `KV_LOG_FSYNC=true`, every write would stall *all* requests for one fsync. ADR-0012:21's "more expensive" comparison is therefore an artefact of the implementation, and it was never measured.
  - `FollowerLink._run` drops a failed batch (`leader.py:50-54`). The link resumes only when the next write arrives, so an idle shard leaves a lagging follower dependent on its own pull on heartbeat ticks. That bounds staleness by heartbeat timing again.
  - Delete tombstones and the log are never compacted (ADR-0012:38-39), and `_pos` grows in memory per entry (`log.py:47`). Recovery is a full replay with no snapshot. Restart time grows without bound, which feeds the heartbeat-starvation problem in point 4.
  - `KEEPALIVE_EXPIRY_S = 60` (`http.py:6`) is longer than uvicorn's 5 s idle timeout. This is the open bug #3 `ReadError` (benchmark §5), and the code still ships with it.
- **Why it matters (performance, operability):** the durability fix from point 1 is blocked by an architecture that cannot fsync cheaply, and two open bugs have known one-line causes.
- **Change:**
  - Move log I/O to a dedicated writer thread or `asyncio.to_thread`, with group commit.
  - Keep an fd open for reads.
  - Retry a failed `FollowerLink` batch with backoff, independent of new writes.
  - Set `keepalive_expiry` below the server idle timeout (for example 4 s).
  - Plan snapshot + truncation before M5.
