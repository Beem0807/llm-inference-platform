# Deployment

This repository is a **platform consumer**. It assumes a running
[eks-gitops-platform](https://github.com/Beem0807/eks-gitops-platform) cluster
and adds nothing until the platform's `optional/llm/` Application is applied.

Sections are added as each phase lands.

---

## 1. Prerequisites (once per AWS account)

### GPU availability and quota

g6.xlarge must be offered in the cluster's region, and the account needs vCPU
quota for it. Serving runs four nodes × 4 vCPU = 16 vCPU. Request 32: during a
rollout without downtime, each pool briefly runs a second TP pair beside the
first ("Rollouts without downtime" below).

```bash
REGION=ap-south-1

# Which AZs offer g6.xlarge?
aws ec2 describe-instance-type-offerings --region "$REGION" \
  --location-type availability-zone \
  --filters Name=instance-type,Values=g6.xlarge \
  --query 'InstanceTypeOfferings[].Location' --output text

# Current quota: "Running On-Demand G and VT instances" (counted in vCPUs)
aws service-quotas get-service-quota --region "$REGION" \
  --service-code ec2 --quota-code L-DB2E81BA \
  --query 'Quota.Value'

# Request 32 if it is lower. Approval can take from minutes to days.
aws service-quotas request-service-quota-increase --region "$REGION" \
  --service-code ec2 --quota-code L-DB2E81BA --desired-value 32
```

The AZs printed above must overlap with the platform's private subnets, which
are the ones Karpenter selects through `karpenter.sh/discovery`.

### Platform-side changes

In `eks-gitops-platform`:

- `optional/llm/`: the `llm` AppProject and the app-of-apps Application.
- For the model cache (compatibility.md, finding 12): the Crossplane
  `provider-aws-efs` and its role, the `<cluster>-efs-mount-targets` NFS
  security group, the read-only `<cluster>-llm-model-loader` role, the S3
  gateway endpoint, and the EFS CSI driver (`gitops/storage/efs-csi-driver/`).

Apply the Terraform, then refresh the cluster Secret so it carries the
`llm-model-loader-role-arn`, `private-subnet-ids` and
`efs-mount-target-security-group-id` annotations:

```bash
cd terraform && terraform apply && ./scripts/upgrade.sh
```

On your machine, for the upload in section 4: `aws`, `kubectl`, and the Hugging
Face CLI (`pip install -U huggingface_hub`, which provides `hf`).

## 2. Enable

```bash
# Who may reach the public endpoint - never committed, see demo-tradeoffs.md
kubectl annotate secret -n argocd -l argocd.argoproj.io/secret-type=cluster \
  llm-demo-inbound-cidrs="$(curl -s https://checkip.amazonaws.com)/32" --overwrite

# From the eks-gitops-platform checkout
kubectl apply -f optional/llm/llm-project.yaml
kubectl apply -f optional/llm/llm-platform.yaml

kubectl get applications -n argocd -l app.kubernetes.io/part-of=llm-inference-platform
```

## 3. Phase 1: verify the GPU foundation

After ArgoCD reports `llm-nodepools-*` and `llm-gpu-operator-*` Synced and
Healthy:

```bash
# Karpenter accepted the NodeClass (AMI, subnets and security groups resolved)
kubectl get ec2nodeclass llm-inference -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}'; echo
kubectl get nodepools llm-gpu-prefill llm-gpu-decode llm-cpu

# Operator and NFD master are running on core nodes
kubectl get pods -n gpu-operator -o wide
```

No GPU node exists yet. Karpenter launches one only when a pod requests
`nvidia.com/gpu`, which first happens when the phase 2 workers are scheduled.

### When the first GPU nodes come up

GPU feature discovery labels each GPU node with what its driver supports. Check
these while the SGLang image is still pulling:

```bash
kubectl get nodes -l nvidia.com/gpu.present=true \
  -L llm-inference/role \
  -L nvidia.com/gpu.product \
  -L nvidia.com/cuda.driver-version.full \
  -L nvidia.com/cuda.runtime-version.major
```

Expected: role `prefill` or `decode`, product `NVIDIA-L4`, and a CUDA runtime
major of **13 or higher**. That is the highest CUDA version the AMI's driver
supports, and the `sglang-runtime` image is built for CUDA 13.0.

| Symptom | Likely cause |
|---------|--------------|
| NodeClaim stuck, events show `VcpuLimitExceeded` | G-instance quota not approved yet (finding 9) |
| GPU node Ready but has no `nvidia.com/*` labels | GPU Operator operands are still starting: wait for `nvidia-operator-validator` to complete on that node |
| `cuda.runtime-version.major` below 13 | The AMI's driver is too old for CUDA 13.0 (V2): pin a newer AMI alias in the EC2NodeClass |
| Worker pod Pending with `Insufficient nvidia.com/gpu` on a labelled node | Device plugin not advertising the GPU (V2b): set `cdi.enabled: true` in the GPU Operator values |

## 4. Phase 2: serving

### First, the model cache

Enabling the llm Application already created the S3 bucket `nabeem-llm-models`
and the EFS file system `llm-models` with a mount target per private subnet
(`gitops/model-store/model-store-aws.yaml`). Put the model in place:

```bash
./scripts/upload-model.sh
```

The script:

1. waits for the bucket, the file system and the mount targets to be Ready;
2. downloads the model named in `config/model.yaml` (`Qwen/Qwen3-0.6B` at
   commit `c1899de2`, 1.5 GB) and uploads it to
   `s3://nabeem-llm-models/qwen3-0.6b/<sha>/`, writing `_COMPLETE` last;
3. annotates the cluster Secret with the file system ID and labels it
   `llm-model=available` (finding 19).

It's safe to re-run: each step checks first. The label creates the model-cache
Application. Its Job copies S3 → EFS through the gateway endpoint in well under
a minute:

```bash
kubectl get crossplane -n llm-serving           # Bucket, FileSystem, MountTargets
kubectl get pv llm-models; kubectl get pvc -n llm-serving llm-models
kubectl logs -n llm-serving -l app.kubernetes.io/name=model-cache -f
kubectl get job -n llm-serving -l app.kubernetes.io/name=model-cache   # COMPLETIONS 1/1
```

| Symptom | Likely cause |
|---------|--------------|
| The script times out waiting for a MountTarget | Its conditions show AccessDenied: the platform's `provider-aws-efs` ENI permissions (V9) |
| `llm-model-cache-*` Application not generated | The label is missing, or `llm-model-loader-role-arn` isn't on the cluster Secret (run the platform's `upgrade.sh`) |
| Copy Job pod stuck in `ContainerCreating`, `MountVolume.SetUp failed` | NFS blocked or DNS not resolving the mount target (V10): check the `<cluster>-efs-mount-targets` group is on the mount targets |
| Copy Job fails with `AccessDenied` on S3 | The ServiceAccount annotation is missing or names the wrong role |

