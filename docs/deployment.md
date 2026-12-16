# Deployment

This repository is a **platform consumer**. It assumes a running
[eks-gitops-platform](https://github.com/Beem0807/eks-gitops-platform) cluster
and adds nothing until the platform's `optional/llm/` Application is applied.

---

## 1. Prerequisites (once per AWS account)

### GPU availability and quota

g6.xlarge (decode) and g6.2xlarge (prefill), or their g5 fallbacks (g5.xlarge,
g5.2xlarge), must be offered in the cluster's region, and the account needs
vCPU quota for them; both families count against the same quota. Serving runs 24 vCPU
(2 × 8 + 2 × 4). A rollout can reach 48 ("Rollouts" below).

```bash
REGION=ap-south-1

# Which AZs offer the two GPU instance types?
aws ec2 describe-instance-type-offerings --region "$REGION" \
  --location-type availability-zone \
  --filters Name=instance-type,Values=g6.xlarge,g6.2xlarge,g5.xlarge,g5.2xlarge \
  --query 'InstanceTypeOfferings[].[InstanceType,Location]' --output text

# Current quota: "Running On-Demand G and VT instances" (counted in vCPUs)
aws service-quotas get-service-quota --region "$REGION" \
  --service-code ec2 --quota-code L-DB2E81BA \
  --query 'Quota.Value'

# Request more if it is lower: 24 to serve, 48 for rollouts.
aws service-quotas request-service-quota-increase --region "$REGION" \
  --service-code ec2 --quota-code L-DB2E81BA --desired-value 48
```

The AZs printed above must overlap with the platform's private subnets, which
are the ones Karpenter selects through `karpenter.sh/discovery`.

### Platform-side changes

In `eks-gitops-platform`:

- `optional/llm/`: the `llm` AppProject and the app-of-apps Application.
- For loading the model ([compatibility.md, Model loading](compatibility.md#model-loading)):
  the read-only `<cluster>-llm-model-reader` role, trusted by the serving
  pods' `llm-serving/model-reader` ServiceAccount, and the S3 gateway
  endpoint.

Apply the Terraform, then refresh the cluster Secret so it carries the
`llm-model-reader-role-arn` annotation:

```bash
cd terraform && terraform apply && ./scripts/upgrade.sh
```

On your machine, for the scripts in section 4: `aws`, `kubectl`, the Hugging
Face CLI `hf` (`pip install -U huggingface_hub`), `curl` and `jq`. The scripts
check for these first and say how to install any that are missing; the full
list is in [scripts/README.md](../scripts/README.md#prerequisites).

## 2. Enable

```bash
# Who may reach the public endpoint - never committed. Required: without it
# the Ingress fails closed and no ALB is created (section 5).
kubectl annotate secret -n argocd -l argocd.argoproj.io/secret-type=cluster \
  llm-demo-inbound-cidrs="$(curl -s https://checkip.amazonaws.com | tr -d '\n')/32" --overwrite

# From the eks-gitops-platform checkout
kubectl apply -f optional/llm/llm-project.yaml
kubectl apply -f optional/llm/llm-platform.yaml

kubectl get applications -n argocd -l app.kubernetes.io/part-of=llm-inference-platform
```

### The cluster Secret: where the switches live

Nothing that turns this repository on or off is in Git. Everything is a label
or annotation on the **ArgoCD cluster Secret**, the one Secret in `argocd`
labelled `argocd.argoproj.io/secret-type: cluster`. The platform's
`bootstrap.sh` creates it.

Every ApplicationSet here uses a cluster generator, which creates an
Application for each cluster Secret whose labels match its selector. Adding a
label creates an Application, and removing it deletes the Application (and,
through its finalizer, what it deployed):

```yaml
generators:
  - clusters:
      selector:
        matchLabels:
          argocd.argoproj.io/secret-type: cluster
          llm-serving: enabled
```

| Key | Kind | Set by | What it does |
|---|---|---|---|
| `llm-serving=enabled` | label | `upload-model.sh` (on); you (off) | Serving graph, Mooncake and public ALB on/off: the GPU spend |
| `llm-demo-inbound-cidrs` | annotation | you | Who may reach the ALB (section 5) |
| `llm-model-reader-role-arn` | annotation | platform `bootstrap.sh` / `upgrade.sh` | The serving pods' read-only S3 role |

`-l argocd.argoproj.io/secret-type=cluster` selects the Secret without needing
its name (`<cluster>-<region>`):

```bash
# What is set right now
kubectl get secret -n argocd -l argocd.argoproj.io/secret-type=cluster --show-labels
kubectl get secret -n argocd -l argocd.argoproj.io/secret-type=cluster \
  -o jsonpath='{.items[0].metadata.annotations}' | jq

# Add or change a label; a trailing "-" removes it
kubectl label secret -n argocd -l argocd.argoproj.io/secret-type=cluster llm-serving=enabled --overwrite
kubectl label secret -n argocd -l argocd.argoproj.io/secret-type=cluster llm-serving-
```

A label rather than a commit, because turning GPUs on for a demo is an
operational switch, not configuration. Editing the generated Application
instead doesn't work: the ApplicationSet controller owns it and reverts the
change. mlops-platform gates its serving the same way (`mlops-model=available`).

**After running the platform's `upgrade.sh`, check the switches are still
there.** It re-applies the whole Secret with client-side `kubectl apply`. That
only removes fields an earlier apply set, so labels and annotations added with
`kubectl label` or `kubectl annotate` should survive. Confirm with the
`--show-labels` command above. If they ever go missing, serving switches itself
off and the ALB goes away. Set them again; the model in S3 is unaffected.

## 3. Verify the GPU foundation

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
`nvidia.com/gpu`, which first happens when the workers are scheduled (section 4).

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
| NodeClaim stuck, events show `VcpuLimitExceeded` | Over the G-instance vCPU quota ([Node pools](compatibility.md#node-pools)) |
| GPU node Ready but has no `nvidia.com/*` labels | GPU Operator operands are still starting: wait for `nvidia-operator-validator` to complete on that node |
| `cuda.runtime-version.major` below 13 | The AMI's driver is too old for CUDA 13.0 (V2): pin a newer AMI alias in the EC2NodeClass |
| Worker pod Pending with `Insufficient nvidia.com/gpu` on a labelled node | Device plugin not advertising the GPU (V2b): set `cdi.enabled: true` in the GPU Operator values |

## 4. Serving

In order. `upload-model.sh` and the smoke test are the only commands you run.

| Step | You run | What happens |
|---|---|---|
| 1 | `./scripts/upload-model.sh` | Model uploaded to S3, then `llm-serving=enabled` set |
| 2 | (nothing) | Mooncake, the serving graph and the public ALB are created; 4 GPU nodes + 2 CPU nodes launch |
| 3 | (watch) | Nodes launch, images pull, workers stream the model from S3 |
| 4 | `./scripts/smoke-test.sh` | End-to-end check, through the ALB (section 5) or a port-forward |

### Step 1: put the model in S3 and turn serving on

Check `llm-demo-inbound-cidrs` is set (section 2) first; the script warns if
it isn't.

Enabling the llm Application already created the S3 bucket `nabeem-llm-models`
(`gitops/model-store/model-store-aws.yaml`). Upload the model:

```bash
./scripts/upload-model.sh
```

The script waits for the bucket to be Ready, downloads the model named in
`config/model.yaml` (`Qwen/Qwen3-0.6B` at commit `c1899de2`, 1.5 GB) and
uploads it to `s3://nabeem-llm-models/qwen3-0.6b/<sha>/`, writing `_COMPLETE`
last. It's safe to re-run. Because `qwen3-0.6b` is the model `serving`
names, it then labels the cluster Secret `llm-serving=enabled`. With
`NO_SERVE=1`, or for any other model key, it only uploads.

```bash
kubectl get crossplane -n llm-serving    # the Bucket and its settings, Ready
aws s3 ls s3://nabeem-llm-models/qwen3-0.6b/ --recursive | tail -3
```

### Step 2: what the label creates

`llm-serving=enabled` creates the Mooncake Application (wave 9, section 6), the serving
Application with the `qwen3` DynamoGraphDeployment and the `model-reader`
ServiceAccount (wave 10), and the ingress Application with its ALB
(section 5). Set by hand before an upload has finished, it is safe but
wasteful: the GPU nodes come up and the workers wait for `_COMPLETE`. Grove, KAI and the
Dynamo operator (waves 1-2) are already running from section 2.

### Step 3: watch it come up

On a cold cluster six nodes launch, the GPU Operator validates each GPU node,
and each GPU node pulls the 16 GB image. Each worker's `wait-for-model` init
container checks S3 for `_COMPLETE`, then SGLang pulls the config and
tokenizer files and streams the weights into GPU memory. The frontend's
`fetch-model-config` init container copies the same small files.

```bash
# Control plane
kubectl get pods -n dynamo-system -o wide     # dynamo operator + grove
kubectl get pods -n kai-scheduler -o wide     # kai operator, scheduler, binder, ...

# The graph and what it expanded into
kubectl get dynamographdeployment -n llm-serving
kubectl get podcliquesets,podcliques,podgangs -n llm-serving

# Nodes: 2 prefill + 2 decode + 2 cpu
kubectl get nodeclaims -o wide
kubectl get pods -n llm-serving -o wide

# Every serving pod runs as model-reader (V21)
kubectl get pods -n llm-serving -o custom-columns=NAME:.metadata.name,SA:.spec.serviceAccountName

# The streamer at work (V19)
kubectl logs -n llm-serving <prefill-pod> | grep -iE "Runai Model Streamer|metadata ready|Loading weights took"
```

| Symptom | Likely cause |
|---------|--------------|
| Worker stuck in `Init`, log says `waiting for s3://…/_COMPLETE` | The label was set by hand and the upload hasn't run or finished: step 1 |
| Init container or worker logs `AccessDenied` | The pod isn't running as `model-reader`, or the cluster Secret lacks `llm-model-reader-role-arn` (run the platform's `upgrade.sh`) |
| Worker fails importing `runai_model_streamer` or with an unsupported `s3://` scheme | The S3 plugin is missing from the image (V19) |
| Frontend never lists the model; its log mentions a tokenizer file it can't fetch | The metadata copy is missing a file or is from another revision (V20) |

Then the label check from section 3 (driver, V2), once the GPU nodes are Ready.

### Step 4: is it serving?

```bash
kubectl port-forward -n llm-serving svc/qwen3-frontend 8000:8000 &

curl -s localhost:8000/v1/models | jq

curl -s localhost:8000/v1/chat/completions -H 'Content-Type: application/json' -d '{
  "model": "Qwen/Qwen3-0.6B",
  "messages": [{"role": "user", "content": "In one sentence: what is disaggregated inference?"}],
  "max_tokens": 64
}' | jq -r '.choices[0].message.content'

# Thinking is off by default ([Qwen3-0.6B](compatibility.md#qwen3-06b)). Ask for it, and it comes back in
# reasoning_content, separate from the answer.
curl -s localhost:8000/v1/chat/completions -H 'Content-Type: application/json' -d '{
  "model": "Qwen/Qwen3-0.6B",
  "messages": [{"role": "user", "content": "Is 391 prime?"}],
  "chat_template_kwargs": {"enable_thinking": true},
  "max_tokens": 512
}' | jq '.choices[0].message | {reasoning_content, content}'
```

The Service name follows the operator's `<dgd>-<component>` convention. If it
differs, `kubectl get svc -n llm-serving` shows it.

Or run every check at once, through the port-forward or the public ALB:

```bash
LLM_ENDPOINT=http://localhost:8000 ./scripts/smoke-test.sh
./scripts/smoke-test.sh            # https://llm.platform.<domain>, see section 5
```

### Checking each part

| Concept | Evidence |
|---------|----------|
| Prefill/decode split | The request appears in **both** a prefill and a decode worker log |
| TP=2 across nodes | Each worker gang has two pods on two different nodes; rank 0's log reports TP size 2 |
| NIXL over TCP | Decode log shows KV transfers completing from the prefill bootstrap address (V4) |
| KV-aware routing | Frontend log shows it receiving the workers' KV events |
| Gang scheduling | `kubectl get podgangs -n llm-serving` lists one gang per worker group |
| Model from S3 | Worker logs show `Loading safetensors using Runai Model Streamer` for `s3://nabeem-llm-models/qwen3-0.6b/c1899de2…` (V8, V19) |
| HiCache + Mooncake | Section 6 |

### Rollouts

The DGD has no surge setting. The 1.7.1 operator is documented to keep old
prefill workers until the new ones serve, so each GPU pool is capped at 4
nodes, twice what serving uses, to leave room for the new pair ([What the operator sets up](compatibility.md#what-the-operator-sets-up)).
Whether both groups roll this way is V11. A full rollout of both pairs needs
48 vCPU of G-instance quota; at 32, only the decode pair fits beside the old
one ([Node pools](compatibility.md#node-pools)). If quota or the operator doesn't allow it, take the graph down and let ArgoCD recreate it, with downtime:

```bash
kubectl delete dynamographdeployment qwen3 -n llm-serving
# ArgoCD (selfHeal) recreates it from Git with the new spec
```

```bash
# Watch a rollout
kubectl get pods -n llm-serving -o wide -w
kubectl get nodeclaims -w
```

### Changing the model

`config/model.yaml` lists the models that may be served and names the one that
is:

| Key | Meaning | Effect of changing it |
|---|---|---|
| `models` | Every model that may be served, each uploaded to S3 by `upload-model.sh` | Adding one serves nothing |
| `serving` | The one entry the graph loads from S3 | Workers roll over to it |

**1. Pick a model that fits.**
- Attention heads and KV heads must both divide by the TP size (2).
- Weights plus KV cache per rank must fit a 24 GB L4, and its
  `prefillMemFraction` must cover half the weights plus a KV pool
  ([HiCache](compatibility.md#hicache)).
- Pick its tool-call and reasoning parsers from Dynamo's `tool-call-parsing.mdx`
  and `reasoning-parsing.mdx`. Set `reasoningParser: ""` for a model that
  doesn't think.

**2. Add and upload it.** Add an entry under `models:` with its full
40-character `revision`, and upload it. It isn't the served model yet, so the
script only uploads:

```bash
./scripts/upload-model.sh qwen3-8b       # the key you added
```

It lands at `s3://nabeem-llm-models/<key>/<sha>/` beside the current model.
`python3 scripts/verify.py` checks the entry. `qwen3-8b` is already defined;
its 16.4 GB pass through the machine running the script twice (download, then
upload), so from a slow connection run it from CloudShell or an EC2 instance
in the cluster's region instead.

**3. Serve it.** Set `serving: qwen3-8b` and merge (it can be the same pull
request as step 2, once the upload is done). ArgoCD updates the graph with
the new S3 path, served name and parsers, and the workers roll over as
described above, each streaming the new weights. If it's merged before the
upload finishes, the new workers' `wait-for-model` init container waits for
`_COMPLETE`.

**Rollback** means setting `serving` back. The old model is still in S3, so
the rollback is another rollout. Remove an entry from `models` once it is no
longer needed; its files stay in S3 until you delete them.

**Give each model its own `servedName`.** During a rollout old and new workers
can be up together; under one name, a new prefill worker could hand its KV
cache to an old decode worker with different weights. Clients switch by sending
the new name in `model`.

### Turning serving off, and on again

After a demo, turn the GPUs off. The serving, Mooncake and ingress
Applications only exist while the cluster Secret carries `llm-serving=enabled`.
The operators and node pools stay installed; with no pods to place, Karpenter
launches no nodes.

```bash
# On: Mooncake and the DGD deployed (4 GPU nodes + 2 CPU nodes launched), public ALB created
kubectl label secret -n argocd -l argocd.argoproj.io/secret-type=cluster llm-serving=enabled

# Off: DGD, Mooncake and ALB deleted (finalizer cascade); Karpenter removes
# the empty nodes 10 minutes later.
kubectl label secret -n argocd -l argocd.argoproj.io/secret-type=cluster llm-serving-

# Confirm nothing GPU is left
kubectl get nodeclaims
```

The model stays in S3, so turning serving on again needs no upload. Re-running
`upload-model.sh` does the same: it finds `_COMPLETE` and only sets the label.

### Removing it

From the platform repository: turn serving off, then delete the root
Application.

```bash
kubectl label secret -n argocd -l argocd.argoproj.io/secret-type=cluster llm-serving-
kubectl delete -f optional/llm/llm-platform.yaml
```

The delete cascades. The inference graph, Mooncake, the ALB, the NodePools,
the S3 bucket and the monitoring objects go. The
operators, their CRDs and the namespaces stay on the core nodes; the platform's
`optional/llm/README.md` explains why and lists both.

A full platform teardown (`terraform/scripts/cleanup.sh`) removes the LLM
resources first, while ArgoCD and Crossplane are still running, and sweeps
any Crossplane bucket left behind.

## 5. The public endpoint

The `llm-ingress` Application follows the same gate as serving: it exists while
the cluster Secret carries `llm-serving=enabled`.
Turning serving off deletes the ALB as well.

```
https://llm.platform.<domain>/v1/chat/completions
https://llm.platform.<domain>/v1/models
```

It is the platform's usual Ingress shape. The host sits under
`*.platform.<domain>`, so ExternalDNS publishes the record and the AWS Load
Balancer Controller finds the platform's ACM wildcard certificate by host.
Nothing to set up beyond the allowlist.

### The allowlist is required

The Dynamo frontend has no authentication. `llm-demo-inbound-cidrs` (set in
section 2) becomes `alb.ingress.kubernetes.io/inbound-cidrs`, the only bound
on who can run inference. A missing or open allowlist fails **closed**
([Public endpoint](compatibility.md#public-endpoint), V12):

| Annotation | What renders | Result |
|---|---|---|
| Your `/32` (or a comma-separated list) | That list | ALB admits only those addresses |
| Missing | `llm-demo-inbound-cidrs-not-set` | Controller rejects the Ingress; no ALB is created |
| Contains `0.0.0.0/0` | `refusing-0.0.0.0/0-…` | Same: no ALB |

After your address changes:

```bash
kubectl annotate secret -n argocd -l argocd.argoproj.io/secret-type=cluster \
  llm-demo-inbound-cidrs="$(curl -s https://checkip.amazonaws.com | tr -d '\n')/32" --overwrite
# ArgoCD re-renders the Ingress and the controller updates the security group
```

Confirm the rule against AWS, not against the manifest:

```bash
ALB=$(kubectl get ingress -n llm-serving llm -o jsonpath='{.status.loadBalancer.ingress[0].hostname}')
aws ec2 describe-security-groups \
  --group-ids $(aws elbv2 describe-load-balancers \
    --query "LoadBalancers[?DNSName=='$ALB'].SecurityGroups[]" --output text) \
  --query 'SecurityGroups[].{SG:GroupId,Allows:IpPermissions[].{Port:FromPort,Cidrs:IpRanges[].CidrIp}}'
```

That must print your CIDR, never `0.0.0.0/0`. The command substitution is
inlined because the ALB has two security groups and zsh won't word-split a
variable holding both.

### What is exposed

Only `/v1/chat/completions` and `/v1/models`, as exact paths. The frontend's
port also serves `/metrics`, `/health` and `/live`. Those stay inside the
cluster, and the ALB answers 404 for anything else without reaching the pod.

| ALB setting | Value | Why |
|---|---|---|
| Idle timeout | 300 s | A streamed completion holds one connection for the whole generation; the 60 s default cuts long ones off |
| Health check | `GET /health` | The frontend's readiness endpoint, the same one the operator's readiness probe uses |
| Deregistration delay | 30 s | A replaced frontend pod leaves the target group quickly during a rollout |
| Target type | `ip` | Straight to the pod, no NodePort hop |

### Smoke test

```bash
./scripts/smoke-test.sh                                    # via the ALB
LLM_ENDPOINT=http://localhost:8000 ./scripts/smoke-test.sh # via port-forward
```

The smoke test reads the served model from `config/model.yaml` and checks:
- `/v1/models` lists the served model;
- a chat completion answers, with thinking off by default;
- streaming arrives as SSE chunks ending in `[DONE]`;
- tool calling returns `tool_calls`;
- thinking on request lands in `reasoning_content`;
- through the ALB, `/metrics`, `/health`, `/live` and `/v1/completions` return
  404.

**FAIL** means the platform is broken, for example a parser not applied or a
path exposed. **WARN** means the platform did its part but the 0.6B model
answered poorly, for example by answering in text instead of calling the tool.
It exits non-zero only on FAIL.

| Symptom | Likely cause |
|---|---|
| Connection times out | Your address isn't in `llm-demo-inbound-cidrs`; re-annotate as above |
| No ALB; Ingress events show an inbound-cidrs error | The annotation is missing or contains `0.0.0.0/0`: the fail-closed path, working as intended |
| `NXDOMAIN` for `llm.platform.<domain>` | ExternalDNS hasn't published yet (a minute or two after the ALB exists): `kubectl logs -n external-dns deploy/external-dns` |
| 503 from the ALB | No healthy target: the frontend's `/health` isn't 200 yet, usually because the workers are still loading |
| Certificate error | No ACM certificate covers `llm.platform.<domain>`; see the platform README's ACM section |

## 6. HiCache and Mooncake

Mooncake comes and goes with `llm-serving=enabled`, like the graph.

```
prefill rank ── L1 GPU ── L2 host RAM (6 GB) ── L3 Mooncake store (8 GB, shared)
                                                     │ KV events
                      Dynamo frontend (KV router) ◀──┘ mooncake-master:5557
```

### Is Mooncake up?

```bash
kubectl get pods -n llm-serving -l 'app.kubernetes.io/name in (mooncake-master,mooncake-store)' -o wide

# The store mounted its segment (V14)
kubectl logs -n llm-serving deploy/mooncake-store | grep 'Mounting segment'

# The master's admin port
kubectl port-forward -n llm-serving svc/mooncake-master 9003:9003 &
curl -s localhost:9003/health
curl -s localhost:9003/get_all_segments
curl -s localhost:9003/kv_events/status
```

### Did each prefill rank get its host tier?

```bash
POD=$(kubectl get pods -n llm-serving -o name | grep prefill | head -1)
kubectl logs -n llm-serving "$POD" | grep -E 'HiCache memory headroom|hierarchical KV host pool|Mooncake'
```

Expect a `hierarchical KV host pool` line of about 6 GB (V16).

### Does the router see L3?

Send the same long prompt twice, then read the frontend's shared-cache metrics:

```bash
PROMPT=$(python3 -c 'print("Summarise the following log. " + "GET /v1/models 200 0.4ms\n" * 1500)')
for i in 1 2; do
  curl -s localhost:8000/v1/chat/completions -H 'Content-Type: application/json' \
    -d "$(jq -n --arg p "$PROMPT" '{model:"Qwen/Qwen3-0.6B",messages:[{role:"user",content:$p}],max_tokens:16}')" \
    | jq -r '.usage'
  sleep 30
done

curl -s localhost:8000/metrics | grep shared_cache
```

| Metric | Means |
|--------|-------|
| `dynamo_component_router_shared_cache_hit_rate` | Histogram: fraction of request blocks found in Mooncake (V17) |
| `dynamo_component_router_shared_cache_beyond_blocks` | Histogram: Blocks in Mooncake beyond the chosen worker's GPU prefix |
| `dynamo_router_shared_cache_errors_total` | Subscriber or query failures |

With `--log-level debug` on prefill, the worker log also shows
`BlockStored(… medium=CPU_PINNED)` when a block reaches L2. Adding the flag
changes the worker spec, so it rolls the prefill pair.

| Symptom | Likely cause |
|---|---|
| Store in `CrashLoopBackOff`, log mentions `libcuda` | The stub library didn't work (V14): give the workers a `global_segment_size` and remove the store |
| Store log: `Failed to setup client` | The master isn't Ready yet; the store restarts until it is |
| Prefill exits with *Not enough host memory available* | L2 doesn't fit beside SGLang's 10 GiB reserve ([HiCache](compatibility.md#hicache)): lower `--hicache-size` |
| The hit rate stays 0 | Event endpoint unreachable, or the frontend subscribed after the blocks were stored: send the prompt again |
| Router logs *no workers have HiCache enabled* | Prefill isn't running with `--hicache-storage-backend mooncake` |

## 7. Dashboards and alerts

The PodMonitors, rules and dashboard go into the platform's monitoring stack
([Monitoring](compatibility.md#monitoring)). The Dynamo PodMonitors exist whenever the operator does; the
Mooncake one and the serving alerts only while `llm-serving=enabled`.

```bash
# Every LLM target is up (V18)
kubectl port-forward -n monitoring svc/prometheus-kube-prometheus-prometheus 9090:9090 &
curl -s 'localhost:9090/api/v1/targets?state=active' \
  | jq -r '.data.activeTargets[] | select(.labels.job | test("dynamo|mooncake")) | "\(.labels.job) \(.labels.pod) \(.health)"'

# The rules are loaded
kubectl get prometheusrules -n monitoring llm-serving llm-gpu
```

The dashboard is **LLM Inference - Dynamo + SGLang** in Grafana:

| Row | Shows |
|-----|-------|
| Overview | Model ready, requests/s, error rate, p95 TTFT and ITL, active requests |
| Latency and throughput | TTFT, ITL and request duration (p50/p95), tokens/s, requests by status, queued |
| Prefill and decode | Running and queued requests and KV usage per side, NIXL transfer latency and speed, transfer failures |
| HiCache and Mooncake | Cached tokens by tier, L2 usage, L3 writes and prefetches, router shared-cache hit rate, Mooncake capacity and keys |
| GPUs | Utilisation, memory and power per node |

| Alert | Fires when |
|-------|-----------|
| `LLMModelNotReady` | The frontend reports no ready model for 30 minutes, or isn't scraped |
| `LLMHighErrorRate` | Over 5% of requests fail for 10 minutes, cancellations excluded |
| `LLMSlowTimeToFirstToken` | p95 TTFT above 5 s for 15 minutes |
| `LLMKVTransferFailures` | Any failed prefill → decode transfer or bootstrap |
| `LLMPodRestarting` | A container in `llm-serving` restarts more than twice in 30 minutes |
| `MooncakeMasterDown` | The master isn't scraped for 10 minutes |
| `MooncakeNoStoreCapacity` | The master has no store segment registered (V14) |
| `LLMSharedCacheErrors` | The router's Mooncake subscriber or queries fail |
| `LLMIdleGPUNodes` | GPU nodes exist and no pod requests a GPU, for 30 minutes |
| `GPUXidError` | DCGM reports an XID error |

All of them go to the platform's Slack receiver.
