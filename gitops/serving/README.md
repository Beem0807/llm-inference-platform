# serving/

The inference graph: one `DynamoGraphDeployment`, `qwen3`, in `llm-serving`.
Wave 10, gated on `llm-serving=enabled`. Removing
`llm-serving` deletes the graph, and Karpenter removes the empty GPU nodes 10
minutes later.

```
Frontend (llm-cpu)        OpenAI-compatible HTTP, tokenizer, KV-aware router
   │ prompt
   ▼
prefill (llm-gpu-prefill) TP=2 across 2 × g6.2xlarge, SGLang, HiCache
   │ KV cache over Mooncake TE (TCP)
   ▼
decode (llm-gpu-decode)   TP=2 across 2 × g6.xlarge, SGLang
   │ tokens
   ▼
Frontend → client
```

| Component | Runs on | Notes |
|-----------|---------|-------|
| Frontend | `llm-cpu` | Router with `--shared-cache-type hicache`, so it also counts blocks held in Mooncake |
| Prefill | 2 GPU nodes, 1 rank each | A small `--mem-fraction-static` (per model, `config/model.yaml`) so the lower cache tiers get used, plus a 6 GB host tier and Mooncake as L3 |
| Decode | 2 GPU nodes, 1 rank each | No host cache |

- **Model.** The workers load `s3://<bucket>/<model>/<revision>` with the
  Run:ai Model Streamer, straight into GPU memory. The frontend's init
  container copies only the tokenizer and config files. `HF_HUB_OFFLINE=1`
  makes any attempt to reach Hugging Face fail rather than quietly download.
- **Identity.** Every component runs as `model-reader`, the one
  ServiceAccount the platform's read-only S3 role trusts. The file also
  carries the Kubernetes-discovery Role the operator would otherwise attach
  to its own ServiceAccount.
- **Startup.** Workers wait for the model's `_COMPLETE` marker in S3 before
  starting.
- **Which model.** It comes from `config/model.yaml`'s `serving` entry, through
  a git files generator.
- **Shape.** Adapted from Dynamo's `disagg-multinode.yaml` example at v1.7.1,
  with one L4 per node
  ([compatibility.md](../../docs/compatibility.md#tensor-parallelism-across-nodes)).
- **Scheduling.** Grove and KAI place both ranks of a TP pair together, or
  neither.

| Concept | Finding |
|---------|---------|
| Tensor parallelism across nodes | [Tensor parallelism across nodes](../../docs/compatibility.md#tensor-parallelism-across-nodes) |
| HiCache in disaggregated mode | [HiCache](../../docs/compatibility.md#hicache) |
| KV transfer, and why not NIXL | [KV transfer](../../docs/compatibility.md#kv-transfer) |
| What the operator sets up, and what this file adds | [What the operator sets up](../../docs/compatibility.md#what-the-operator-sets-up) |
| The model and its flags | [Qwen3-0.6B](../../docs/compatibility.md#qwen3-06b) |
| Loading from S3 | [Model loading](../../docs/compatibility.md#model-loading) |
