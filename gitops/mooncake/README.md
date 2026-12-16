# mooncake/

The third tier of HiCache: a Mooncake master and a standalone store, on the
`llm-cpu` pool. Wave 9, gated on `llm-serving=enabled`, so it exists only
while serving does.

```
prefill rank ── L1 GPU ── L2 host RAM (6 GB) ── L3 Mooncake store (8 GB, shared)
                                                     │ KV events
                      Dynamo frontend (KV router) ◀──┘ mooncake-master:5557
```

| Object | What it does |
|--------|--------------|
| Deployment `mooncake-master` | Tracks which KV blocks are in the store. Publishes KV events for the router, and serves metrics on its admin port. One replica, Recreate. |
| Service `mooncake-master` | ClusterIP: RPC 50051, events 5557, admin 9003. Not exposed through the ingress, because the admin port can list keys. |
| PodMonitor `mooncake-master` | Scrapes `master_*` metrics (capacity, usage, keys, evictions) |
| Deployment `mooncake-store` | A `mooncake_client` holding an 8 GB segment. It is the memory behind L3, so L3 isn't tied to the prefill pods. |

- **Who connects.** The prefill workers connect over TCP; there is no RDMA on
  these instances. The frontend subscribes to the master's KV events, so the
  router can count blocks in L3 when it picks a worker.
- **Image.** Mooncake's own image at 0.3.14, the version the SGLang runtime
  image pins. It is 110 MB instead of the runtime's 15.9 GB, which matters on
  the CPU pool's 40 GiB disk.
- **Wiring checks.** The addresses, protocol and page size have to match the
  serving graph. [scripts/verify.py](../../scripts/verify.py) checks that they
  do.

[compatibility.md, HiCache and Mooncake](../../docs/compatibility.md#mooncake) have
the reasoning, and
[deployment.md, section 6](../../docs/deployment.md#6-hicache-and-mooncake) shows
how to check it on a cluster. V14 to V17 in compatibility.md are still open.
