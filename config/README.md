# config/

[model.yaml](model.yaml) is the one place models are defined.

| Key | Means |
|-----|-------|
| `bucket` | The S3 bucket for pinned copies. It must start with `nabeem-llm-`, the prefix the serving pods' read-only role covers. |
| `models` | Every model that may be served. `scripts/upload-model.sh <key>` puts one in S3. Adding an entry serves nothing. |
| `serving` | The **served** model: a key of `models`, and the one the inference graph loads from S3 |

Two models are defined: `qwen3-0.6b`, which is served, and `qwen3-8b`, an
example of a larger model that is not uploaded or served by default. Each entry
carries its Hugging Face ID and pinned revision, the name clients send, the
context length, its parsers, and `prefillMemFraction`, the share of each
prefill GPU for weights plus KV cache, which must cover half the weights at
TP=2.

Upload a new model first, then switch `serving`
([deployment.md, "Changing the model"](../docs/deployment.md#changing-the-model)).

| Read by | For |
|---------|-----|
| [model-store-aws.yaml](../gitops/model-store/model-store-aws.yaml) | `bucket` |
| [qwen3-disagg.yaml](../gitops/serving/qwen3-disagg.yaml) | `models[serving]`: S3 path and flags |
| [upload-model.sh](../scripts/upload-model.sh) | What to download, and where to put it |

The file lives outside `gitops/` because the app-of-apps would try to apply it
as a Kubernetes manifest. Keep its layout as it is (two-space keys under
`models`, four-space fields under each): the shell scripts read it with awk,
and [verify.py](../scripts/verify.py) checks the layout.
