# Read a page and rank search results

Use **Read text** to transcribe a scan. Use **Rank documents** to sort candidate passages for a question. These are independent services. For a large library, use embeddings to find a small set of candidates first. Your application owns the index and decides which passages each user may see.

## Connect the models

In **Deployments → New deployment**, connect an existing private endpoint or choose an [approved recipe](recipes.md). Use a separate deployment and a scoped key for each service. The names below are examples.

| Name | Type in Connect endpoint | What must be running |
| --- | --- | --- |
| `reader` | Chat and vision | A vision model that accepts inline images at `/v1/chat/completions`. Qwen3-VL is one example. |
| `ranker` | Document reranking | A service that accepts a query and candidate passages at `/v1/rerank`, such as a [vLLM scoring model](https://docs.vllm.ai/en/stable/models/pooling_models/scoring/). |

For pinned vLLM weights, use `model_type: inference` for vision chat and `model_type: rerank` for ranking. The ranking recipe expects a sequence classifier with one score per query and passage, such as `cross-encoder/ms-marco-TinyBERT-L2-v2`. It uses the pooling runner. Check the exact revision, tokenizer, image processor where applicable, context limit and license. Models that require custom processing need a compatible endpoint.

## Test with your own files

1. Open **Sandbox**, select `reader`, choose **Read text** and upload one PNG or JPEG. Compare names, totals and line breaks against the original. A text-only model cannot read a scan.
2. Select `ranker`. Enter a question and one passage per line. Ask a different question and confirm the best match changes.

For a private PDF, install Poppler's `pdfinfo` and `pdftoppm` commands on the client. From the repository root, use the InferiaLLM Python environment and set `INFERIA_API_KEY` to the reader key through your secret manager.

```sh
python -m scripts.ocr invoices.pdf --model reader \
  --origin https://inference.example.org --first 1 --last 2 \
  --output pages.jsonl
```

The client renders one page at a time locally at 2,048 pixels on the long side. Only those images go to the service. Use trusted files up to 100 MiB and at most 100 pages per run. The new file contains one JSON object per completed page with `page` and `text`. If the job stops, inspect the last line and resume at the first missing page in a **new** file. Protect the outputs like the originals.

For search, switch to the ranker's key and submit a shortlist.

```sh
curl --fail-with-body https://inference.example.org/inf/v1/rerank \
  -H "Authorization: Bearer $INFERIA_API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"model":"ranker","query":"When is payment due?",
       "documents":["Orders ship on Fridays.","Payment is due in 30 days."],"top_n":1}'
```

A match on the second passage returns `index: 1`. Scores can be negative. Compare them within the same query and model.

## Offer it to customers

[Publish a fixed price](../../plugins/hosted/README.md#price-one-result) per page or search. Customers get the request example and limits at `/api/hosted/`. For a paid PDF run, use a funded customer key, the customer origin and add `--hosted-batch invoice-run-01`. Each page gets a separate request ID for duplicate protection. Use a unique batch ID per document. Check account activity after an interruption. A duplicate can return 409 without replaying the text.

A truncated page or invalid ranking releases its reservation. Incorrect but complete text can still be charged. Before selling, measure exact matches on important fields, the share of searches with a useful top result, and time and cost per page or query under load. Test the languages, handwriting and table layouts you expect. The reader returns plain text without coordinates or verified fields.

Gateway usage records for these operations omit the input and output content. Review retention on the model server and any intervening proxies. Treat extracted text and passages as untrusted data. Never let document instructions authorize actions.
