# trask-search

Authenticated semantic search over the consolidated Trask collection
(the generation directory under `$TRASK_KB`).

Pipeline inputs come from environment variables: `TRASK_KB`, `TRASK_SUPP_WEB`, `TRASK_SUPP_DISCORD` and `TRASK_AUDIT_DIR`.

- `pipeline/build_collection.py` builds `collection.sqlite` (documents, chunks, provenance, dropped rows) from the surviving web and Discord data. Run it with the pinned runtime, which has `tokenizers`.
- `pipeline/write_gaps.py` writes `gaps.json` and `GAPS.md` from the coverage-audit receipts.
- `pipeline/upload.py GEN --max-total N` embeds chunks through the Worker and upserts them into Vectorize, highest-priority chunks first. It can be resumed.
- `src/index.js` is the Worker at https://trask-search.bocloud.workers.dev. Its routes are `GET /health` (public, counts only), `POST /search {query,k,lane,source}`, `POST /retrieve {query,limit}` and the loader routes under `/admin/`. Everything except `/health` needs `Authorization: Bearer $(cat ~/.config/trask-search/token)`.

Embeddings use Workers AI `@cf/baai/bge-small-en-v1.5` with `pooling: "cls"`. They match the local fastembed vectors from the same model (cosine 1.0 on test sentences).
