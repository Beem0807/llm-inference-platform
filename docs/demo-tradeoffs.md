# Demo trade-offs

This repository shows **how** to deploy a disaggregated, tensor-parallel LLM
serving stack on EKS. It is not tuned for performance. Every shortcut below was
taken on purpose to keep the GPU bill near $3/hour. Each one names what a
production deployment would do instead.

| Choice here | Why | Production would |
|-------------|-----|------------------|
| **g6.xlarge (1× L4) nodes** | Cheapest AWS GPU that runs the CUDA 13 SGLang image. g4dn's T4 lacks bf16 and FP8, and much of SGLang's kernel stack needs Ampere or newer. | Use multi-GPU nodes (p5/p6, or g6e.12xlarge at minimum) |
| **TP=2 across two nodes** | No 2-GPU instance exists in the g4dn/g5/g6/g6e families. The sizes jump from 1 GPU to 4. Spanning nodes is the only way to show TP on single-GPU hardware. | Keep each TP group inside one node, on NVLink. TP syncs after every layer and is very sensitive to latency. |
| **NIXL over TCP, no EFA** | g6.xlarge has no EFA, and EFA-capable GPU instances start in the tens of dollars an hour | Run NIXL over RDMA (EFA on AWS) so KV moves GPU-to-GPU without going through host memory |
| **A 0.6B model that fits on one GPU many times over** | The aim is to show the mechanics. A tiny model keeps cross-node TP traffic and NIXL transfers small enough to be usable over TCP, cold starts short, and the upload from a laptop quick. Answers and tool calls are weak (compatibility.md, finding 20). | Size TP to the model: use TP where weights + KV cache don't fit on one GPU |
| **Prefill and decode on identical instances** | Keeps the node pool definitions simple. The two pools still scale independently. | Choose per phase: compute-heavy for prefill, memory-bandwidth/HBM-heavy for decode |
| **On-demand, scale-to-zero** | GPU nodes only exist during a demo | Reserved/Savings Plans capacity for the baseline, plus warm pools to hide cold starts |
| **Model uploaded to S3 by a script on a laptop** | One manual prerequisite instead of an in-cluster pipeline, and nothing in the cluster gets write access to the bucket (compatibility.md, finding 12) | A model registry and a CI job that promote a pinned revision into the bucket |
| **EFS for weights, elastic throughput** | Dynamo's documented EKS pattern; one shared copy, read-only for pods | FSx for Lustre, or preloaded local NVMe, once load time at scale matters |
| **Rollout headroom is exactly one extra TP pair per pool** | Each GPU pool may grow from 2 to 4 nodes during a rollout, which fills the 32-vCPU quota exactly, so a model switch has no downtime but nothing else can surge at the same moment | Headroom sized for a rollout plus node replacement, and a stable model alias so clients don't change the `model` name on a switch |
| **Public ALB, IP allowlist only** | Same model as mlops-platform: `inbound-cidrs` from the cluster Secret, never committed | Add authentication (API keys or OIDC) and per-key rate limits in front of the endpoint |

What this means for numbers: latency and throughput measured here reflect
cross-node TCP, not what Dynamo or SGLang can do. The repository makes no
performance claims.
