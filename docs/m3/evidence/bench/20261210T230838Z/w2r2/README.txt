Session 2, image 2c1a146, W2/R2. Two run-bench.sh calls: A (load, t32, t8), then C (t1, t32, SKIP_LOAD=1).
conditions-a.txt / shards-a.txt: A call. conditions.txt / shards.txt: C call (overwritten by run-bench.sh).
coordinator-after-call-c.log.gz: removed from the repo (16.8 MB); the filtered coordinator-after-call-c-non2xx.txt is kept. The after-a-t32 and after-call-a dumps were byte-identical prefixes of it and were dropped; their non2xx summaries are kept.
conntrack.txt: "table full" count, nf_conntrack_count/max, TIME_WAIT timeout per host at each phase. conntrack-samples.txt: count/table_full/coordinator-5xx every ~2 min during the runs.