### Then the graph

Sync order: Grove and KAI (wave 1), the Dynamo operator (wave 2), then the
`qwen3` DynamoGraphDeployment (wave 10). It only deploys once the cluster
Secret carries both `llm-model=available` and `llm-serving=enabled` (see
"Turning serving on and off" below). On a cold cluster, expect roughly 15
minutes from the DGD's creation to the first token. Five nodes have to launch,
the GPU Operator validates each GPU node, and each GPU node pulls the 16 GB
image. The model itself loads from EFS. Each worker's `wait-for-model` init
container blocks until the copy Job's `_COMPLETE` marker is there.

### Watch it come up

```bash
# Control plane
kubectl get pods -n dynamo-system -o wide     # dynamo operator + grove
kubectl get pods -n kai-scheduler -o wide     # kai operator, scheduler, binder, ...

# The graph and what it expanded into
kubectl get dynamographdeployment -n llm-serving
kubectl get podcliquesets,podcliques,podgangs -n llm-serving

# Nodes: 2 prefill + 2 decode + 1 cpu
kubectl get nodeclaims -o wide
kubectl get pods -n llm-serving -o wide
```

Then the label check from section 3 (driver, V2), once the GPU nodes are Ready.

### Is it serving?

```bash
kubectl port-forward -n llm-serving svc/qwen3-frontend 8000:8000 &

curl -s localhost:8000/v1/models | jq

curl -s localhost:8000/v1/chat/completions -H 'Content-Type: application/json' -d '{
  "model": "Qwen/Qwen3-0.6B",
  "messages": [{"role": "user", "content": "In one sentence: what is disaggregated inference?"}],
  "max_tokens": 64
}' | jq -r '.choices[0].message.content'

# Thinking is off by default (finding 20). Ask for it, and it comes back in
# reasoning_content, separate from the answer.
curl -s localhost:8000/v1/chat/completions -H 'Content-Type: application/json' -d '{
  "model": "Qwen/Qwen3-0.6B",
  "messages": [{"role": "user", "content": "Is 391 prime?"}],
  "chat_template_kwargs": {"enable_thinking": true},
  "max_tokens": 512
}' | jq '.choices[0].message | {reasoning_content, content}'
```

The Service name follows the operator's `<dgd>-<component>` convention. If it
differs, `kubectl get svc -n llm-serving` shows it. The public endpoint is
phase 3.

### Confirming each concept is actually in play

