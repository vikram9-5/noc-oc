# RAG runbooks

Put team runbooks / SOPs here as `.md` or `.txt` files (one topic per file,
e.g. `switch-port-flapping.md`, `nvr-offline.md`). Sub-folders are fine.

- Mounted read-only into rca-service at /app/runbooks.
- Indexed nightly at 03:15 by `docker exec rca-service python rag_indexer.py`
  (run it by hand to pick up changes immediately).
- Edited files are re-embedded, deleted files are removed from the store.
- Runbooks are shared across all tenants: do not put customer-specific
  secrets or IPs here.
- This README itself is not indexed.
