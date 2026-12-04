# velocityadaptgeo

A geospatial assistant: a natural-language task ("find the cool spots in Münster within 300 m of
green space") becomes a **workflow graph of OGC API - Processes**, which the user can inspect, edit
and execute. Setup and operation: [SETUP.md](SETUP.md). How the approaches came to be modular, and
the decisions behind it: [docs/modular-variants.md](docs/modular-variants.md).

## How it works

```
 user request
      │
┌─────▼─────┐  one action per turn   ┌───────────┐   ┌────────────┐
│  manager  ├───────── search ──────►│ retriever ├──►│ auto_build │── picks and wires one
│ (LLM)     │◄────────────────────────────────────────┴────────────┘   candidate, validates
│           ├── build / validate ──► builder / validator (deterministic)
│           ├── done ──────────────► responder ──► reply + workflow graph
└───────────┘
                         workflow graph ──► execution/runner.py ──► OGC API - Processes servers
```

- **LangGraph** runs the agent loop above (`LangGraph/src/llm/`). The workflow graph it builds is a
  DAG of OGC processes (`nodes`, `edges` from a named output to a named input), not a LangGraph
  graph.
- **Execution** (`LangGraph/src/execution/runner.py`) posts the graph's processes in order to the
  allowlisted OGC servers: the local `pygeoapi_instance/` and remote servers in `OGC_SERVERS`.
- **Catalog**: `ogc_database/` crawls the servers into pgvector (Ollama embeddings); `mcp/` exposes
  the same processes as MCP tools.

## Workflow variants

The approaches the team is comparing are variants of what the agent is shown; the graph building,
validation and execution are shared. One registry lists them: `LangGraph/src/llm/variants.py`,
chosen with `WORKFLOW_VARIANT` (or `python -m src.batch --variant`).

| Variant | Candidate processes | Examples |
|---|---|---|
| `pgvector` | top 5 of a catalog search per step | – |
| `mcp` | every tool of the MCP server | – |
| `fewshot` | every process of the catalog | solved examples closest to the request (`fewshot_examples/`) |

Independent of the variant, `VALIDATE_IO_TYPES` adds a check of the data kinds an edge carries.

### Few-shot examples

1. Add `fewshot_examples/<id>.yaml` (copy `_template.yaml`): `id`, `request`, `solution.workflow_graph`,
   optional `notes`. Team remarks go in `#` comments — `notes` is shown to the agent.
2. Load: `docker compose run --rm ogc-database` (also runs on every `docker compose up`).
3. Use: `WORKFLOW_VARIANT=fewshot`; `FEWSHOT_K` examples per turn, `FEWSHOT_MIN_SIMILARITY` as cutoff.

Never use seed/paraphrase tasks (CoolSpots) as examples. Details: `fewshot_examples/README.md`.

## Evaluation

`metrics/` generates paraphrases of a seed task, runs every variant on them, executes and grades the
resulting graphs and builds the reports; see [metrics/README.md](metrics/README.md).

## Planned: other LLM providers (not built)

Today the agent's model is fixed in `LangGraph/src/llm/workflow.py`: Claude Haiku 5.5 through
`ChatAnthropic`, with the service's own Anthropic key. A plan from 2026-12-04 would change that in
two ways. Nothing of it is built yet.

- **The default model by configuration**: `LLM_PROVIDER`, `LLM_MODEL`, `LLM_BASE_URL` and
  `LLM_API_KEY`, falling back to the `ANTHROPIC_*` settings, so today's setup keeps working. The
  providers are built in one module, `LangGraph/src/llm/providers.py`:
  - `anthropic`;
  - `openai`;
  - `custom`: any OpenAI-compatible endpoint, such as a self-hosted vLLM or a third-party provider;
  - `ollama`.
- **A model per request**: an optional `llm` object (`provider`, `model`, `base_url`, `api_key`) in
  `POST /api/chat`, so a calling organisation can bring its own endpoint and key.
  - Only that model answers the turn; there is no fallback to the default.
  - It is off unless enabled, and accepted only with `LANGGRAPH_API_TOKEN` set.
  - It is not offered on `GET /api/stream`, where the key would end up in the URL.

Both would be additive changes to the HTTP API in [LangGraph/README.md](LangGraph/README.md). Until
they exist, a request with `llm` gets `422` (unknown field). The catalog's embeddings stay with the
service's Ollama either way.

Still open:
- which endpoints a request may name;
- whether Ollama is called through its own API or its OpenAI-compatible one;
- whether `llm` can be combined with `thread_id`;
- whether the key goes in the body or in a header;
- which status codes provider errors get;
- which further options a request may set.

## Open questions (from the early design notes)

- Data sources as a node type: open endpoints (e.g. satellite data), Hypertegrity endpoints,
  S3-compatible storage. What does the graph do when it has to pass large data instead of small
  GeoJSON?
- Validation: which questions should the agent ask the user when inputs and outputs do not fit?
