# scripts/

| Script | Runs | What it does |
|--------|------|--------------|
| [upload-model.sh](upload-model.sh) | On your machine, with your AWS credentials | Waits for the bucket, then uploads a model from `config/model.yaml` at its pinned revision to S3, writing `_COMPLETE` last. For the served model it then sets `llm-serving=enabled`, which starts the GPU nodes. Safe to re-run. |
| [smoke-test.sh](smoke-test.sh) | On your machine, from an allowlisted address | Calls the public endpoint: model list, a chat completion, streaming, tool calling and thinking. It also checks that nothing else is exposed. `LLM_ENDPOINT=http://localhost:8000` runs it against a port-forward. |
| [verify.py](verify.py) | In CI and locally | Checks that ArgoCD would otherwise only report at sync time, or never: project, namespaces and sources, version pins, the model config, the serving pods' S3 identity, the public allowlist, the Mooncake wiring, and the monitoring labels. The docstring lists each one. |
| [lib/model-config.sh](lib/model-config.sh) | Sourced by the two shell scripts | Reads `config/model.yaml` without a YAML parser |
| [lib/tools.sh](lib/tools.sh) | Sourced by the two shell scripts | Checks the tools below are installed, and prints how to install any that are missing |

```bash
./scripts/upload-model.sh            # the served model, then serving on
./scripts/upload-model.sh <key>      # upload another entry from config/model.yaml
NO_SERVE=1 ./scripts/upload-model.sh # upload only
./scripts/smoke-test.sh
python3 scripts/verify.py
```

## Prerequisites

Install these on the machine you run the scripts from. Each script checks for
its own tools first and lists any that are missing, with the install command.

| Tool | Needed by | Install |
|------|-----------|---------|
| `aws` (AWS CLI v2) | `upload-model.sh` | `brew install awscli`, or the [AWS install guide](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html) |
| `kubectl` | `upload-model.sh`; `smoke-test.sh` unless `LLM_ENDPOINT` is set | `brew install kubectl`, or the [Kubernetes install guide](https://kubernetes.io/docs/tasks/tools/) |
| `hf` (Hugging Face CLI) | `upload-model.sh` | `pip install -U huggingface_hub` in the Python environment you run the script from, then `hash -r`; or `brew install huggingface-cli` |
| `curl`, `jq` | `smoke-test.sh` | `brew install curl jq`, or your package manager |
| Python 3 with PyYAML | `verify.py` | `pip install PyYAML` |

`upload-model.sh` also needs:
- AWS credentials allowed to write to the model bucket, which are your own, not
  the cluster's
- `kubectl` pointed at the cluster (`kubectl config current-context`)

`HF_TOKEN` is optional; it avoids Hugging Face's anonymous rate limits.
