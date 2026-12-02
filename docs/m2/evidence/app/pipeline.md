# Deploy from GitHub (M2 task 5.3)

**Result: green.** Deploy run [46935640239](https://github.com/Daria-Korotych/capstone/actions/runs/46935640239), 2026-12-02, image `ec545ab22d10ab2d45c5418f1982110138747090` (merge of PR #4).

## Runs

| Run | Trigger | Result |
|---|---|---|
| [46935534530](https://github.com/Daria-Korotych/capstone/actions/runs/46935534530) ci on `main` | `workflow_dispatch` | test ✅, image ✅ |
| [46935640239](https://github.com/Daria-Korotych/capstone/actions/runs/46935640239) Deploy | `workflow_dispatch` | all steps ✅ |
| [46932156577](https://github.com/Daria-Korotych/capstone/actions/runs/46932156577) Deploy (PR #3 image) | `workflow_dispatch` | ❌ verify 6/8, see below |

- Both runs were started by hand: a GitHub incident ("Webhooks and Actions", opened 16:26 UTC) dropped `push`, `pull_request` and `workflow_run` events. Same workflows, same steps.

## verify-app.sh (from the run log)

```text
PASS stack complete
PASS 3 running instances
PASS shard sg has no 0.0.0.0/0 ingress
PASS shard-1 8081 times out from outside
PASS shard-2 8081 times out from outside
PASS coordinator /health (<=90s)
PASS /shards lists 2 (<=60s)
PASS smoke
```

## After "Close CI access"

- Stack parameter `CiCidr` = empty.
- Coordinator SG: 8080 from 1 CIDR (operator) + shard SG; 22 from 1 CIDR (operator). No runner rule left.
- `GET /health` from the operator: `{"status":"ok","mode":"sharded","shards":2}`.

## The failed run before it

- Run 46932156577: shard-2 could not pull the image from GHCR (`Head ".../manifests/<sha>": EOF`, same incident). UserData had no retry, so no container, `/shards` listed 1, verify failed and the job went red. "Close CI access" still ran.
- Fix: PR #4 retries the pull 10 times, 15 s apart.
