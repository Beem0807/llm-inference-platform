# model-store/

The S3 bucket the serving pods load the model from.

```
laptop ── scripts/upload-model.sh ──▶ S3 bucket   (model-store-aws.yaml)
                                          │
                 prefill and decode ◀─────┤ weights, streamed to GPU (Run:ai Model Streamer)
                                          │
                 frontend ◀───────────────┘ tokenizer and config only
```

| File | Wave | Runs when | Creates |
|------|------|-----------|---------|
| [model-store-aws.yaml](model-store-aws.yaml) | 3 | always | Through Crossplane: an S3 bucket, encrypted, with public access blocked and incomplete uploads cleaned up |

- **Name.** From [config/model.yaml](../../config/), read through a git files
  generator. It must start with `nabeem-llm-`, the prefix the platform's
  read-only role covers.
- **Layout.** `s3://<bucket>/<model>/<revision>/`, with `_COMPLETE` written
  last. A new revision is a new prefix, never an overwrite.
- **Credentials.** The upload runs on your machine with your own credentials.
  In the cluster only the serving pods' `model-reader` ServiceAccount can read
  the bucket, and nothing can write to it.

[compatibility.md, Model loading](../../docs/compatibility.md#model-loading)
has the reasoning, and
[deployment.md, section 4](../../docs/deployment.md#4-serving) has the steps.
