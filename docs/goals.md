# Guaipeca — Product Goals

_Source: the product goals supplied by the repository owner._

## Product Vision

Guaipeca aims to make knowledge retrieval and navigation more efficient for AI agents, allowing them to access, understand, and explore large knowledge bases while consuming fewer resources and less context.

It should provide a lightweight, local-first alternative to traditional RAG approaches, improving not only what agents retrieve but also how efficiently they find and use information.

## Core User Goals

### 1. Local-first, without mandatory LLM dependencies

Guaipeca should operate entirely locally, without requiring external APIs, cloud services, or LLM inference.

- No mandatory internet connection.
- No dependency on external LLM providers.
- User data stays under the user's control.
- Retrieval should work independently of generative AI.
- Avoid requiring external services for core functionality.

### 2. Lightweight and CPU-friendly

Guaipeca should be efficient enough to run on ordinary hardware, including CPU-only environments.

- Avoid mandatory GPU requirements.
- Keep memory and CPU consumption reasonable.
- Support lightweight deployments.
- Allow more capable hardware to improve performance without making it a requirement.
- Keep indexing and retrieval costs proportional to the size of the knowledge base.

### 3. Better retrieval than traditional basic RAG

Guaipeca should improve the quality and usefulness of retrieval compared with straightforward RAG implementations.

- Retrieve more relevant information.
- Improve contextual understanding.
- Reduce irrelevant and redundant results.
- Handle ambiguous, incomplete, and differently phrased queries.
- Identify relevant information across different documents and sources.
- Improve retrieval without requiring increasingly complex prompts or LLM processing.

### 4. Reduce token consumption

Guaipeca should reduce the amount of context that needs to be sent to LLMs while maintaining or improving answer quality.

- Avoid unnecessary document chunks.
- Reduce duplicated information.
- Prioritize relevant context.
- Maximize useful information per token.
- Avoid repeatedly sending information already available to the agent.
- Provide concise, useful retrieval results.

### 5. Facilitate agent navigation

Guaipeca should make it easier for AI agents to navigate large knowledge bases and repositories without repeatedly exploring their contents.

- Help agents identify where relevant information lives.
- Provide navigation paths to related information.
- Reduce repeated searches and exploration.
- Allow agents to progressively discover information instead of loading everything upfront.
- Help agents understand relationships between documents and knowledge.
- Make large knowledge bases easier to explore systematically.

### 6. Improve overall agent efficiency

Guaipeca should reduce the overall effort required for an agent to complete knowledge-intensive tasks, not just the number of tokens consumed.

- Fewer retrieval calls.
- Fewer unnecessary exploration steps.
- Less redundant context.
- Faster access to relevant information.
- Better task completion rates.
- Reduce the need for agents to independently reconstruct knowledge-base structure.

## Additional Product Goals

### 7. Progressive and targeted information discovery

Guaipeca should allow agents to start with a broad understanding and progressively retrieve more detailed information when needed.

- Provide useful initial results without requiring extensive context.
- Allow agents to drill down into relevant information.
- Support discovering related information without overwhelming the initial response.
- Avoid returning everything potentially relevant when a smaller subset is sufficient.
- Make additional retrieval a deliberate step rather than a requirement for every query.

### 8. Reliable and predictable retrieval

Guaipeca should provide consistent, dependable retrieval behavior across different types of knowledge bases and queries.

- Avoid unpredictable retrieval quality.
- Handle cases where the knowledge base has incomplete or insufficient information.
- Avoid presenting weak matches as highly relevant results.
- Make retrieval behavior understandable and testable.
- Prefer reliable results over unnecessary retrieval complexity.
- Maintain useful behavior as the knowledge base grows.

### 9. Source traceability and grounded information

Agents should be able to understand where retrieved information originated and navigate back to its original source.

- Preserve references to original documents and locations.
- Make retrieved information traceable.
- Avoid losing important source context during indexing and retrieval.
- Support verification of retrieved information.
- Help agents distinguish source information from inferred relationships or context.

### 10. Adaptability across knowledge bases

Guaipeca should work with different types of knowledge and document collections without requiring extensive manual configuration.

- Support heterogeneous document collections.
- Handle different document structures and content types.
- Work with repositories, technical documentation, and general knowledge bases.
- Minimize the need for users to understand retrieval internals.
- Provide sensible defaults that work well across common scenarios.

### 11. Simple adoption and low operational complexity

Guaipeca should be straightforward to install, integrate, and use.

- Minimize setup requirements.
- Prefer sensible product defaults over exposing technical configuration.
- Avoid unnecessary dependencies.
- Make integration with AI agents straightforward.
- Keep maintenance and operational overhead low.

## Product Decision Principles

When evaluating new features, architectural changes, or configuration options, prioritize the following:

1. Does this improve retrieval relevance or usefulness?
2. Does this help agents navigate and understand knowledge more efficiently?
3. Does this reduce token consumption or overall agent effort?
4. Does this maintain or improve reliability?
5. Does this preserve local-first and lightweight operation?
6. Does this simplify adoption and reduce operational complexity?

Features should not be added simply because they are technically interesting or provide more configuration possibilities.

When an approach consistently produces better results, prefer making it the default product behavior rather than requiring users to discover and configure it themselves.

## Overall Success Criteria

Guaipeca should demonstrate measurable improvements in:

- Retrieval relevance and quality.
- Information coverage and discovery.
- Tokens consumed per completed task.
- Number of retrieval and exploration operations.
- Agent task completion and answer quality.
- CPU, memory, and indexing efficiency.
- Reliability across different knowledge bases.
- Ease of installation, integration, and use.

The ultimate goal is not simply to retrieve more information or return better search results.

The goal is to help AI agents accomplish knowledge-intensive tasks with less searching, less context, fewer resources, and greater confidence.
