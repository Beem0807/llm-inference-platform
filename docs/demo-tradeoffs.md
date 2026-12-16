# Demo trade-offs

This repository shows how to deploy a disaggregated, tensor-parallel LLM
serving stack on EKS. It is not tuned for performance. The choices below keep
the GPU cost down; each names what a production deployment would do instead.

| Choice here | Why | Production would |
|-------------|-----|------------------|
| **Single-L4 g6 nodes** (g6.xlarge for decode, g6.2xlarge for prefill), with same-sized single-A10G g5 as a fallback | The cheapest AWS GPUs that run the CUDA 13 SGLang image; g5 only when EC2 has no g6 capacity. Prefill uses g6.2xlarge for its memory ([compatibility.md, HiCache](compatibility.md#hicache)). | Use multi-GPU nodes |
| **TP=2 across two nodes** | The g5/g6/g6e families jump from 1 GPU to 4, so spanning nodes is the only way to show TP on single-GPU instances | Keep each TP group inside one node, on NVLink |
| **KV transfer over TCP, no EFA** | The g5/g6 sizes used here have no EFA, so Mooncake's transfer engine runs over TCP ([KV transfer](compatibility.md#kv-transfer)) | RDMA (EFA on AWS) for the prefill → decode hop |
| **A 0.6B model** | Keeps transfers, cold starts and the upload small. At this size TP=2 and disaggregation are shown working, not needed: one GPU would serve it faster. Answers and tool calls are weak ([Qwen3-0.6B](compatibility.md#qwen3-06b)). `qwen3-8b` is defined in `config/model.yaml` for a model where TP=2 does real work, but not served ([Qwen3-8B](compatibility.md#qwen3-8b)). | Size the model and TP to the use case: TP when the weights and KV cache outgrow one GPU |
| **Prefill and decode on the same GPU type** | Keeps the node pools nearly identical | Pick hardware separately for prefill (compute) and decode (memory bandwidth) |
| **On-demand, scale-to-zero** | GPU nodes only exist during a demo | Reserved capacity for the baseline |
| **Model uploaded to S3 from a laptop** | One manual step, and nothing in the cluster can write to the bucket ([Model loading](compatibility.md#model-loading)) | A model registry and a CI job that promote a pinned revision |
| **Weights streamed from S3 on every start** | No shared volume or copy step; the Run:ai Model Streamer reads straight into GPU memory, the ranks of a TP pair splitting the reads. The serving pods hold a read-only S3 role. | The same pattern scales; at hundreds of GB add a node-local cache, or FSx for Lustre with the same streamer |
| **Rollouts with downtime** | A spec change replaces both TP pairs; the DGD has no surge setting ([What the operator sets up](compatibility.md#what-the-operator-sets-up)) | A second DGD brought up beside the first and traffic switched behind a stable model alias |
| **A small prefill GPU KV pool** | `--mem-fraction-static` set per model (0.2 for 0.6B, 0.5 for 8B), so demo traffic reaches the host-RAM and Mooncake tiers ([HiCache](compatibility.md#hicache)) | Give the GPU pool what's left after weights and activations |
| **One Mooncake master and one 8 GB store, over TCP** | Enough to show a shared L3 tier and tier-aware routing ([Mooncake](compatibility.md#mooncake)) | Mooncake's HA mode, more stores, RDMA |
| **Public ALB with an IP allowlist only** | `inbound-cidrs` from the cluster Secret, failing closed ([Public endpoint](compatibility.md#public-endpoint)) | Authentication, rate limits and a WAF, or a private endpoint |

Latency and throughput measured here reflect cross-node TCP on small GPUs. The
repository makes no performance claims.
