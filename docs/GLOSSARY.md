# Glossary

Short definitions of the terms used in the guides, with the guide that explains
each one in depth. The number after each definition is that guide.

## Models and calls

| Term | Meaning | Guide |
|---|---|---|
| **LLM** | Large language model: predicts the next token, given the text so far | 1 |
| **Token** | The unit a model reads and writes, often part of a word. Costs, limits and speed are counted in tokens. | 1 |
| **Context window (`num_ctx`)** | The most tokens a call can hold (prompt plus answer). Ollama reloads the model if it changes between calls. | 1, 7 |
| **Temperature / seed** | Randomness of sampling; the seed makes a random run repeatable | 1 |
| **Streaming** | Receiving the answer token by token (NDJSON lines in Ollama) | 1 |
| **Time to first token (TTFT)** | How long until the first token arrives; what users feel as "speed" | 1, 7 |
| **Structured output** | Forcing the reply to match a JSON Schema (Ollama `format`) | 1 |
| **Stateless** | The model remembers nothing between calls; chat history is resent each time | 1 |
| **`keep_alive`** | How long Ollama keeps a model loaded in memory after a call | 1, 7 |

## Prompts

| Term | Meaning | Guide |
|---|---|---|
| **System prompt** | Instructions that set the assistant's role, rules and format | 2 |
| **Prompt template / version** | A prompt with variables, stored as a numbered file (`v1`, `v2`) so it can be compared and rolled back | 2 |
| **Few-shot examples** | Sample inputs and answers inside the prompt that show the expected style | 2 |
| **Modelfile** | Ollama's recipe for a custom model: base model plus `SYSTEM` prompt and parameters | 2 |
| **Prompt injection** | Text (from a user or a document) that tries to override the instructions | 2, 6 |

## RAG

| Term | Meaning | Guide |
|---|---|---|
| **RAG** | Retrieval-augmented generation: find relevant document parts, put them in the prompt, answer from them | 3 |
| **Chunk** | A piece of a document (here: one heading section) that is embedded and retrieved | 3 |
| **Embedding** | A list of numbers representing a text's meaning; similar texts have nearby vectors | 3 |
| **Cosine similarity** | How close two embeddings point (1 = same direction); used to rank chunks | 3 |
| **Top-k / threshold** | Keep the k best chunks, and drop those below a minimum score | 3 |
| **Task prefix** | `search_query:` / `search_document:`, which `nomic-embed-text` expects in front of texts | 3 |
| **Grounding / citation** | Answering only from retrieved text and naming the source | 3, 6 |
| **Hallucination** | A fluent answer that is not supported by the sources or by facts | 3, 6, 8 |

## Tools and MCP

| Term | Meaning | Guide |
|---|---|---|
| **Tool calling** | The model asks the host to run a named function with JSON arguments; the host runs it and returns the result | 4 |
| **Agent loop** | Call the model → run the tools it asked for → send the results back → repeat until it answers | 4 |
| **MCP** | Model Context Protocol: a standard way for an app (the host/client) to discover and call tools on a server | 4 |
| **Host / client / server (MCP)** | The app that owns the conversation / its connection / the process exposing tools | 4 |
| **Human-in-the-loop confirmation** | Write actions (like creating a ticket) wait for the user to confirm | 4, 6 |
| **Identity injection** | The host fills `employee_id` from the signed-in user, never from the model | 4, 5 |

## Identity and access

| Term | Meaning | Guide |
|---|---|---|
| **Authentication / authorization** | Who you are / what you are allowed to do | 5 |
| **OAuth 2.1** | The standard for getting an access token for an app without giving it your password | 5 |
| **Authorization code + PKCE** | The login flow: get a one-time code, then exchange it with a secret verifier (S256 hash) so a stolen code is useless | 5 |
| **Public client** | An app that can't keep a secret, such as a browser page; it must use PKCE | 5, final |
| **JWT** | JSON Web Token: a signed token carrying claims (`sub`, `roles`, `scope`, `exp`, `aud`) | 5 |
| **Scope** | What the *app* was allowed to do on the user's behalf | 5 |
| **RBAC** | Role-based access control: permissions come from roles. Here, permissions = role ∩ scope. | 5 |
| **Deny by default** | Unknown role or missing permission means no access | 5 |

## Guardrails

| Term | Meaning | Guide |
|---|---|---|
| **Guardrail** | A check before (input) or after (output) the model that blocks or fixes bad content | 6 |
| **OWASP LLM Top 10** | The standard list of LLM app risks (injection, output handling, excessive agency, and others) | 6 |
| **LLM-as-judge** | Using a model to classify or score text (intent, grounding) | 6, 8 |
| **Fail closed** | If a check errors or is unsure, block rather than allow | 6 |
| **PII** | Personally identifiable information (emails, phone numbers); masked in inputs and traces | 6, 8 |
| **Rate limit** | A cap on requests per user per minute (`429` with `Retry-After`) | 6, final |

## Cache and router

| Term | Meaning | Guide |
|---|---|---|
| **Exact cache** | Reuse an answer for the identical (normalised) question | 7 |
| **Semantic cache** | Reuse an answer for a question with the same *meaning*; needs extra checks to be safe | 7 |
| **Cache namespace** | The parts of the key that keep users apart: permissions, document versions, model | 7 |
| **Prefix (KV) cache** | Ollama reusing work on a prompt start it has already processed; why static prompt parts go first | 7 |
| **Router** | Picks the path or model for each request (greeting / FAQ / agent) | 7 |
| **kNN** | k-nearest neighbours: label a question by its most similar labelled examples | 7 |
| **Fallback** | Use another model or path when the first one fails | 7 |

## Observability and evals

| Term | Meaning | Guide |
|---|---|---|
| **Trace / span** | One request / one timed step inside it, nested as a tree | 8 |
| **OpenTelemetry GenAI conventions** | Standard attribute names for LLM spans (`gen_ai.request.model`, token usage) | 8 |
| **Pseudonymisation** | Replacing user ids with a salted hash in traces | 8 |
| **p50 / p95** | Median latency / the latency 95% of requests are faster than | 8 |
| **Golden set** | A fixed list of test questions with the expected behaviour | 8 |
| **hit@k / MRR** | Retrieval scores: was the right chunk in the top k / how high it ranked on average | 8 |
| **Judge validation** | Checking an LLM judge against human labels before trusting it | 8 |
| **Dev set vs test set** | Tune on one set and report on another, so a score isn't just memorised fixes | 8 |
| **Regression gate** | A check that fails the build if quality drops (here: below 90% or worse than the last run) | 8 |
