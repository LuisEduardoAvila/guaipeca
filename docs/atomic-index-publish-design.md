# Atomic index publish: generation folders, the pointer, and recovery

Status: implemented in this change (guaipeca#193).
Platform scope: **Linux x86_64 measured; POSIX by mechanism; Windows not probed and not
claimed.** See [Platform scope](#platform-scope).

## The problem

A corpus's index used to be written *in place*: five artefacts, each atomically on its own,
in `corpora/<name>/`. Publishing was five independent renames, so a reader arriving between two
of them saw a set assembled from two different index runs. The two windows that were genuinely
reachable were:

1. **metadata → FAISS.** Metadata was written first, then FAISS. Between them the folder held
   run-N metadata with run-N-1 vectors.
2. **hashes → BM25.** BM25 was rebuilt by *removing* the old generation directory and renaming a
   new one into place (`rmtree` then `os.replace`). A reader in that gap saw no BM25 at all, and
   one between the metadata write and the swap saw new metadata over the previous BM25 — the
   hybrid path then either lost its sparse half or paired old rows with new chunks.

Reordering writes cannot fix either window: any multi-file update in place has an order, and
every order has a gap.

## The mechanism

Each corpus directory now holds **one pointer** and one or more **generation folders**:

```
corpora/<name>/current.json           <- the pointer: the only publish step
corpora/<name>/corpus.lock            <- DOES NOT MOVE
corpora/<name>/gen-<id>/metadata.json
corpora/<name>/gen-<id>/faiss_index.fai
corpora/<name>/gen-<id>/faiss_index.fai.bak
corpora/<name>/gen-<id>/file_hashes.json
corpora/<name>/gen-<id>/bm25_index/           (+ bm25_signature.json inside)
```

A build (`CorpusIndex.index()` → `_do_index()` → `_build_and_publish()`,
`src/guaipeca/index.py:1843`):

1. takes the corpus lock (`_acquire_lock()`, `src/guaipeca/index.py:1278`),
2. chooses a generation name (`layout.gen_dir_name()`, `src/guaipeca/layout.py:87`),
3. writes **every** artefact into a staging folder `.tmp-gen-<id>/` that no pointer names
   (`_save()`, `src/guaipeca/index.py:1218`),
4. writes `metadata.json` **last** inside that folder (so a folder with metadata is a complete
   folder; `src/guaipeca/index.py:1275`),
5. renames the staging folder to its final name (`src/guaipeca/index.py:1878`), and
6. publishes by **one `os.replace` of `current.json`** (`layout.write_pointer()`,
   `src/guaipeca/layout.py:154`, whose `os.replace` is `src/guaipeca/layout.py:184`).

The old generation is pruned only after the publish (`_prune()`,
`src/guaipeca/index.py:1890`), and only by the lock holder.

Readers resolve the pointer **per request**. One rename therefore publishes all five artefacts at
once, and no reader can assemble a set from two generations. Both old windows become unreachable
by construction: metadata is never visible before its own FAISS (same unreachable folder), and no
folder's metadata is ever paired with another build's `bm25_index/`.

The pointer is a plain file, not a directory and not a symlink:

- renaming a *directory* onto a non-empty directory fails with `ENOTEMPTY` (measured: `errno=39`),
  which would need a remove-then-rename window — the same bug one level up;
- a symlink is not atomically replaceable on Windows without a rename dance, and the scanner
  deliberately skips symlinked files;
- a pointer as *a directory containing a marker* would be two renames, not one.

### Pointer format

```json
{"version": 1, "generation": "gen-20261218t221500-12345-a1b2",
 "published_at_unix": 1797632100, "published_at_iso": "2026-12-18T22:15:00Z"}
```

`read_pointer` is **fail-closed**: a missing file, malformed JSON, `version != 1`, a generation
name that does not match `^gen-[a-z0-9][a-z0-9._-]*$`, or a name whose folder does not exist all
mean "this corpus has no live generation". Nothing guesses a folder.

### Path map

| Artefact | Old path | New path | Read by | Source |
|---|---|---|---|---|
| `metadata.json` | `corpora/<name>/metadata.json` | `corpora/<name>/gen-<id>/metadata.json` | reader (table of contents), `indexed_at`, signature | `_load_generation` `src/guaipeca/index.py:1061` |
| `faiss_index.fai` | `corpora/<name>/faiss_index.fai` | `corpora/<name>/gen-<id>/faiss_index.fai` | reader (dense search), `_load_faiss_with_recovery` | `src/guaipeca/index.py:848` |
| `faiss_index.fai.bak` | `corpora/<name>/faiss_index.fai.bak` | `corpora/<name>/gen-<id>/faiss_index.fai.bak` | **not read on load** (written by `_save`, only fingerprinted by the signature) | `_save` `src/guaipeca/index.py:1218` |
| `file_hashes.json` | `corpora/<name>/file_hashes.json` | `corpora/<name>/gen-<id>/file_hashes.json` | reader (incremental scan), `uploads adopt --from-index` (through the pointer) | `_load_generation` `src/guaipeca/index.py:1061` |
| `bm25_index/` (+ `bm25_signature.json`) | `corpora/<name>/bm25_index/` | `corpora/<name>/gen-<id>/bm25_index/` | reader (hybrid/BM25), signature | `_load_bm25` `src/guaipeca/index.py:674` |
| `current.json` | — (**new**) | `corpora/<name>/current.json` | every reader; `layout.read_pointer` | `read_pointer` `src/guaipeca/layout.py:103`, `write_pointer` `src/guaipeca/layout.py:154` |
| `gen-<id>/` | — (**new**) | `corpora/<name>/gen-<id>/` | resolves through the pointer only | `list_generations` `src/guaipeca/layout.py:215`, `live_generation_dir` `src/guaipeca/layout.py:239` |
| `corpus.lock` | `corpora/<name>/corpus.lock` | **DOES NOT MOVE** | `_acquire_lock` | `self.lock_path` `src/guaipeca/index.py:250`; `_acquire_lock` `src/guaipeca/index.py:1278` |

Every `file:line` above was re-resolved with `sed -n '<line>p'` against this
branch's tree, and all cite the **branch head**, not a base-tree line: the plan's
`index.py:198` for the lock path is a `ea12f32` number, and at this head the lock
path is `src/guaipeca/index.py:250` (`self.lock_path = self.index_dir / "corpus.lock"`).

Resolution of every citation on this page at the branch head (`sed -n '<line>p'`):

| Citation | Claimed | Line at head |
|---|---|---|
| `src/guaipeca/index.py:1843` | `_build_and_publish()` def | `def _build_and_publish(self, previous: str \| None = None) -> str:` |
| `src/guaipeca/index.py:1278` | `_acquire_lock()` def | `def _acquire_lock(self) -> bool:` |
| `src/guaipeca/index.py:1218` | `_save()` def | `def _save(self):` |
| `src/guaipeca/index.py:1275` | `metadata.json` written last | `staging / "metadata.json", [c.to_dict() for c in self._chunks]` |
| `src/guaipeca/index.py:1878` | staging folder renamed to final name | `os.replace(str(staging), str(final))` |
| `src/guaipeca/index.py:1890` | `_prune()` def | `def _prune(self, *, keep: str, retain: str \| None = None) -> None:` |
| `src/guaipeca/index.py:1061` | `_load_generation` def | `def _load_generation(self, gen_dir: Path) -> None:` |
| `src/guaipeca/index.py:848` | `_load_faiss_with_recovery` def | `def _load_faiss_with_recovery(self, gen_dir: Path \| None = None):` |
| `src/guaipeca/index.py:674` | `_load_bm25` def | `def _load_bm25(` |
| `src/guaipeca/index.py:250` | `self.lock_path` | `self.lock_path = self.index_dir / "corpus.lock"` |
| `src/guaipeca/layout.py:87` | `gen_dir_name` def | `def gen_dir_name() -> str:` |
| `src/guaipeca/layout.py:103` | `read_pointer` def | `def read_pointer(corpus_dir: str \| os.PathLike) -> str \| None:` |
| `src/guaipeca/layout.py:154` | `write_pointer` def | `def write_pointer(corpus_dir: str \| os.PathLike, generation: str) -> None:` |
| `src/guaipeca/layout.py:184` | pointer `os.replace` | `os.replace(tmp, target)` |
| `src/guaipeca/layout.py:215` | `list_generations` def | `def list_generations(corpus_dir: str \| os.PathLike) -> list[Path]:` |
| `src/guaipeca/layout.py:239` | `live_generation_dir` def | `def live_generation_dir(corpus_dir: str \| os.PathLike) -> Path \| None:` |

`corpus.lock` stays at the corpus root because the lock must **outlive generations**
(`src/guaipeca/index.py:250`). Inside a
generation, two builders would lock two different folders and interleave. It is taken **before**
the generation name is chosen, so two concurrent builders cannot pick the same name on a coarse
clock and an abandoned folder from a dead builder can never collide with a later one.

**The flat layout is not migrated, and no shim is installed** — no symlink, no copy, no fallback
read. An old-layout deployment re-indexes once. The reason for refusing to read a leftover flat
file is the failure mode it creates: a stale `corpora/<name>/metadata.json` left beside a valid
generation would be read *silently* as current if the reader fell back to it, and the corpus would
serve two different ages of data depending on the code path. A visible "no index" is recoverable;
a silent stale read is not.

### `.bak` disposition

`.bak` is **still written, and never read on load** (guaipeca#200). It **moves with its primary**
into the generation folder. It is the third of the six entries `index_signature()` fingerprints —
`index_signature()` stays at **six** entries, because a publish changes the tuple anyway: the six
paths are re-derived from the pointer on every call and now resolve into a different folder.

`.bak` is **not** a recovery source. It is a copy of the *previous* live generation's
`faiss_index.fai` taken into the new staging folder (`_save`), so it describes an earlier build.
FAISS carries no generation identity — an index file is vectors under sequential labels — so a
vector file from another build can never be proven to belong to the live generation's chunks; a
count match is not an identity either (two generations with the same chunk count and different
texts pass a count check while ranking live text by another build's vectors). The loader therefore
does not consult it, and the previous generation folder is not consulted either.

**Retiring `.bak` is a follow-up, out of scope here.** The generation folder is already a complete
backup, so the file is redundant, but removing it is a separate change with its own migration.

### Loader: primary only, then refusal

`_load_faiss_with_recovery(gen_dir)` accepts **only the named generation's own
`faiss_index.fai`**. Nothing else is read:

- a missing or unreadable primary is logged and returns a fresh empty index;
- paired with the generation's chunks, the empty index trips I1 (`ntotal 0 != len(chunks)` in
  `_load_generation`), which is a load refusal — not a fallback;
- the refusal enters the chain that already existed around a load exception
  (`_load_unlocked`): retry the load (`_STABLE_ATTEMPTS` attempts, each checking the six
  signatures held still) → re-read the **whole previous generation** into memory when one was
  committed (`_loaded_generation`; the complete earlier build, never its vectors alone) →
  `GenerationUnstable` when there is nothing to fall back to;
- `refresh_if_changed()` catches `GenerationUnstable` and **keeps the previous in-memory
  snapshot** it is serving; the request does not fail;
- the next reindex rebuilds: `_do_index` catches the `GenerationUnstable` from its own load and
  re-embeds the corpus source, publishing a new, complete generation.

A legitimately empty generation (0 chunks, 0 vectors) still loads. `gen_dir is None` (no live
generation: never built, or an unreadable/dangling pointer) starts from a fresh empty index with no
other folder consulted (guaipeca#193, F1).

**A reader never rewrites the pointer.** Serving the previous snapshot is a read; it does not
"repair" the corpus by pointing at another generation. Making a reader a publisher would let a
transient read error roll a corpus back one publish, and it would break the rule that only the
builder publishes.

### Retention and cleanup (Q4)

A corpus keeps **two** generations: the live one and the one it replaced — the reader's whole
snapshot fallback needs the complete earlier generation, not just its vectors. Anything older is
removed by the next build.

A folder is clobberable when **both** hold:

- the builder holds the corpus lock, and
- the folder is **not** the pointer's target.

That inference is sound only because the lock is taken before a name is chosen and no reader pins
a handle (below): a folder that is not the live generation and was not created under this lock
belongs to a builder that died. The same rule removes abandoned `.tmp-gen-*` staging folders, and
an unpublished `gen-*` folder left by a kill between the folder rename and the pointer write.

### Why readers need no cross-process signal (Q3)

Probe (i), run on this host against a real corpus (5 files, 32 chunks) and three full request
cycles — `Searcher.search`, a read-locked `_load()` + `stats` + `has_bm25_index` +
`index_signature()`, and `search_bm25` — enumerating `/proc/self/fd` for links into `corpora/`
after each cycle:

```
after request 1: results=3 open_corpus_handles=NONE
after request 2: results=3 open_corpus_handles=NONE
after request 3: results=3 open_corpus_handles=NONE
```

Corroborated structurally: every read-lock site scopes a `with` block per request, every artefact
is read with a context-managed open that materialises into memory, and `_load()` is idempotent and
lazy. "In use" therefore means builder-vs-builder.

Probe (ii) — is `flock` released on abrupt `SIGKILL` of the holder? The code's own primitive
(`open` + `flock LOCK_EX|LOCK_NB`), one child holding and a `kill -9` from the parent:

```
while live holder  -> BLOCKED (11)
holder killed, rc  -> -9
after SIGKILL      -> ACQUIRED
```

Both probes pass, so the design needs no refcount, lease or PID file — which would add a
stale-state failure mode (a crashed reader leaving a count) to solve a problem measurement says
does not exist.

### Freshness: one detector, two callers

A long-running process must adopt a new generation without a restart. The detector already
existed for the browser UI: `index_signature()` compared before and after loading a candidate, with
a bounded retry (`_STABLE_ATTEMPTS`, now defined once in `guaipeca.index` and imported by
`ui/state.py`). The gap was that the MCP request path never called it.

`CorpusIndex.refresh_if_changed()` (and the `Searcher` wrapper) compares the live signature with
the one recorded at the last commit and reloads on a change; the MCP server calls it once per
read request, inside the corpora's existing read locks. There is no second signature function.

### Empty-scan refusal (H2)

A scan that returns zero files is only benign when there is nothing to lose. The builder refuses —
exit non-zero, pointer untouched, previous generation still serving — when

```
files == []  and  live generation has chunks  and  not force
```

The three cases:

| Case | Result |
|---|---|
| Never-populated corpus (`0 files matched`, no live chunks) | warning, **exit 0** (unchanged) |
| Populated corpus, empty scan | **refusal**, exit 1, pointer untouched |
| `--force` over a genuinely emptied folder | publishes the empty generation, exit 0 |

This **replaces a tested exit-0 contract**: `cli.py`'s `_warn_if_nothing_matched` docstring and
`tests/test_install_guards.py::test_empty_existing_corpus_warns_exit_0` both said the empty case
always exits 0. The test now covers the never-populated case (still exit 0) and a new test asserts
the populated refusal (exit 1).

### Empty-scan reporting (AC6)

Every index result carries `generation`, `published`, `previous_generation` and `refused_reason`
alongside the existing keys, so the CLI prints

```
  Published generation: gen-20261218t221500-12345-a1b2 (previous: gen-20261218t220000-12344-9f0c)
```

and the JSON path carries the same keys.

### MCP tools: the reindex refuses, the file operation does not (Q1)

Building a generation is the CLI's act. The `index` tool therefore refuses for every corpus and
every `force`, with an error that names `guaipeca index <corpus>`. `upload` and `delete` still
perform the file operation and the manifest update; they refuse only the reindex and report
`indexed: false, index_refused: <reason>`. With `index=false` they behave exactly as before — no
refusal key at all.

Doc surfaces this makes false, all corrected in this change:

- `README.md` (tools table) — `index` described as mirroring the CLI;
- `docs/MCP-TOOLS.md` — `### index` "Trigger indexing for a corpus or all corpora", and the
  `upload`/`delete` notes that they reindex by default;
- `docs/ARCHITECTURE.md` (tools table) — `index` "Trigger indexing for a corpus or all corpora"
  and `delete` "(triggers incremental reindex)".

An MCP upload/delete is a file operation only; until `guaipeca index` runs, the corpus keeps
serving its previous generation and the new file is not searchable.

## What this change does not do

- **Retire `.bak`** — kept as-is; a follow-up.
- **Cross-corpus atomicity** — publishing is per corpus. Two corpora reindexed in one run are
  published one after the other; a kill between them leaves the first new and the second old. Each
  is individually consistent, which is what a reader can observe.
- **Windows death-release and directory semantics** — see below.
- **Migrate an existing flat layout** — re-index once. No shim, no symlink, no copy.
- **The external-consumer check Q5 could not answer** ("Assumed, not confirmed": whether a
  deployment reads `corpora/<name>/metadata.json` directly). Any such consumer breaks on this
  change and must read through `current.json`.

## Platform scope

- **Linux x86_64**: measured (both Q3 probes, the whole crash matrix, the two-process race).
- **macOS/POSIX**: the same mechanism — `flock` is released by the kernel on process death and
  `os.replace` of a file is atomic — but not measured here.
- **Windows**: **not probed and not claimed.** `msvcrt.locking` is an advisory byte-range lock the
  OS releases on handle close or process death, and Windows file semantics differ for directory
  renames and for replacing an open file, so the staging → pointer step needs its own validation
  there. The existing `msvcrt` branch is kept unchanged (it is no worse than before), and no
  Windows atomicity or death-release claim is made. `pyproject.toml` carries no
  `Operating System ::` classifier; `README.md` says "any Linux box with Python 3.12+".

## Commands

Verified on the branch (POSIX shell, from the repository root):

```
$ python -m pytest tests/test_index_layout.py tests/test_index_publish.py \
    tests/test_index_generation_recovery.py -q
...                                                              [100%]
35 passed in 0.74s

$ python -m pytest tests/test_atomic_publish_crash.py -q -s
kill_point | pointer=old | old-gen loadable | hybrid result | leftover | cleaned
after_faiss | True | True | True | True | True
after_hashes | True | True | True | True | True
after_bm25 | True | True | True | True | True
before_pointer | True | True | True | True | True
9 passed in 2.29s

$ python -c "from guaipeca import layout; print(layout.gen_dir_name())"
gen-20261218t223944-516948-99a2
```
