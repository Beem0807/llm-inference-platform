# ingress/

The public endpoint: an internet-facing ALB in front of the Dynamo frontend,
created by the platform's AWS Load Balancer Controller. Wave 11, gated like
the serving graph, so the ALB exists only while serving does.

```
client ──HTTPS──▶ ALB  llm.platform.<domain>
                   │   inbound-cidrs from the cluster Secret
                   │   /v1/chat/completions, /v1/models only
                   ▼
              qwen3-frontend:8000 (pod IPs)
```

- **Host and TLS.** The host sits under `*.platform.<domain>`. The platform's
  ExternalDNS publishes the record, and its wildcard ACM certificate covers
  TLS. HTTP redirects to HTTPS.
- **Paths.** Two exact paths. `/metrics`, `/health` and everything else get
  the ALB's 404 without reaching the pod.
- **Allowlist.** It comes from the cluster Secret's `llm-demo-inbound-cidrs`
  annotation, never from Git. It fails closed: if the annotation is missing or
  set to `0.0.0.0/0`, the value isn't a valid CIDR, so no ALB is created
  ([compatibility.md](../../docs/compatibility.md#public-endpoint)).
- **Timeouts.** 300 s idle timeout for streamed responses, and a 30 s
  deregistration delay for rollouts.

The frontend has no authentication of its own. The allowlist is the only
control, and [demo-tradeoffs.md](../../docs/demo-tradeoffs.md) covers what
production would add. [scripts/smoke-test.sh](../../scripts/) checks the
endpoint from the outside.