| Concept | Evidence |
|---------|----------|
| Prefill/decode split | The request appears in **both** a prefill and a decode worker log |
| TP=2 across nodes | Each worker gang has two pods on two different nodes; rank 0's log reports TP size 2 |
| NIXL over TCP | Decode log shows KV transfers completing from the prefill bootstrap address (V4) |
| KV-aware routing | Frontend log/metrics show KV events received from workers, and routing decisions with overlap scores |
| Gang scheduling | `kubectl get podgangs -n llm-serving` lists one gang per worker group; both pods bind together |
| Model from EFS, not Hugging Face | Worker logs load from `/models/qwen3-0.6b/c1899de2…`, and with `HF_HUB_OFFLINE=1` set nothing fails on a Hugging Face lookup (V8) |

### Rollouts without downtime

Each GPU pool is limited to 4 nodes, twice the 2 that serving uses. When a
worker's spec changes (a new model, a new flag), the Dynamo operator starts the
new TP=2 pair beside the old one and retires the old pair only once the new one
is serving (finding 17). Karpenter launches the two extra nodes per pool for the
rollout and removes the emptied ones `consolidateAfter` (10 minutes) later.
Steady state stays at 4 GPUs; only the rollout briefly runs 8.

That needs the full 32-vCPU G-instance quota (finding 9). With 16, the new
pair's nodes fail with `VcpuLimitExceeded`, and the old pair simply keeps
serving. Then, or if a rollout ever wedges, fall back to taking the graph down:

```bash
kubectl delete dynamographdeployment qwen3 -n llm-serving
# ArgoCD (selfHeal) recreates it from Git with the new spec
```

That costs a few minutes of downtime. That the operator rolls both multinode
groups this way, decode as well as prefill, is open check V11.

```bash
# Watch a rollout: the second pair per pool, then the old one draining away
kubectl get pods -n llm-serving -o wide -w
kubectl get nodeclaims -w
```

### Changing the model

`config/model.yaml` separates two decisions, made in two pull requests:

| Key | Meaning | Effect of changing it |
|---|---|---|
| `models` | **Staged**: every entry has its own copy Job and sits on EFS ready | Adding one copies it; nothing is served |
| `serving` | **Served**: the one entry the graph loads | Workers roll over to it with no downtime |

**1. Pick a model that fits.**
- Attention heads and KV heads must both divide by the TP size (2).
- Weights plus KV cache per rank must fit a 24 GB L4.
- Pick its tool-call and reasoning parsers from Dynamo's `tool-call-parsing.mdx`
  and `reasoning-parsing.mdx`. Set `reasoningParser: ""` for a model that
  doesn't think.

**2. Stage it (PR 1).** Add an entry under `models:` with its full 40-character
`revision`, and leave `serving` alone. Then upload it:

```bash
./scripts/upload-model.sh qwen3-1.7b     # the key you added
```

Merging renders a new copy Job, `model-cache-<key>-<sha8>`, which copies to
`/models/<key>/<sha>/` beside the current model. Order doesn't matter: merged
first, the Job waits for the upload's `_COMPLETE` marker for up to 2 hours.
`python3 scripts/verify.py` checks the entry.

```bash
kubectl get job -n llm-serving -l llm-inference/model=qwen3-1.7b   # COMPLETIONS 1/1
```

**3. Serve it (PR 2).** Once that Job is Complete, set `serving: qwen3-1.7b`
and merge. ArgoCD updates the graph with the new `--model-path`, served name
and parsers, and the workers roll over as described above. Nothing is
downloaded or copied at this point. Each worker's `wait-for-model` init
container also makes it safe to merge PR 2 early: the new workers wait for the
copy while the old ones keep serving.

**Rollback** means setting `serving` back. The old model is still staged, so the
rollback is another rollout with no copy. Remove an entry from `models` once it
is no longer needed. That prunes its Job, but its files stay in S3 and on EFS
until you delete them.

**Give each model its own `servedName`.** During a rollout, old and new workers
are up together. Under different names they can't be mixed up. Under the same
name, a new prefill worker could hand its KV cache to an old decode worker with
different weights. Clients switch by sending the new name in `model`. A stable
alias in front of the frontend would hide that, and is out of scope here.

What triggers a copy is a Git change to `models`, not an upload (compatibility.md,
finding 12). An upload that no entry points to does nothing in the cluster.

### Turning serving on and off

The serving Application only exists while the cluster Secret carries
`llm-serving=enabled`. Everything else (operators, node pools) stays installed
and costs nothing without GPU nodes.

```bash
# On: Application created, DGD deployed, 4 GPU nodes + 1 CPU node launched
kubectl label secret -n argocd -l argocd.argoproj.io/secret-type=cluster llm-serving=enabled

# Off: Application and DGD deleted (finalizer cascade); Karpenter removes the
# empty nodes 10 minutes later
kubectl label secret -n argocd -l argocd.argoproj.io/secret-type=cluster llm-serving-

# Confirm nothing GPU is left
kubectl get nodeclaims
```

`llm-model=available` stays: the model in S3 and EFS costs cents a month and
saves the copy next time. Remove it only if the file system is recreated
(finding 19). After that, delete the old PersistentVolume and re-run
`scripts/upload-model.sh`.
